"""
ProposedAction — lifecycle record for real-world actions (calls, SMS).

Mirrors the FHIR propose -> commit write pattern: an action is proposed
(draft shown to the patient), submitted for approval (commit ->
awaiting_confirmation), claimed and executed by the human's out-of-band
approval (awaiting_confirmation -> executing, Bland.ai / Twilio), and
resolved (completed/failed/needs_review/unknown) by executor result or
webhook callback.

PHI note: payload_json holds the verbatim script (needed to execute) and
is tenant-scoped like R6Resource. summary() is the ONLY representation
allowed in audit detail and Telegram notifications.
"""

import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import validates

from models import db

PROPOSAL_TTL_MINUTES = 30

VALID_KINDS = ('phone-call', 'sms', 'form-fill', 'insurance-call',
               'webhook-poster', 'curatr-fix', 'delegated-call')

# The recipient as summary() states it: one fixed label per kind, never the
# payload's free-text `to` (#1001), unless `to` is in SAFE_TO_LABELS below. A raw propose can put a name and number
# in `to`, and summary() feeds audit detail and every notification, which
# must stay PHI-free. The raw `to` stays in the payload for execution and
# the review page. Worded to be true whoever staged the action: an `sms`
# from the MCP server can text a number that is not the patient's own.
RECIPIENT_LABELS = {
    'phone-call': 'a phone number',
    'sms': 'a phone number',
    'form-fill': 'a form',
    'insurance-call': 'an insurer',
    'webhook-poster': 'a webhook',
    'curatr-fix': 'your record',
    # Which business a person calls is health-adjacent: the label stays
    # fixed and the contact's own name never reaches summary().
    'delegated-call': 'a saved contact',
}

# The only `to` values summary() passes through, per kind: fixed labels a
# caller writes, never free text. Matched exactly (no strip, no casefold),
# so a near miss falls back to the kind's label. Scoped by kind so a call
# to a third party cannot be announced as going to "your phone". 'your
# phone' is CareAgents' text_self.RECIPIENT_LABEL; it is retyped rather
# than imported because importing careagents loads the whole consumer app
# into the engine. tests/test_actions_models.py pins the two together.
# 'patient' is the label r6/smbp/outreach.py stages its reminders with.
SAFE_TO_LABELS = {
    'sms': frozenset({'your phone', 'patient'}),
}

# Legal status transitions. awaiting_confirmation is the out-of-band gate:
# commit submits (proposed->awaiting_confirmation), the human's approval claims
# (awaiting_confirmation->executing). expiry from awaiting_confirmation is the
# COMMON path (proposals linger hours awaiting a human). needs_review = executed
# but outcome unconfirmable (carries evidence). unknown = post-possible-send.
_TRANSITIONS = {
    'proposed': {'awaiting_confirmation', 'expired'},
    'awaiting_confirmation': {'executing', 'declined', 'expired'},
    'executing': {'completed', 'failed', 'needs_review', 'unknown'},
    'completed': set(),
    'failed': set(),
    'needs_review': set(),
    'expired': set(),
    # A person who read the proposal and said no. Terminal, reachable only
    # from awaiting_confirmation, and only through the decline route: never
    # synthesized from a timeout, which is what `expired` records (#520).
    'declined': set(),
    'unknown': {'completed', 'failed', 'needs_review'},
}


def _utcnow():
    # Stored naive-UTC; columns aren't timezone-aware, so this matches what other models' aware defaults become after DB round-trip.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PayloadSealed(RuntimeError):
    """A write to payload_json after a confirmation exists for the action.
    Same idiom as the AuditEvent immutability listeners in r6/models.py."""


