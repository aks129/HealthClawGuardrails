"""The person's read of what was said on a delegated call.

GET /r6/actions/<id>/transcript serves the words themselves. They are callee
speech: untrusted input that may be written to steer a model, so no model may
read them (r6/actions/call_outcome.py says why, and serves the agent typed
values instead). This route takes the action-approval credential and nothing
else: the tenant's read and write tokens, which the agent holds, are refused.

What the engine guarantees: the credential is minted only against the
internal secret (issue_action_approval_token), for this tenant, this call and
its payload; it opens this read once, within its five minutes; and every read
is audited. What it cannot see is who asked for the mint. Every service that
holds the internal secret can mint one, so the engine relies on the client
to ask only for a signed-in person, and to show them the answer without
putting it in a model's context, a notification or a log.

The answer is JSON data. A client must render each text escaped, with no
link made live.
"""
import json

from flask import jsonify

from models import db
from r6.access import Scope, audit, require_grant
from r6.actions.call_records import find_ended_call
from r6.actions.confirmations import (ACTION_APPROVAL_AUDIENCE,
                                      approval_operation)
from r6.actions.models import ProposedAction
from r6.actions.routes import _error, _tenant_or_none, actions_blueprint

#: Fixed, not from X-Agent-Id: that header is any caller's text.
READER = 'human-approval'

CAVEAT = (
    'These words were written down by a machine from the phone call and may '
    'be wrong. They are what was heard, not checked facts. Check with the '
    'office before you act on them. An empty list means no words were kept: '
    'no one may have answered, or nothing could be heard or stored.')


def _utc(value):
    return None if value is None else value.isoformat() + 'Z'


def _readable(record):
    """(turns, keypad flags), or None when what is stored is not the shape
    call_records writes. A read then fails closed."""
    try:
        turns = json.loads(record.transcript_json)
        flags = json.loads(record.flags_json)
    except ValueError:
        return None
    if not (isinstance(turns, list)
            and all(isinstance(t, list) and len(t) == 2
                    and t[0] in ('agent', 'callee') and isinstance(t[1], str)
                    for t in turns)
            and isinstance(flags, dict)
            and all(isinstance(v, int) for v in flags.values())):
        return None
    return [{'speaker': s, 'text': text} for s, text in turns], flags


@actions_blueprint.route('/<action_id>/transcript', methods=['GET'])
def call_transcript(action_id):
    tenant = _tenant_or_none()
    if tenant is None:
        return _error(400, 'X-Tenant-Id header is required')
    # As confirm does: the action is read first, tenant-scoped, because the
    # credential is bound to its payload. With no such action the gate still
    # runs, spends nothing, and the 404 stays behind it.
    bound = ProposedAction.query.filter_by(
        id=action_id, tenant_id=tenant.id).first()
    require_grant(
        scope=Scope.WRITE, tenant=tenant, audience=ACTION_APPROVAL_AUDIENCE,
        operation=(approval_operation(action_id, bound.payload_json)
                   if bound is not None else None),
        consume_nonce=bound is not None)
    record = find_ended_call(bound)
    if record is None:
        # Unaudited, like the outcome read's: it names nothing stored.
        return _error(404, 'No call record')
    readable = _readable(record)
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=bound.id, agent_id=READER,
          outcome='failure' if readable is None else 'success',
          detail=('call transcript read refused; reason=unreadable'
                  if readable is None else 'call transcript read'))
    db.session.commit()
    if readable is None:
        return _error(422, 'The call record could not be read')
    turns, flags = readable
    resp = jsonify({'action_id': bound.id, 'status': bound.status,
                    'disposition': record.disposition,
                    'started_at': _utc(record.started_at),
                    'ended_at': _utc(record.ended_at),
                    'duration_s': record.duration_s,
                    'turns': turns, 'keypad': flags, 'caveat': CAVEAT})
    resp.headers['Cache-Control'] = 'no-store'
    return resp
