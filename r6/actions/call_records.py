"""The record of one delegated call: what the provider reported when it
ended. One row per action, tenant-scoped, purged with the tenant.

The transcript and the provider's extracted fields are callee speech,
untrusted input. Two other modules under r6/ name their columns
(test_only_these_modules_touch_the_call_text): call_outcome.py serves the
agent only typed values rebuilt from them, and call_transcript.py serves the
words, to the action-approval credential only. They live here and never in
ProposedAction.outcome_summary, which a tenant-bound token can read. That
column gets only the fixed code from r6.actions.voice.DISPOSITIONS.
"""
import json
import uuid
from datetime import timedelta

from models import db
from r6.actions.models import ProposedAction, _utcnow
from r6.actions.voice import DISPOSITIONS, keypad_flags, verdict
from r6.audit import add_audit_event

#: Six times the longest call calls.py plans (MAX_DURATION_S), so ringing,
#: holding and a provider's own rounding fit. A duration past it, or a
#: negative one, comes from a wrong timestamp, not a phone call.
MAX_PLAUSIBLE_DURATION_S = 3600


class CallRecord(db.Model):
    __tablename__ = 'call_records'
    # Unique as a backstop: record_terminal_event looks for the record under
    # the action's lock, so a second terminal event inserts nothing. An
    # insert that still reaches this raises. Named as the migration names it.
    __table_args__ = (
        db.UniqueConstraint('action_id', name='uq_call_records_action_id'),)

    id = db.Column(db.String(64), primary_key=True,
                   default=lambda: str(uuid.uuid4()))
    action_id = db.Column(db.String(64), nullable=False)
    tenant_id = db.Column(db.String(64), nullable=False, index=True)
    provider = db.Column(db.String(32), nullable=False)
    provider_ref = db.Column(db.String(128), nullable=True)
    disposition = db.Column(db.String(32), nullable=False)
    started_at = db.Column(db.DateTime, nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)
    duration_s = db.Column(db.Integer, nullable=True)
    transcript_json = db.Column(db.Text, nullable=False, default='[]')
    outcome_json = db.Column(db.Text, nullable=False, default='{}')
    flags_json = db.Column(db.Text, nullable=False, default='{}')
    created_at = db.Column(db.DateTime, nullable=False, default=_utcnow)


def find_ended_call(action):
    """The record of a delegated call that has ended, or None. `action` may
    be None. Both rows must be the same tenant's. An action that can still
    be approved has not been called, whatever record names it: a credential
    minted to read its call must never work as an approval. What that rests
    on, and its limit, is in issue_action_approval_token."""
    if (action is None or action.kind != 'delegated-call'
            or action.status in ('proposed', 'awaiting_confirmation')):
        return None
    return CallRecord.query.filter_by(action_id=action.id,
                                      tenant_id=action.tenant_id).first()


def has_ended_call(action):
    """find_ended_call as yes or no, for a caller with no use for the
    words the record holds."""
    return find_ended_call(action) is not None


def _duration_s(event):
    """Whole seconds, or None when it is not known or not plausible. Without
    the bound, a start in year 1 overflows the 32-bit column on Postgres and
    every retry of that report fails."""
    if not (event.started_at and event.ended_at):
        return None
    length = event.ended_at - event.started_at
    # Compared before it is cut to whole seconds: half a second short of the
    # start would become 0.
    if not timedelta(0) <= length <= timedelta(
            seconds=MAX_PLAUSIBLE_DURATION_S):
        return None
    return int(length.total_seconds())


def record_terminal_event(action, event, provider):
    """Store a terminal CallEvent for `action` and return (end state, fixed
    code). Commits. A second event for the same action stores nothing, not
    even its audit row, and returns the verdict of the first. An action that
    is gone, purged for example, gets no record and no audit row. The
    verdict returned for it is the reported one, for an action that no
    longer exists: no caller may act on it. Both callers' next step finds
    no row.

    On any error it rolls back, releasing the row, and re-raises, so the
    caller's session needs no rollback of its own.

    The action's row stays locked until the commit (#1265). A purge that got
    there first finishes, and then nothing is written. A purge that has to
    wait for a new record fails its count check and must be run again: it
    deletes call_records before the action, so it has already missed the
    record. It reports the error and rolls back. The lock comes before
    anything else is written or waited for: a purge that holds the record's
    row wants the action's next.

    SQLite has no row locks. Two reports at the same moment can both find no
    record there, and the second insert raises: the webhook answers 500 and
    the provider's retry finds the first.

    A closed tenant takes no new records. The call was placed before the
    person disconnected, so how it ended is still kept, but nothing said on
    it: no turns and no extracted fields (#1264). Asked just before the
    write; a disconnect that commits between the two is not seen."""
    action_id, tenant_id = action.id, action.tenant_id
    state, code = verdict(event.disposition)
    try:
        return _record(action_id, tenant_id, event, provider, state, code)
    except Exception:
        db.session.rollback()
        raise


def _record(action_id, tenant_id, event, provider, state, code):
    from r6.fasten import models as _fasten_models_mod   # at call time
    held = db.session.query(ProposedAction.id).filter_by(
        id=action_id, tenant_id=tenant_id).with_for_update().first()
    existing = CallRecord.query.filter_by(
        action_id=action_id, tenant_id=tenant_id).first()
    if held is None or existing is not None:
        if existing is not None:   # the other writer won
            state, code = verdict(existing.disposition)
        db.session.commit()   # releases the row
        return state, code
    disposition = (event.disposition if event.disposition in DISPOSITIONS
                   else 'unknown')
    duration = _duration_s(event)
    turns, extracted = event.turns, event.extracted
    flags = keypad_flags(event)
    if _fasten_models_mod.tenant_closed(tenant_id):
        turns, extracted = (), {}
    db.session.add(CallRecord(
        action_id=action_id, tenant_id=tenant_id,
        provider=provider, provider_ref=event.provider_ref,
        disposition=disposition, started_at=event.started_at,
        ended_at=event.ended_at, duration_s=duration,
        transcript_json=json.dumps([list(t) for t in turns]),
        outcome_json=json.dumps(extracted),
        flags_json=json.dumps(flags)))
    add_audit_event(
        'create', resource_type='ProposedAction', resource_id=action_id,
        agent_id='voice:%s' % provider, tenant_id=tenant_id,
        detail='call ended; disposition=%s; duration_s=%s; %s'
        % (disposition, 'unknown' if duration is None else duration,
           '; '.join('%s=%s' % kv for kv in flags.items())))
    db.session.commit()
    return state, code