class ProposedAction(db.Model):
    __tablename__ = 'proposed_actions'

    id = db.Column(db.String(64), primary_key=True,
                   default=lambda: str(uuid.uuid4()))
    tenant_id = db.Column(db.String(64), nullable=False, index=True)
    kind = db.Column(db.String(32), nullable=False)
    payload_json = db.Column(db.Text, nullable=False)
    # 32, not 16: 'awaiting_confirmation' is 21 chars. SQLite ignores varchar
    # width so tests can't catch truncation at write time — Postgres raises
    # StringDataRightTruncation. Width is asserted against the state map in
    # tests/actions/test_state_transitions.py; schema_sync auto-widens the
    # live column at boot when the model length exceeds it.
    status = db.Column(db.String(32), nullable=False, default='proposed')
    external_ref = db.Column(db.String(128), nullable=True)
    outcome_summary = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=_utcnow)
    updated_at = db.Column(db.DateTime, default=_utcnow, onupdate=_utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)

    # Attempt ledger (crash-recovery; see r6/actions/state.py + the ops reaper).
    # attempt_id = idempotency key set at claim; provider_request_at is stamped
    # immediately before the provider POST so a crash is distinguishable:
    # claimed-but-never-called (safe to fail) vs called-but-unresolved (review).
    attempt_id = db.Column(db.String(64), nullable=True)
    claimed_at = db.Column(db.DateTime, nullable=True)
    provider_request_at = db.Column(db.DateTime, nullable=True)

    def __init__(self, tenant_id, kind, payload, **kwargs):
        if kind not in VALID_KINDS:
            raise ValueError('Unsupported action kind: %s' % kind)
        super().__init__(
            tenant_id=tenant_id,
            kind=kind,
            payload_json=json.dumps(payload),
            expires_at=_utcnow() + timedelta(minutes=PROPOSAL_TTL_MINUTES),
            **kwargs,
        )

    def is_expired(self):
        return _utcnow() >= self.expires_at

    @validates('payload_json')
    def _seal_payload_once_confirmed(self, key, value):
        """The confirmation is the human's signature over the payload they
        saw; once one exists the payload is what was approved, and any write
        to it means the ledger cannot say what was (human-gate spec §9 R2,
        #528). Fires on every ORM assignment, including __init__ — a new row
        has no id, so no confirmation, so construction passes. Bulk
        Query.update() never reaches a validator; transition_action() refuses
        payload_json in **fields for that writer."""
        # Local import: confirmations.py imports _utcnow from this module.
        from r6.actions.confirmations import has_confirmation
        if self.id is not None and has_confirmation(self.id):
            raise PayloadSealed(
                'payload_json is sealed: a confirmation exists for action %s'
                % self.id)
        return value

    @property
    def payload(self):
        return json.loads(self.payload_json)

    def summary(self):
        """PHI-safe representation — the only shape allowed in audit/notify."""
        to = self.payload.get('to')
        if (not isinstance(to, str)
                or to not in SAFE_TO_LABELS.get(self.kind, ())):
            to = RECIPIENT_LABELS.get(self.kind, 'a recipient')
        return {
            'id': self.id,
            'kind': self.kind,
            'to': to,
            'status': self.status,
            'expires_at': self.expires_at.replace(tzinfo=None).isoformat() + 'Z',
        }

    def to_dict(self):
        """Full representation for the owning tenant (includes draft)."""
        if self.kind == 'delegated-call':
            return self._call_view()
        d = self.summary()
        d['payload'] = self.payload
        d['external_ref'] = self.external_ref
        d['outcome_summary'] = self.outcome_summary
        return d

    def _call_view(self):
        """A call plan holds the number called and, on a person-identified
        call, the person's name and callback number (a service-identified
        call holds the service's name and calling line instead), which an
        agent's tenant token must not read. It gets
        the summary, each disclosure's slot name and source, and the fixed
        outcome code; the values and the script stay on the approval page."""
        d = self.summary()
        d['disclosures'] = [
            {'slot': x.get('slot'), 'source': x.get('source')}
            for x in self.payload.get('disclosures', [])
            if isinstance(x, dict)]
        d['outcome_summary'] = self.outcome_summary
        return d
