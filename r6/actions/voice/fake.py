"""The fake voice provider: a scripted callee for tests. It places no call.

It records what it was asked to place, and fetch_call answers from `calls`,
a provider_ref -> CallEvent map a test fills in. It verifies webhooks in
either of the two shapes real providers use, so the webhook route can be
tested against both before one provider is chosen:

- 'timestamped-hmac': HMAC-SHA256 over "<timestamp>.<body>", with the
  timestamp in its own header and a five-minute tolerance;
- 'shared-secret': HMAC-SHA256 over the body alone.

Its preflight refuses in production, and without a signing secret. While it
refuses, no webhook verifies either.
"""
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone

from r6.actions.voice import CallEvent, PlacedCall
from r6.constant_time import equal

SIGNATURE_HEADER = 'x-fake-signature'
TIMESTAMP_HEADER = 'x-fake-timestamp'
TOLERANCE_S = 300
MAX_TIMESTAMP_DIGITS = 12


class FakeVoiceProvider:
    name = 'fake'
    required_env = ()
    signing_secret_env = 'FAKE_VOICE_SIGNING_SECRET'

    def __init__(self, signature_mode='timestamped-hmac'):
        if signature_mode not in ('timestamped-hmac', 'shared-secret'):
            raise ValueError('unknown signature mode: %s' % signature_mode)
        self.signature_mode = signature_mode
        self.placed = []      # one dict of place_call kwargs per call
        self.calls = {}       # provider_ref -> CallEvent, for fetch_call
        self.fetched = []
        self.released = []    # (release_ref, call records then stored)
        self.transport_error = None   # set to outcome_unknown to raise
        self.next_ref = None          # set to override the ref it returns

    def _secret(self):
        return os.environ.get(self.signing_secret_env, '')

    def preflight(self):
        reasons = []
        if os.environ.get('FLASK_ENV') == 'production':
            reasons.append('the fake provider places no call')
        if not self._secret():
            reasons.append('%s is not set' % self.signing_secret_env)
        return reasons

    def place_call(self, *, to_e164, first_message, agent_prompt,
                   voicemail_message, outcome_schema, max_duration_s, metadata, idempotency_key):
        if self.transport_error is not None:
            from r6.actions.rails import _ProviderTransportError
            raise _ProviderTransportError(outcome_unknown=self.transport_error)
        ref = ('fake_' + uuid.uuid4().hex if self.next_ref is None
               else self.next_ref)
        self.placed.append(dict(
            to_e164=to_e164, first_message=first_message,
            agent_prompt=agent_prompt, voicemail_message=voicemail_message,
            outcome_schema=outcome_schema,
            max_duration_s=max_duration_s, metadata=metadata,
            idempotency_key=idempotency_key, provider_ref=ref))
        return PlacedCall(provider_ref=ref)

    def sign(self, raw_body, timestamp=None):
        """The headers a genuine fake webhook would carry."""
        secret = self._secret().encode()
        if self.signature_mode == 'shared-secret':
            return {SIGNATURE_HEADER: hmac.new(
                secret, raw_body, hashlib.sha256).hexdigest()}
        ts = str(int(time.time()) if timestamp is None else timestamp)
        return {TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: hmac.new(
            secret, ts.encode() + b'.' + raw_body, hashlib.sha256).hexdigest()}

    def verify_webhook(self, headers, raw_body):
        if self.preflight():   # no call it could have placed: refuse all
            return False
        lowered = {k.lower(): v for k, v in headers.items()}
        given = lowered.get(SIGNATURE_HEADER, '')
        if self.signature_mode == 'timestamped-hmac':
            ts = lowered.get(TIMESTAMP_HEADER, '')
            # The length first: int() and the subtraction raise on a huge one.
            if (len(ts) > MAX_TIMESTAMP_DIGITS
                    or not (ts.isascii() and ts.isdigit())
                    or abs(time.time() - int(ts)) > TOLERANCE_S):
                return False
        expected = self.sign(raw_body, timestamp=lowered.get(TIMESTAMP_HEADER))
        return equal(given, expected[SIGNATURE_HEADER])

    def parse_event(self, raw_body):
        """A CallEvent, or ValueError for a body of the wrong shape."""
        data = json.loads(raw_body)
        if not isinstance(data, dict):
            raise ValueError('a webhook body is a JSON object')
        try:
            return self._event(data)
        except (TypeError, OverflowError) as exc:
            raise ValueError('malformed webhook body') from exc

    def _event(self, data):

        def when(key):
            value = data.get(key)
            if not value:
                return None
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:   # stored naive UTC
                parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            return parsed

        return CallEvent(
            provider_ref=str(data.get('provider_ref') or ''),
            metadata_action_id=str(data.get('action_id') or ''),
            metadata_tenant_id=str(data.get('tenant_id') or ''),
            terminal=data.get('terminal') is True,
            release_ref=(str(data.get('release_ref') or '')
                         if data.get('terminal') is True else ''),
            disposition=str(data.get('disposition') or 'unknown'),
            turns=tuple((str(r), str(t)) for r, t in data.get('turns') or ()),
            extracted=dict(data.get('extracted') or {}),
            started_at=when('started_at'), ended_at=when('ended_at'))

    def release(self, release_ref):
        """Nothing to delete: it stores nothing for a call. It notes what it
        was asked to release, and when, so a test can see both."""
        from r6.actions.call_records import CallRecord
        self.released.append((release_ref, CallRecord.query.count()))

    def fetch_call(self, provider_ref):
        self.fetched.append(provider_ref)
        return self.calls.get(provider_ref)
