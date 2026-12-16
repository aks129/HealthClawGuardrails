"""The Retell AI voice adapter.

Retell cannot take a whole prompt in the call request: a per-call override
reaches the first message but not the prompt. So each call gets its own
Retell LLM, created with the sealed prompt and first message verbatim, and
the call runs the configured agent with that LLM as its response engine.
No dynamic variable is sent at all
(test_place_call_sends_only_the_sealed_fields); the action, attempt and
tenant ids travel as metadata, which Retell returns in the signed webhook
body but never puts in a prompt. A business associate agreement must be in
place before any call carries health information; the runbook has the
operator check it.

Two limits on "the approved prompt is the prompt". Retell documents that the
per-call response engine replaces the agent's, but its call object does not
say which one ran, so nothing here can check it after the call: the runbook
checks it by hand on a supervised call first. And two texts the person does
not see also reach the model, both fixed here: the tool descriptions and the
extraction-field descriptions.

The per-call LLM has only end_call and press_digit, no knowledge base and
no MCP server. The agent it runs under is the operator's, so preflight
reads it, and its stored LLM, and refuses to run if a tool, knowledge base,
MCP server, contact memory, handbook or rewriting mode is attached, or if
its webhook does not point at PUBLIC_BASE_URL. Retell's schema makes those
fields optional, so an absent one reads as unset, except contact memory,
which must be there and off
(test_preflight_refuses_with_one_reason_per_branch).

Retell records every call while it runs, and by default keeps the recording
and transcript. Preflight therefore also requires data_storage_setting
"basic_attributes_only", under which Retell says the webhook still carries
the whole call and the recording, transcript and logs are deleted about 10
minutes after it finishes processing, and opt_in_signed_url, without which
the recording's link is open to anyone who has it. The price: once deleted,
get-call cannot give the content back, so a webhook that never lands is a
transcript lost, and reconcile sends that call to a person
(test_reconcile_after_deletion_goes_to_a_person).

Webhooks are signed with X-Retell-Signature, "v=<ms>,d=<hex>", an
HMAC-SHA256 of the raw body followed by the timestamp, keyed by the API key
that carries the webhook badge, so rotating the key rotates verification
(test_verify_webhook_accepts_the_sdk_test_vector). Only call_analyzed is
terminal: it is the event that carries the extraction, and the call record
is written once (test_call_analyzed_is_the_terminal_event).
"""
import hashlib
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

from r6.actions.rails import _ProviderTransportError, _safe_json, _safe_request
from r6.actions.voice import CallEvent, PlacedCall
from r6.constant_time import equal

API = 'https://api.retellai.com'
SIGNATURE_HEADER = 'x-retell-signature'
# A body can be replayed inside this window; the webhook route stores one
# record per action and moves its state once, so a replay changes nothing.
TOLERANCE_MS = 5 * 60 * 1000
# The timestamp's length is bounded here, before int() or any arithmetic
# sees it: int() raises past 4300 digits.
_SIGNATURE = re.compile(r'v=([0-9]{1,16}),d=([0-9a-f]{64})')

#: The tools a call may use: hanging up, and keypad tones for phone menus.
CALL_TOOLS = (
    {'type': 'end_call', 'name': 'end_call',
     'description': 'End the call when the call rules say to.'},
    {'type': 'press_digit', 'name': 'press_digit',
     'description': 'Press a keypad digit to move through a phone menu. '
                    'Never to enter a fact about the person.'},
)
CALL_TOOL_TYPES = tuple(t['type'] for t in CALL_TOOLS)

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
    'user_hangup': 'human',    # only if the call says so: _disposition
    'agent_hangup': 'human',
}

_ROLES = {'agent': 'agent', 'user': 'callee'}


def _part(value):
    """An id as one path segment."""
    return quote(str(value), safe='')


def _now_ms():
    return int(time.time() * 1000)


def _refuse():
    """Nothing was sent, so nothing was dialled. Pinned by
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
    for field. The rail's validate is the one check of that schema's shape,
    and execute runs it before any call here."""
    out = []
    for field in outcome_schema['fields']:
        name, kind = field['name'], field['type']
        item = {'type': _ANALYSIS_TYPES[kind], 'name': name,
                'description': _describe(name, kind), 'required': False}
        if kind == 'enum':
            item['choices'] = list(field['values'])
        out.append(item)
    return out


