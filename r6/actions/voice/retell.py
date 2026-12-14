"""The Retell AI voice adapter.

Retell cannot take a whole prompt in the call request: a per-call override
reaches the first message but not the prompt. So each call gets its own
Retell LLM, created with the sealed prompt and first message verbatim, and
the call runs the configured agent with that LLM as its response engine.
The prompt therefore stays inside what the person approved. No dynamic
variable is sent at all; the opaque action, attempt and tenant ids travel
as metadata, which Retell stores and returns in the signed webhook body but
never puts in a prompt. Retell holds each call's prompt, transcript and
metadata under a signed Business Associate Agreement; the runbook says what
an environment must check before real details go over the line.

The per-call LLM has only end_call and press_digit, no knowledge base and
no MCP server. The agent it runs under is the operator's, so preflight
reads it, and its stored LLM, and refuses to run if a tool, knowledge base,
MCP server or contact memory is attached, or if its webhook does not point
at PUBLIC_BASE_URL.

Webhooks are signed with X-Retell-Signature, "v=<ms>,d=<hex>", an
HMAC-SHA256 of the raw body followed by the timestamp, keyed by the API key
that carries the webhook badge, so rotating the key rotates verification.
Only call_analyzed is terminal: it is the event that carries the
extraction, and the call record is written once.
"""
import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import fields as dataclass_fields
from datetime import datetime, timezone

from r6.actions.rails import _ProviderTransportError, _safe_json, _safe_request
from r6.actions.voice import CallEvent, PlacedCall
from r6.constant_time import equal

API = 'https://api.retellai.com'
SIGNATURE_HEADER = 'x-retell-signature'
TOLERANCE_MS = 5 * 60 * 1000
# Bounded: an unbounded digit run would make int() raise past 4300 digits.
_SIGNATURE = re.compile(r'v=([0-9]{1,16}),d=([0-9a-f]{64})')

#: The tools a call may use: hanging up, and keypad tones for phone menus.
CALL_TOOLS = (
    {'type': 'end_call', 'name': 'end_call',
     'description': 'End the call when the call rules say to.'},
    {'type': 'press_digit', 'name': 'press_digit',
     'description': 'Press a keypad digit to move through a phone menu. '
                    'Never to enter a fact about the person.'},
)
_ALLOWED_TOOL_TYPES = frozenset(t['type'] for t in CALL_TOOLS)

#: Sealed outcome type -> Retell post-call analysis type.
_ANALYSIS_TYPES = {'bool': 'boolean', 'enum': 'enum', 'datetime': 'string',
                   'string': 'string'}

#: Retell disconnection_reason -> disposition. Only reasons that prove the
#: call never connected map to a failed disposition. Anything not listed,
#: including mid-call errors, is 'unknown', which a person reviews.
_DISPOSITIONS = {
    'dial_no_answer': 'no_answer',
    'dial_busy': 'busy',
    'dial_failed': 'failed_to_connect',
    'invalid_destination': 'failed_to_connect',
    'voicemail_reached': 'voicemail',
    'ivr_reached': 'ivr_only',
    'max_duration_reached': 'ended_by_limit',
    'user_hangup': 'human',
    'agent_hangup': 'human',
}

_ROLES = {'agent': 'agent', 'user': 'callee'}

#: Whether CallEvent carries the tenant the call was placed with. The field
#: arrives with the signed-webhook change; until then the adapter still reads
#: the tenant from metadata but has nowhere to put it.
_EVENT_HAS_TENANT = 'metadata_tenant_id' in {
    f.name for f in dataclass_fields(CallEvent)}


def _now_ms():
    return int(time.time() * 1000)


def _refuse():
    """Nothing was sent, so nothing was dialled. Pinned by
    test_a_schema_missing_a_quote_is_refused_before_any_request,
    test_a_variable_in_sealed_text_is_refused_before_any_request and
    test_a_failed_llm_create_dials_nothing."""
    return _ProviderTransportError(outcome_unknown=False)


def _describe(name, kind):
    words = name.replace('_', ' ')
    if name.endswith('_quote'):
        return ('The exact words the other party (not the agent) said about '
                '%s, copied from the transcript. Empty if they said nothing '
                'about it.' % words[:-len(' quote')])
    if kind == 'datetime':
        return ('%s, as an ISO 8601 date and time, from what the other '
                'party said.' % words)
    return '%s, from what the other party said.' % words


