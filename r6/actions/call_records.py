"""The record of one delegated call: what the provider reported when it
ended. One row per action, tenant-scoped, purged with the tenant.

The transcript and the provider's extracted fields are callee speech,
untrusted input. No module under r6/ other than this one and
r6/actions/call_outcome.py names their columns
(test_only_two_modules_touch_the_call_text); call_outcome.py serves only
typed values rebuilt from them. They live here and never in
ProposedAction.outcome_summary, which a tenant-bound token can read. That
column gets only the fixed code from r6.actions.voice.DISPOSITIONS.
"""
import json
import uuid

from sqlalchemy.exc import IntegrityError

from models import db
from r6.actions.models import _utcnow
from r6.actions.voice import DISPOSITIONS, verdict
from r6.audit import add_audit_event


class CallRecord(db.Model):
    __tablename__ = 'call_records'
    # Unique: a provider retries its webhook, and reconcile can race it; the
    # second terminal event for an action inserts nothing. Named as the
    # migration names it.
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


def record_terminal_event(action, event, provider):
    """Store a terminal CallEvent for `action` and return (end state, fixed
    code). Commits. A second event for the same action stores nothing, not
    even its audit row, and returns the verdict of the first.

    A closed tenant takes no new records. The call was placed before the
    person disconnected, so how it ended is still kept, but nothing said on
    it: no turns and no extracted fields (#1264). Asked just before the
    write; a disconnect that commits between the two is not seen."""
    from r6.fasten import models as _fasten_models_mod   # at call time
    action_id, tenant_id = action.id, action.tenant_id
    state, code = verdict(event.disposition)
    disposition = (event.disposition if event.disposition in DISPOSITIONS
                   else 'unknown')
    duration = None
    if event.started_at and event.ended_at:
        duration = max(0, int((event.ended_at - event.started_at)
                              .total_seconds()))
    turns, extracted = event.turns, event.extracted
    if _fasten_models_mod.tenant_closed(tenant_id):
        turns, extracted = (), {}
    try:
        # Flushed by the audit write, so a duplicate raises in either call.
        db.session.add(CallRecord(
            action_id=action_id, tenant_id=tenant_id,
            provider=provider, provider_ref=event.provider_ref,
            disposition=disposition, started_at=event.started_at,
            ended_at=event.ended_at, duration_s=duration,
            transcript_json=json.dumps([list(t) for t in turns]),
            outcome_json=json.dumps(extracted)))
        add_audit_event(
            'create', resource_type='ProposedAction', resource_id=action_id,
            agent_id='voice:%s' % provider, tenant_id=tenant_id,
            detail='call ended; disposition=%s; duration_s=%s'
            % (disposition, 'unknown' if duration is None else duration))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        existing = CallRecord.query.filter_by(
            action_id=action_id, tenant_id=tenant_id).first()
        if existing is None:
            raise   # not the duplicate: some other constraint refused it
        return verdict(existing.disposition)   # the other writer won
    return state, code
