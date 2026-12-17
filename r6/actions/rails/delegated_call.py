"""The delegated-call rail: places one call through the voice-provider
adapter named by VOICE_PROVIDER (r6/actions/voice).

The payload is the sealed call plan the person approved. execute() sends its
number, first message, prompt, voicemail message, sealed outcome_schema (as
given, never rebuilt) and duration limit, plus the action, attempt and
tenant ids, and nothing else: no re-rendered text. So the provider does
receive the tenant id, which may be readable and may identify a person: only
tenants with generated ids belong in DELEGATED_CALLS_TENANTS. The provider
returns it in the signed webhook, which refuses an event whose tenant is not
the action's. A call never ends completed. One that connected to anything
ends needs_review; one that never connected ends failed.

Registered only when VOICE_PROVIDER is set, which it is not by default, so a
server that has not chosen a provider has no rail for this kind and a
confirmed call fails loud with no provider request. PUBLIC_BASE_URL is
required too: a provider reports to the webhook configured for its
environment, and a default would point a staging call at production.
"""
import logging
import os
from datetime import timedelta

from r6.actions import errors, voice
from r6.actions.call_records import record_terminal_event
from r6.actions.models import _utcnow
from r6.actions.playbooks import OUTCOME_TYPES, QUOTE_SUFFIX
from r6.actions.rails import _ProviderTransportError, reconcile_needs_review
from r6.actions.registry import ExecutionResult, register_executor

logger = logging.getLogger(__name__)

#: The webhook gets this long past the call's own limit before reconcile
#: asks the provider.
RECONCILE_GRACE = timedelta(minutes=10)


def _text(value):
    return isinstance(value, str) and bool(value)


def _get(field, key):
    return field.get(key) if isinstance(field, dict) else None


def _keys(field, allowed):
    return isinstance(field, dict) and set(field) == allowed


def _value_ok(field):
    """An outcome field: an outcome type, never `string`; keys `name` and
    `type`, plus `values` on an enum and only there, a non-empty list of
    text."""
    kind = _get(field, 'type')
    if kind not in OUTCOME_TYPES:
        return False
    if kind != 'enum':
        return _keys(field, {'name', 'type'})
    values = _get(field, 'values')
    return (_keys(field, {'name', 'type', 'values'})
            and isinstance(values, list) and bool(values)
            and all(_text(v) for v in values))


def _quote_ok(quote, value):
    """The quote sibling of `value`: named `<name>_quote`, typed string,
    with no other keys."""
    name = _get(value, 'name')
    return (isinstance(name, str)
            and _get(quote, 'name') == name + QUOTE_SUFFIX
            and _get(quote, 'type') == 'string'
            and _keys(quote, {'name', 'type'}))


def _outcome_schema_ok(schema, outcome_fields):
    """The sealed extraction schema: value field, then its `<name>_quote`,
    pair after pair, the value fields naming the plan's outcome_fields in
    order. No unpaired, extra or misplaced quote, and no key beyond those
    named above. Adapters read it as given; nothing here fills it in."""
    fields = _get(schema, 'fields')
    if not (isinstance(fields, list) and bool(fields)
            and len(fields) == 2 * len(outcome_fields)):
        return False
    values, quotes = fields[0::2], fields[1::2]
    # All three run on every schema that has the right length, so each must
    # be total: none may lean on another having passed first.
    names_ok = [_get(f, 'name') for f in values] == outcome_fields
    values_ok = all(_value_ok(f) for f in values)
    pairs_ok = all(_quote_ok(q, v) for v, q in zip(values, quotes))
    return names_ok and values_ok and pairs_ok


def _not_configured(action, reason):
    # One fixed reason code per cause, so an operator can tell them apart.
    # Never the preflight's own text, never anything from the payload.
    logger.warning('delegated-call %s not placed: %s', action.id, reason)
    return ExecutionResult(status='failed',
                           error=errors.PROVIDER_NOT_CONFIGURED)