def analysis_fields(outcome_schema):
    """Retell post_call_analysis_data for the sealed outcome schema, field
    for field. Refuses a schema with an unknown type, or a field without its
    `<field>_quote` string sibling: grounding needs the callee's words."""
    fields = outcome_schema.get('fields') if isinstance(
        outcome_schema, dict) else None
    if not isinstance(fields, list) or not fields:
        raise _refuse()
    types = {}
    out = []
    for field in fields:
        name = field.get('name') if isinstance(field, dict) else None
        kind = field.get('type') if isinstance(field, dict) else None
        if not isinstance(name, str) or kind not in _ANALYSIS_TYPES:
            raise _refuse()
        types[name] = kind
        item = {'type': _ANALYSIS_TYPES[kind], 'name': name,
                'description': _describe(name, kind), 'required': False}
        if kind == 'enum':
            values = field.get('values')
            if not isinstance(values, list) or not values:
                raise _refuse()
            item['choices'] = list(values)
        out.append(item)
    for name, kind in types.items():
        if not name.endswith('_quote') and types.get(
                name + '_quote') != 'string':
            raise _refuse()
    return out


class RetellVoiceProvider:
    name = 'retell'
    required_env = ('RETELL_API_KEY', 'RETELL_AGENT_ID', 'RETELL_FROM_NUMBER')
    signing_secret_env = 'RETELL_API_KEY'

    def _key(self):
        return os.environ.get('RETELL_API_KEY', '')

    def _headers(self):
        return {'Authorization': 'Bearer %s' % self._key()}

    def _get(self, path, **params):
        """The decoded body of a 200, else None. Transport errors raise."""
        resp = _safe_request('GET', API + path, headers=self._headers(),
                             params=params or None)
        if resp.status_code != 200:
            return None
        body = _safe_json(resp)
        return body if isinstance(body, dict) else None

    # --- preflight ------------------------------------------------------

    def preflight(self):
        missing = [k for k in self.required_env if not os.environ.get(k)]
        if missing:
            return ['%s is not set' % k for k in missing]
        base = os.environ.get('PUBLIC_BASE_URL', '').strip().rstrip('/')
        if not base:
            return ['PUBLIC_BASE_URL is not set']
        try:
            agent = self._get('/get-agent/%s' % os.environ['RETELL_AGENT_ID'],
                              version='latest')
            engine = (agent or {}).get('response_engine') or {}
            llm = (self._get('/get-retell-llm/%s' % engine['llm_id'])
                   if engine.get('type') == 'retell-llm'
                   and engine.get('llm_id') else None)
        except _ProviderTransportError:
            return ['the agent could not be read']
        if agent is None:
            return ['the agent could not be read']
        reasons = []
        if engine.get('type') != 'retell-llm' or llm is None:
            reasons.append('the agent does not run a readable Retell LLM')
        if agent.get('pre_session_tools') or agent.get('post_session_tools'):
            reasons.append('the agent has session tools attached')
        memory = agent.get('contact_memory_config') or {}
        if memory.get('enable_read') or memory.get('enable_update'):
            reasons.append('the agent has contact memory turned on')
        webhook = agent.get('webhook_url') or ''
        if not webhook.startswith(base + '/'):
            reasons.append('the agent webhook is not under PUBLIC_BASE_URL')
        # Unset (absent or null) defaults to call_started, call_ended and
        # call_analyzed, per Retell's agent schema; only a list set without
        # call_analyzed is refused.
        events = agent.get('webhook_events')
        if events is not None and 'call_analyzed' not in events:
            reasons.append('the agent webhook does not receive call_analyzed')
        if llm is not None:
            if llm.get('knowledge_base_ids'):
                reasons.append('the agent LLM has a knowledge base attached')
            if llm.get('mcps') or llm.get('states'):
                reasons.append('the agent LLM has MCP servers or states')
            tools = llm.get('general_tools') or []
            if any(t.get('type') not in _ALLOWED_TOOL_TYPES for t in tools):
                reasons.append('the agent LLM has a tool beyond end_call '
                               'and press_digit')
        return reasons

    # --- placing a call -------------------------------------------------

    def place_call(self, *, to_e164, first_message, agent_prompt,
                   voicemail_message, outcome_schema, max_duration_s,
                   metadata, idempotency_key):
        # Retell fills {{name}} in prompts and messages from variables it
        # holds itself (contact memory among them). Sealed text never
        # carries one.
        if any('{{' in text for text in
               (first_message, agent_prompt, voicemail_message)):
            raise _refuse()
        analysis = analysis_fields(outcome_schema)

        # The LLM is created before anything dials: any failure here,
        # including a timeout, leaves nothing dialled
        # (test_a_failed_llm_create_dials_nothing,
        # test_a_timed_out_llm_create_is_never_sent).
        try:
            resp = _safe_request('POST', API + '/create-retell-llm',
                                 headers=self._headers(), json={
                                     'general_prompt': agent_prompt,
                                     'begin_message': first_message,
                                     'start_speaker': 'user',
                                     'general_tools': list(CALL_TOOLS),
                                     'knowledge_base_ids': [],
                                 })
            llm = _safe_json(resp) if resp.status_code in (200, 201) else {}
        except _ProviderTransportError:
            raise _refuse() from None
        llm_id = llm.get('llm_id') if isinstance(llm, dict) else None
        if not llm_id:
            raise _refuse()

        resp = _safe_request('POST', API + '/v2/create-phone-call',
                             headers=self._headers(), json={
            'from_number': os.environ.get('RETELL_FROM_NUMBER', ''),
            'to_number': to_e164,
            'override_agent_id': os.environ.get('RETELL_AGENT_ID', ''),
            'override_agent_version': 'latest',
            'agent_override': {'agent': {
                'response_engine': {'type': 'retell-llm', 'llm_id': llm_id},
                'max_call_duration_ms': max_duration_s * 1000,
                'voicemail_option': {'action': {
                    'type': 'static_text', 'text': voicemail_message}},
                'post_call_analysis_data': analysis,
            }},
            'metadata': dict(metadata),
            'idempotency_key': idempotency_key,
        })
        if resp.status_code not in (200, 201):
            # A refusal (4xx) placed nothing. A server error may have
        # (test_a_refused_call_is_classified).
            raise _ProviderTransportError(
                outcome_unknown=resp.status_code >= 500)
        call = _safe_json(resp)
        ref = call.get('call_id') if isinstance(call, dict) else None
        # An empty ref is the rail's to judge: it may have dialled
        # (test_empty_provider_ref_is_failed_and_outcome_unknown).
        return PlacedCall(provider_ref=ref if isinstance(ref, str) else '')

    # --- webhooks and reconcile -----------------------------------------

    def verify_webhook(self, headers, raw_body):
        secret = self._key()
        if not secret:
            return False
        lowered = {k.lower(): v for k, v in headers.items()}
        match = _SIGNATURE.fullmatch(lowered.get(SIGNATURE_HEADER, ''))
        if not match:
            return False
        stamp, given = match.groups()
        if abs(_now_ms() - int(stamp)) > TOLERANCE_MS:
            return False
        expected = hmac.new(secret.encode(), raw_body + stamp.encode(),
                            hashlib.sha256).hexdigest()
        return equal(given, expected)

    def parse_event(self, raw_body):
        """The event in a verified body. A body that is not the documented
        shape raises ValueError; a missing tenant is not an error here."""
        data = json.loads(raw_body)
        if not isinstance(data, dict) or not isinstance(data.get('call'),
                                                        dict):
            raise ValueError('not a Retell call event')
        return _event(data['call'],
                      terminal=data.get('event') == 'call_analyzed')

    def fetch_call(self, provider_ref):
        call = self._get('/v2/get-call/%s' % provider_ref)
        if call is None:
            return None
        # Terminal only once the analysis, and with it the extraction, is in.
        return _event(call, terminal=call.get('call_status') in (
            'ended', 'error', 'not_connected') and 'call_analysis' in call)