def _rewrites(agent):
    """Whether the agent adds provider prompt text to a call or rewrites
    what it says. An empty handbook entry is on: it uses Retell's prompt."""
    books = agent.get('handbook_config') or {}
    return (agent.get('enable_expressive_mode')
            or agent.get('enable_colloquial_model')
            or not isinstance(books, dict)
            or any(v is not None and v is not False for v in books.values()))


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
            agent = self._get('/get-agent/%s' % _part(
                os.environ['RETELL_AGENT_ID']), version='latest')
            engine = (agent or {}).get('response_engine')
            engine = engine if isinstance(engine, dict) else {}
            llm = (self._get('/get-retell-llm/%s' % _part(engine['llm_id']))
                   if engine.get('type') == 'retell-llm'
                   and engine.get('llm_id') else None)
        except _ProviderTransportError:
            return ['the agent could not be read']
        if agent is None:
            return ['the agent could not be read']
        reasons = []
        if llm is None:
            reasons.append('the agent does not run a readable Retell LLM')
        if agent.get('pre_session_tools') or agent.get('post_session_tools'):
            reasons.append('the agent has session tools attached')
        # Explicit: an agent made by API reads contact memory by default.
        memory = agent.get('contact_memory_config')
        if not isinstance(memory, dict) or any(
                memory.get(k) is not False
                for k in ('enable_read', 'enable_update')):
            reasons.append('the agent does not have contact memory '
                           'explicitly off')
        if agent.get('data_storage_setting') != 'basic_attributes_only':
            reasons.append('the agent may keep transcripts and recordings')
        if agent.get('opt_in_signed_url') is not True:
            reasons.append('the agent does not sign its recording links')
        if _rewrites(agent):
            reasons.append('the agent adds provider prompt text or rewrites '
                           'what it says (handbook, expressive or '
                           'colloquial mode)')
        webhook = agent.get('webhook_url')
        if not isinstance(webhook, str) or not webhook.startswith(base + '/'):
            reasons.append('the agent webhook is not under PUBLIC_BASE_URL')
        # Unset (absent or null) defaults to call_started, call_ended and
        # call_analyzed, per Retell's agent schema; only a list set without
        # call_analyzed is refused.
        events = agent.get('webhook_events')
        if events is not None and (not isinstance(events, list)
                                   or 'call_analyzed' not in events):
            reasons.append('the agent webhook does not receive call_analyzed')
        if llm is not None:
            if llm.get('knowledge_base_ids'):
                reasons.append('the agent LLM has a knowledge base attached')
            if llm.get('mcps') or llm.get('states'):
                reasons.append('the agent LLM has MCP servers or states')
            tools = llm.get('general_tools') or []
            if not isinstance(tools, list) or any(
                    not isinstance(t, dict)
                    or t.get('type') not in CALL_TOOL_TYPES for t in tools):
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
            unknown = resp.status_code >= 500
            if not unknown:
                self._delete_llm(llm_id)
            raise _ProviderTransportError(outcome_unknown=unknown)
        call = _safe_json(resp)
        ref = call.get('call_id') if isinstance(call, dict) else None
        # An empty ref is the rail's to judge: it may have dialled
        # (test_empty_provider_ref_is_failed_and_outcome_unknown).
        return PlacedCall(provider_ref=ref if isinstance(ref, str) else '')

    def _delete_llm(self, llm_id):
        """Remove a per-call LLM no call is using: it holds the person's
        name and number. Best effort; a call that was placed keeps its LLM
        until #1259."""
        try:
            _safe_request('DELETE', API + '/delete-retell-llm/%s'
                          % _part(llm_id), headers=self._headers())
        except _ProviderTransportError:
            pass   # _safe_request has logged it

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
        """The event in a verified body. Only ValueError for a body that is
        not the documented shape; a missing tenant is '' and the route's to
        refuse."""
        try:
            data = json.loads(raw_body)
            return _event(data['call'],
                          terminal=data['event'] == 'call_analyzed')
        except _NOT_THE_SHAPE as exc:
            raise ValueError('not a Retell call event') from exc

    def fetch_call(self, provider_ref):
        call = self._get('/v2/get-call/%s' % _part(provider_ref))
        if call is None:
            return None
        # Terminal only while the analysis, and with it the extraction, is
        # there. Absent or empty means not analysed yet, or already deleted:
        # either way this is not the call's record.
        try:
            return _event(call, terminal=call.get('call_status') in (
                'ended', 'error', 'not_connected')
                and bool(call.get('call_analysis')))
        except _NOT_THE_SHAPE:
            return None   # reconcile sends it to a person


#: What reading a JSON value of the wrong type, size or depth raises.
_NOT_THE_SHAPE = (ValueError, TypeError, AttributeError, KeyError,
                  OverflowError, OSError, RecursionError)


def _when(ms):
    if not isinstance(ms, int) or isinstance(ms, bool):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(
        tzinfo=None)


def _disposition(call, analysis, extracted):
    disposition = _DISPOSITIONS.get(call.get('disconnection_reason'),
                                    'unknown')
    if disposition == 'human':
        # Who hung up does not show who was there, so a person needs the
        # call's own answer to say so. Both end needs_review either way.
        if analysis.get('in_voicemail'):
            return 'voicemail'
        if extracted.get('reached') != 'human':
            return 'unknown'
    return disposition


def _event(call, *, terminal):
    analysis = call.get('call_analysis') or {}
    extracted = dict(analysis.get('custom_analysis_data') or {})
    # As place_call sent it and the signed body returns it.
    metadata = call.get('metadata') or {}
    return CallEvent(
        provider_ref=str(call.get('call_id') or ''),
        metadata_action_id=str(metadata.get('action_id') or ''),
        metadata_tenant_id=str(metadata.get('tenant_id') or ''),
        terminal=terminal,
        disposition=(_disposition(call, analysis, extracted) if terminal
                     else 'unknown'),
        turns=tuple((_ROLES[u['role']], str(u.get('content') or ''))
                    for u in call.get('transcript_object') or ()
                    if u.get('role') in _ROLES),
        extracted=extracted,
        started_at=_when(call.get('start_timestamp')),
        ended_at=_when(call.get('end_timestamp')))