class DelegatedCallExecutor:
    kind = 'delegated-call'
    required_env = ('VOICE_PROVIDER', 'PUBLIC_BASE_URL')

    def validate(self, payload):
        contact = payload.get('contact')
        limits = payload.get('limits')
        fields = payload.get('outcome_fields')
        limit = limits.get('max_duration_s') if isinstance(limits, dict) else None
        if (payload.get('plan_version') != 1
                or not isinstance(contact, dict)
                or not _text(contact.get('phone_e164'))
                or not _text(payload.get('first_message'))
                or not _text(payload.get('agent_prompt'))
                or not _text(payload.get('voicemail_message'))
                or not isinstance(fields, list)
                or not all(_text(f) for f in fields)
                or not _outcome_schema_ok(payload.get('outcome_schema'),
                                          fields)
                or type(limit) is not int or limit <= 0):
            return [errors.PAYLOAD_INVALID]
        return []

    def execute(self, action):
        payload = action.payload
        if self.validate(payload):
            return ExecutionResult(status='failed', error=errors.PAYLOAD_INVALID)
        adapter = voice.get_adapter(os.environ.get('VOICE_PROVIDER'))
        if not os.environ.get('PUBLIC_BASE_URL', '').strip():
            return _not_configured(action, 'no_public_base_url')
        if adapter is None:
            return _not_configured(action, 'unknown_provider')
        if adapter.preflight():
            return _not_configured(action, 'preflight_failed')
        try:
            placed = adapter.place_call(
                to_e164=payload['contact']['phone_e164'],
                first_message=payload['first_message'],
                agent_prompt=payload['agent_prompt'],
                voicemail_message=payload['voicemail_message'],
                outcome_schema=payload['outcome_schema'],
                max_duration_s=payload['limits']['max_duration_s'],
                metadata={'action_id': action.id,
                          'attempt_id': action.attempt_id,
                          'tenant_id': action.tenant_id},
                idempotency_key=action.attempt_id)
        except _ProviderTransportError as exc:
            return ExecutionResult(status='failed', error=errors.PROVIDER_ERROR,
                                   outcome_unknown=exc.outcome_unknown)
        if not placed.provider_ref:
            # It answered, so it may have dialled; with no ref nothing can
            # ask it what happened.
            return ExecutionResult(status='failed', error=errors.PROVIDER_ERROR,
                                   outcome_unknown=True)
        return ExecutionResult(status='executing',
                               provider_ref=placed.provider_ref)

    def reconcile(self, action):
        """Ask the provider about a call whose webhook never came. Before
        the call's limit plus RECONCILE_GRACE it is still running. After it,
        a call the provider cannot account for needs review: it may have
        connected, and it is never redialled.

        Once the provider says the call is over, with its content or with it
        gone, it also asks the provider to delete the call's script
        (voice.release, at both sites below: best effort, and it never
        changes the verdict; test_reconcile_after_deletion_goes_to_a_person)."""
        limit = action.payload.get('limits', {}).get('max_duration_s', 0)
        sent = action.provider_request_at or action.claimed_at
        if sent is not None and _utcnow() < (
                sent + timedelta(seconds=limit) + RECONCILE_GRACE):
            return ExecutionResult(status='executing')
        adapter = voice.get_adapter(os.environ.get('VOICE_PROVIDER'))
        if adapter is None:
            return reconcile_needs_review()
        try:
            event = adapter.fetch_call(action.external_ref)
        except _ProviderTransportError:
            return reconcile_needs_review()
        if (event is None or event.provider_ref != action.external_ref
                or event.metadata_action_id != action.id):
            return reconcile_needs_review()
        if not event.terminal:
            # Over but with its content gone, perhaps: then there is still a
            # script to delete.
            voice.release(adapter, event)
            return reconcile_needs_review()
        state, code = record_terminal_event(action, event, adapter.name)
        voice.release(adapter, event)
        if state == 'failed':
            # The reaper stores a failed verdict's error as outcome_summary;
            # the fixed code (no_answer, busy, ...) is the only text it gets.
            return ExecutionResult(status=state, error=code)
        return ExecutionResult(status=state, outcome={'code': code})


def register():
    if os.environ.get('VOICE_PROVIDER'):
        register_executor(DelegatedCallExecutor())


register()