def _when(ms):
    if not isinstance(ms, int) or isinstance(ms, bool):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(
        tzinfo=None)


def call_metadata(call):
    """(action_id, tenant_id) from a call's metadata, as place_call sent
    them and the signed body returns them. Either may be ''."""
    metadata = call.get('metadata') or {}
    if not isinstance(metadata, dict):
        raise ValueError('call metadata is not an object')
    return (str(metadata.get('action_id') or ''),
            str(metadata.get('tenant_id') or ''))


def _event(call, *, terminal):
    analysis = call.get('call_analysis') or {}
    if not isinstance(analysis, dict):
        raise ValueError('call_analysis is not an object')
    reason = call.get('disconnection_reason')
    disposition = _DISPOSITIONS.get(reason, 'unknown') if terminal \
        else 'unknown'
    if terminal and disposition == 'human' and analysis.get('in_voicemail'):
        disposition = 'voicemail'
    action_id, tenant_id = call_metadata(call)
    utterances = call.get('transcript_object') or ()
    if not isinstance(utterances, list) or not all(
            isinstance(u, dict) for u in utterances):
        raise ValueError('transcript_object is not a list of utterances')
    turns = tuple((_ROLES[u['role']], str(u.get('content') or ''))
                  for u in utterances if u.get('role') in _ROLES)
    extracted = analysis.get('custom_analysis_data') or {}
    extra = {'metadata_tenant_id': tenant_id} if _EVENT_HAS_TENANT else {}
    return CallEvent(
        provider_ref=str(call.get('call_id') or ''),
        metadata_action_id=action_id,
        terminal=terminal, disposition=disposition, turns=turns,
        extracted=dict(extracted) if isinstance(extracted, dict) else {},
        started_at=_when(call.get('start_timestamp')),
        ended_at=_when(call.get('end_timestamp')), **extra)
