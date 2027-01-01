"""The signed voice webhook of a delegated call.

POST /r6/actions/voice-callback/<provider> is how a voice provider reports a
call. It is signed: the adapter verifies the raw bytes and headers with a
secret from the environment, never one in the query string, and nothing
parses the body until that has passed. A refusal is audited with a fixed
reason and no body, since an unverified body is anyone's text. The event is
bound to its action by both the provider's ref and the action id it was
given, each non-empty, so one call's report cannot resolve another.

Refusals go through the kernel's bounded refusal audit with no tenant:
rows are capped per client. The webhook takes its tenant from the stored
action, as the sibling callback/<provider> route does. Nothing here serves
what it stores; r6/actions/call_outcome.py serves only typed values
rebuilt from it, and r6/actions/call_transcript.py serves the words to the
action-approval credential.

The webhook's trust assumption: one signing secret serves every tenant,
so the signature proves the provider sent the body, not whose call it
was. The call was placed with {action_id, attempt_id, tenant_id} as
metadata (the adapter adds llm_id), and the provider returns that inside the signed body. The
webhook finds the action by that id and its kind, requires the provider's
ref to equal the ref stored when the call was placed, and from then on
uses the row's tenant for every record and audit row it writes. The tenant
in the body is only a cross-check: empty or different from the row's, the
event is refused with a fixed detail before anything is written.

The call carries the per-call script's id as well, metadata llm_id. For a
report it has bound and that ends the call, the route asks the provider to
delete that script before it answers (voice.release: best effort, ids only
logged, never changes the verdict:
test_a_failed_release_keeps_the_answer_and_the_verdict). A report it refused
asks for nothing.
"""
import json
import os
import re

from flask import jsonify, request

from models import db
from r6.access import audit_unattributed_refusal
from r6.actions import voice
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.models import ProposedAction
from r6.actions.routes import _error, actions_blueprint
from r6.actions.state import transition_action, verdict_state
from r6.audit import add_audit_event

KIND = 'delegated-call'
#: What an action id can be. A lone surrogate or a NUL is one no database
#: driver will look up, so it is refused as unbound before the lookup. The
#: cap is the id column's width (String(64)): a longer id names no row.
_ACTION_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')


def _refuse(status, reason):
    """Audit a refused webhook with a fixed reason: no body, no ids from
    it, no tenant, since nothing in it has been trusted. Bounded per
    client, so a loop of forged posts cannot grow the audit table."""
    audit_unattributed_refusal(detail='voice webhook rejected: %s' % reason)
    return _error(status, 'Webhook refused')


@actions_blueprint.route('/voice-callback/<provider>', methods=['POST'])
def voice_callback(provider):
    configured = os.environ.get('VOICE_PROVIDER', '')
    adapter = voice.get_adapter(configured) if provider == configured else None
    if adapter is None:
        # Audited too: with VOICE_PROVIDER mis-set, every report ends here.
        return _refuse(404, 'unknown provider')
    # The bytes as received, read once. Signature and parse both use these,
    # and nothing above this line has read the stream: if a hook ever does,
    # verification fails here rather than passing over what is left.
    raw = request.get_data(cache=True)
    if not adapter.verify_webhook(dict(request.headers), raw):
        return _refuse(401, 'bad signature')
    try:
        event = adapter.parse_event(raw)
    except ValueError:   # the protocol's malformed body; anything else is a bug
        return _refuse(400, 'malformed body')
    response, bound = _settle(adapter, event)
    # Only for a report bound to its action by id, kind, tenant and ref,
    # and only once the call is over: one the route refused asks the
    # provider for nothing (test_a_non_terminal_report_releases_nothing).
    if bound and event.terminal:
        voice.release(adapter, event)
    return response


def _settle(adapter, event):
    """(response, whether the report was bound to its action). The one
    place the binding rule lives: the caller releases on the flag alone."""
    # One signing secret serves every tenant, so the signature says the
    # provider sent this, not for whom. A leaked secret therefore lets
    # anyone forge an event for any tenant whose action id and provider ref
    # they know; the id, ref and tenant checks below bind an honest event,
    # they do not stop a holder of the secret. Rotate it on any suspicion.
    # The tenant is the stored row's; the body's is only a cross-check, made
    # before anything is written on the row.
    action = (ProposedAction.query.filter_by(
        id=event.metadata_action_id, kind=KIND).first()
        if _ACTION_ID.fullmatch(event.metadata_action_id) else None)
    if action is None or not event.provider_ref:
        return _refuse(404, 'unbound'), False
    if event.metadata_tenant_id != action.tenant_id:
        return _refuse(404, 'tenant mismatch'), False
    # Bound. Read once: each commit below expires the row, and reading it
    # again would take whatever tenant it has by then.
    action_id, tenant_id = action.id, action.tenant_id
    if not action.external_ref:
        # The provider called back before the ref was stored. It retries;
        # each try leaves a row, so a retry that never lands is visible.
        add_audit_event('update', resource_type='ProposedAction',
                        resource_id=action_id, tenant_id=tenant_id,
                        agent_id='voice:%s' % adapter.name, outcome='failure',
                        detail='voice webhook deferred: ref not stored')
        db.session.commit()
        return _error(409, 'Not ready'), False
    if action.external_ref != event.provider_ref:
        return _refuse(404, 'unbound'), False
    if not event.terminal:
        # Deliberately unaudited: a verified, bound, non-terminal event
        # (ringing, in progress) changes nothing, so it writes no row. The
        # terminal event that follows is the one audited.
        return (jsonify({'ok': True, 'note': 'non-terminal event ignored'}),
                200), True

    # The record first: it is looked up under the action's lock, so a repeat
    # stores nothing. The unique action_id is the backstop, and it raises.
    # The guarded transition makes the state move at most once.
    state, code = record_terminal_event(action, event, adapter.name)
    state = verdict_state(KIND, state)
    moved = transition_action(
        action_id, from_states=('executing', 'unknown'), to_state=state,
        actor='voice:%s' % adapter.name,
        extra_criteria=[ProposedAction.tenant_id == tenant_id],
        outcome_summary=(code if state == 'failed'
                         else json.dumps({'code': code})))
    if moved:
        return (jsonify({'ok': True, 'advanced': True}), 200), True
    # The action had already left executing: a repeat, or reconcile got
    # there first. The record is kept; the state is not moved, and the
    # answer and the trail say so. A retry could not change that, so this
    # is not a 409.
    settled = ProposedAction.query.filter_by(
        id=action_id, tenant_id=tenant_id).first()
    if settled is None:
        # No longer this tenant's row. Purged: no record was written, or the
        # purge took it. Moved to another tenant after the record was
        # stored: that record is still here, and goes too.
        CallRecord.query.filter_by(
            action_id=action_id, tenant_id=tenant_id).delete()
        db.session.commit()
        return _refuse(404, 'unbound'), False
    status = settled.status
    add_audit_event('update', resource_type='ProposedAction',
                    resource_id=action_id, tenant_id=tenant_id,
                    agent_id='voice:%s' % adapter.name, outcome='failure',
                    detail='voice webhook not advanced; status=%s' % status)
    db.session.commit()
    return (jsonify({'ok': True, 'advanced': False, 'status': status}),
            200), True
