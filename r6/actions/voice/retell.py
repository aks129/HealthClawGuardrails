"""The Retell AI voice adapter.

Retell cannot take a whole prompt in the call request: a per-call override
reaches the first message but not the prompt. So each call gets its own
Retell LLM, created with the sealed prompt and first message verbatim, and
the call runs the configured agent with that LLM as its response engine.
No dynamic variable is sent at all
(test_place_call_sends_only_the_sealed_fields); the action, attempt and
tenant ids travel as metadata, which Retell returns in the signed webhook
body but never puts in a prompt: create-phone-call documents metadata as
"for storage purpose only ... Not used for processing"
(https://docs.retellai.com/api-references/create-phone-call; OpenAPI
revision 2026-12-17-a20b09a). No test here can check that; it is Retell's
word. A business associate agreement must be in
place before any call carries health information; the runbook has the
operator check it.

Two limits on "the approved prompt is the prompt". Retell documents that the
per-call response engine replaces the agent's (OpenAPI revision
2026-12-17-a20b09a, "will override the base agent configuration for this
call"), but its call object does not
say which one ran, so nothing here can check it after the call: the runbook
checks it by hand on a supervised call first. And two texts the person does
not see also reach the model, both fixed here: the tool descriptions and
the extraction-field descriptions.

The per-call LLM has end_call, no knowledge base and no MCP server. It also
has the keypad when, and only when, the approved prompt opens with the
service-call rules (render.allows_keypad;
test_the_keypad_goes_only_to_a_prompt_with_the_menu_rule,
test_the_menu_rule_quoted_later_in_a_prompt_gives_no_keypad). The agent it
runs under is the operator's, so preflight reads it, and its stored LLM, and refuses to run if a tool, knowledge base,
MCP server, contact memory, handbook config or rewriting mode is attached, if
it is set to hang up at a phone menu, or if
its webhook is not exactly this server's callback. Retell's schema makes those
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

That setting covers the call, not the per-call LLM, which holds the script.
Its id travels as metadata llm_id, so the report of the call names it, and
release deletes it once a bound report or reconcile shows the call is
over. What can still leave one behind, and how an operator finds it, is in
the runbook.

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
import logging
import os
import re
import time

import requests
from datetime import datetime, timezone
from urllib.parse import quote

from r6.actions.playbooks.render import allows_keypad
from r6.actions.rails import _ProviderTransportError, _safe_json, _safe_request
from r6.actions.voice import CallEvent, PlacedCall, verdict
from r6.actions.voice.menu_notice import OTHER
from r6.constant_time import equal

logger = logging.getLogger(__name__)

API = 'https://api.retellai.com'
SIGNATURE_HEADER = 'x-retell-signature'
# A body can be replayed inside this window. The webhook route then stores no
# second record and moves no state; it does write one audit row per replay
# (test_terminal_event_for_a_settled_action_is_not_advanced).
TOLERANCE_MS = 5 * 60 * 1000
# The timestamp's length is bounded here, before int() or any arithmetic
# sees it: int() raises past 4300 digits.
_SIGNATURE = re.compile(r'v=([0-9]{1,16}),d=([0-9a-f]{64})')

#: The one tool every call has.
CALL_TOOLS = ({'type': 'end_call', 'name': 'end_call',
               'description': 'End the call when the call rules say to.'},)
#: Added only when the sealed prompt allows it (render.allows_keypad). The
#: tool has no list of allowed keys: which key is pressed is the model's
#: choice, held by the prompt alone and counted afterwards (_key_runs).
#: delay_ms lets a menu finish; Retell allows 0 to 5000.
KEYPAD_TOOL = {'type': 'press_digit', 'name': 'press_digit',
               'description': 'Press one key to choose from a phone menu, '
                              'as the call rules say.',
               'delay_ms': 1500}
WEBHOOK_PATH = '/r6/actions/voice-callback/retell'
#: The call is recorded while it runs, so the first message must say so.
RECORDING_NOTICE = 'this call is being recorded'
#: What create-phone-call answers when it refuses, per its schema. Any other
#: answer may have dialled.
_REFUSALS = (400, 401, 402, 422, 429)
#: An LLM id, checked before it is put in a URL or a call's metadata;
#: also the shape a call id must have to be logged. Retell documents no
#: length for either id (its examples are 32 characters), so 128 is our own
#: cap: the width of ProposedAction.external_ref (String(128)), where a call
#: id is stored. A longer value is refused, never cut, and nothing is sent
#: for it ('a' * 129 rows in tests/actions/test_retell_adapter.py).
_LLM_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_KEYS = re.compile(r'[0-9*#]{1,64}')
#: Milliseconds up to the year 9999, the last a datetime holds.
_MAX_MS = 253_402_300_799_999
#: The timeout for each of release's two requests. requests applies it to
#: each phase on its own, connecting and each read, not to the request as
#: a whole, and a DNS lookup is outside it (see release).
RELEASE_TIMEOUT_S = 2
#: What a delete answers when it deleted: the docs give 204; 200 is taken
#: too. scripts/retell_preflight_check.py reads it from here.
DELETED = (200, 204)
#: The stored LLM's text, exactly as the runbook creates it. A call that ever
#: ran on it must only hang up.
PLACEHOLDER_TEXT = {'general_prompt': 'End the call.', 'begin_message': ''}
#: What the schema says every agent and LLM response carries (see preflight).
_AGENT_ALWAYS = {'agent_id', 'version', 'last_modification_timestamp'}
_LLM_ALWAYS = {'llm_id', 'last_modification_timestamp'}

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


def _loggable(ref):
    """An id from outside, as it may be logged: only with an id's shape and
    at least one ASCII letter, so digits and dashes such as 412-555-0177
    never reach the log (test_a_call_id_that_is_not_an_id_is_not_logged)."""
    if (isinstance(ref, str) and _LLM_ID.fullmatch(ref)
            and re.search('[A-Za-z]', ref)):
        return ref
    return '(not an id)'


def _now_ms():
    return int(time.time() * 1000)


def _refuse():
    """Nothing was dialled: raised before any request, after only the LLM
    create, or after Retell refused the call itself. Pinned by
    test_a_variable_in_sealed_text_is_refused_before_any_request,
    test_a_failed_llm_create_dials_nothing and
    test_a_refused_call_is_classified."""
    return _ProviderTransportError(outcome_unknown=False)


def _tools(agent_prompt):
    """The call's tools. A plan whose approved words do not allow the keypad
    never has one, whenever it was approved."""
    tools = list(CALL_TOOLS)
    if allows_keypad(agent_prompt):
        tools.append(dict(KEYPAD_TOOL))
    return tools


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
    what it says. VoiceHandbookConfig (OpenAPI revision 2026-12-17-a20b09a)
    says "An empty object enables the Retell-provided prompt" and "omit a
    handbook to disable it", which leaves open what a present config with
    every entry null or false does. So any handbook_config at all counts
    as on; only an absent (or null) one is off."""
    return (agent.get('enable_expressive_mode')
            or agent.get('enable_colloquial_model')
            or agent.get('handbook_config') is not None)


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

    # The names read below are AgentResponse's and RetellLLMResponse's in
    # https://docs.retellai.com/openapi-final.yaml (revision
    # 2026-12-15-fc94074; the handbook wording in _rewrites is quoted from
    # 2026-12-17-a20b09a),
    # and the same in the Python SDK's types/agent_response.py and
    # types/llm_response.py. The schema says only agent_id, version and
    # last_modification_timestamp are always returned, and for an LLM its
    # llm_id and last_modification_timestamp: a response without them is
    # refused as unread. Without a Retell LLM as response_engine (required
    # in the SDK's type) nothing runs either.
    # test_preflight_reads_only_documented_fields pins the names, and
    # scripts/retell_preflight_check.py checks them against a real account.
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
            # The version the agent runs: get-retell-llm defaults to the
            # latest, which a pinned agent may not run.
            # Missing, it reads the latest, as get-retell-llm does; present
            # but not an integer, the LLM counts as unreadable.
            version = engine.get('version')
            llm = (self._get('/get-retell-llm/%s' % _part(engine['llm_id']),
                             **({'version': version}
                                if type(version) is int else {}))
                   if engine.get('type') == 'retell-llm'
                   and engine.get('llm_id')
                   and (version is None or type(version) is int) else None)
        except _ProviderTransportError:
            return ['the agent could not be read']
        if agent is None or not _AGENT_ALWAYS <= set(agent):
            return ['the agent could not be read']
        if llm is not None and not _LLM_ALWAYS <= set(llm):
            llm = None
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
        # Its one action is to hang up when it hears a menu.
        if agent.get('ivr_option') is not None:
            reasons.append('the agent hangs up at a phone menu')
        webhook = agent.get('webhook_url')
        if webhook != base + WEBHOOK_PATH:
            reasons.append('the agent webhook is not this server\'s '
                           'voice callback')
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
                    or t.get('type') != 'end_call' for t in tools):
                reasons.append('the agent LLM has a tool beyond end_call')
            if (any(llm.get(k) != v for k, v in PLACEHOLDER_TEXT.items())
                    or llm.get('voice_prompt')):
                reasons.append('the agent LLM says more than the '
                               'placeholder')
        return reasons

    # --- placing a call -------------------------------------------------

    def place_call(self, *, to_e164, first_message, agent_prompt,
                   voicemail_message, outcome_schema, max_duration_s,
                   metadata, idempotency_key):
        # Retell fills {{name}} in prompts and messages from variables it
        # holds itself (contact memory among them). Sealed text never
        # carries one.
        # Each refusal is logged with the attempt id only, so a refused
        # call says why (test_each_refusal_logs_why).
        if any('{{' in text for text in
               (first_message, agent_prompt, voicemail_message)):
            logger.warning('retell call not sent: sealed text has a '
                           'variable: attempt=%s', idempotency_key)
            raise _refuse()
        if RECORDING_NOTICE not in first_message:
            logger.warning('retell call not sent: no recording notice: '
                           'attempt=%s', idempotency_key)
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
                                     'general_tools': _tools(agent_prompt),
                                     'knowledge_base_ids': [],
                                 })
        except _ProviderTransportError:
            # It may exist all the same, with no id to delete it by.
            logger.error('retell LLM create unanswered: attempt=%s',
                         idempotency_key)
            raise _refuse() from None
        try:
            llm = _safe_json(resp) if resp.status_code in (200, 201) else {}
        except _ProviderTransportError:
            # Answered, so it very likely exists, but nothing has dialled
            # (test_an_unreadable_llm_create_dials_nothing).
            logger.error('retell LLM create answered unreadably: attempt=%s '
                         'HTTP %s', idempotency_key, resp.status_code)
            raise _refuse() from None
        llm_id = llm.get('llm_id') if isinstance(llm, dict) else None
        if not isinstance(llm_id, str) or not _LLM_ID.fullmatch(llm_id):
            logger.error('retell LLM create gave no usable id: attempt=%s '
                         'HTTP %s', idempotency_key, resp.status_code)
            raise _refuse()
        # Logged before the call goes out: if nothing about the call ever
        # comes back, this line is how the script at Retell is found. Not
        # behind _loggable: the id is Retell's own answer, already checked
        # against _LLM_ID, not a value from a body anyone else can send,
        # and hiding it would lose the one way to find the script.
        logger.info('retell LLM created: llm_id=%s attempt=%s', llm_id,
                    idempotency_key)

        # From here the call may have gone out, so every failure is unknown
        # except an answer that refuses it (test_a_call_step_failure_is_unknown).
        try:
            resp = _safe_request('POST', API + '/v2/create-phone-call',
                                 headers=self._headers(), json={
                'from_number': os.environ.get('RETELL_FROM_NUMBER', ''),
                'to_number': to_e164,
                'override_agent_id': os.environ.get('RETELL_AGENT_ID', ''),
                'override_agent_version': 'latest',
                'agent_override': {'agent': {
                    'response_engine': {'type': 'retell-llm',
                                        'llm_id': llm_id},
                    'max_call_duration_ms': max_duration_s * 1000,
                    'voicemail_option': {'action': {
                        'type': 'static_text', 'text': voicemail_message}},
                    'post_call_analysis_data': analysis,
                }},
                'metadata': dict(metadata, llm_id=llm_id),
                'idempotency_key': idempotency_key,
            })
        except _ProviderTransportError:
            raise _ProviderTransportError(outcome_unknown=True) from None
        if resp.status_code in _REFUSALS:
            logger.error('retell call refused: attempt=%s HTTP %s',
                         idempotency_key, resp.status_code)
            self._delete(llm_id)   # just made: not the agent's own
            raise _refuse()
        # Anything else may have dialled: one line names the attempt and
        # the status, so a 409 and a 503 can be told apart afterwards
        # (test_a_refused_call_is_classified,
        # test_an_answer_with_no_call_id_is_logged_as_unknown).
        unknown = ('retell call outcome unknown: attempt=%s HTTP %s',
                   idempotency_key, resp.status_code)
        if resp.status_code not in (200, 201):
            logger.error(*unknown)
            raise _ProviderTransportError(outcome_unknown=True)
        try:
            call = _safe_json(resp)
        except _ProviderTransportError:
            logger.error(*unknown)
            raise
        ref = call.get('call_id') if isinstance(call, dict) else None
        ref = ref if isinstance(ref, str) else ''
        if not ref:
            logger.error(*unknown)
        # An empty ref is the rail's to judge: it may have dialled
        # (test_empty_provider_ref_is_failed_and_outcome_unknown).
        return PlacedCall(provider_ref=ref)

    def release(self, release_ref):
        """Delete a per-call LLM: it holds the script. On a
        person-identified call that includes the person's name and callback
        number; on a service-identified call, the service's name and calling
        line. Called only when no call is using it, because Retell's docs
        do not say whether a live call needs it. Safe to repeat.

        The id comes from the call's metadata, which nothing stored here
        binds. So it first reads the agent, and never deletes the LLM the
        agent runs (the runbook's placeholder;
        test_release_never_deletes_the_llm_the_agent_runs), nor anything
        when the agent cannot be read
        (test_release_deletes_nothing_when_the_agent_cannot_be_read). Retell also refuses to delete an LLM an agent uses,
        but no run has seen that refusal."""
        if not _LLM_ID.fullmatch(release_ref):
            logger.error('retell LLM not deleted: the id is not an id')
            return
        # Short, both this read and the delete: the webhook route waits on
        # them before it answers, and Retell retries a report that gets no
        # 2xx within 10 seconds.
        try:
            resp = requests.request(
                'GET', API + '/get-agent/%s' % _part(
                    os.environ.get('RETELL_AGENT_ID', '')),
                headers=self._headers(), params={'version': 'latest'},
                timeout=RELEASE_TIMEOUT_S)
            agent = resp.json() if resp.status_code == 200 else None
        except requests.RequestException:   # an unreadable body included
            agent = None
        engine = agent.get('response_engine') if isinstance(
            agent, dict) else None
        if not isinstance(engine, dict) or not engine.get('llm_id'):
            logger.error('retell LLM not deleted: llm_id=%s, the agent '
                         'could not be read', _loggable(release_ref))
            return
        if engine['llm_id'] == release_ref:
            logger.error('retell LLM not deleted: llm_id=%s is the one the '
                         'agent runs', _loggable(release_ref))
            return
        self._delete(release_ref)

    def _delete(self, release_ref):
        try:
            status = requests.request(
                'DELETE', API + '/delete-retell-llm/%s' % release_ref,
                headers=self._headers(), timeout=RELEASE_TIMEOUT_S
            ).status_code
        except requests.RequestException as exc:
            status = type(exc).__name__
        if status not in DELETED:
            # Gone already, on a repeat, or still there: look it up.
            logger.error('retell LLM not deleted: llm_id=%s HTTP %s',
                         _loggable(release_ref), status)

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
        """The event in a verified body. ValueError for a body that is not
        the documented shape, and for nothing else: an error in this code
        raises as itself (test_an_adapter_bug_is_not_a_malformed_body). A
        missing tenant is '' and the route's to refuse."""
        try:
            data = json.loads(raw_body)
        except RecursionError:
            raise ValueError('nested too deeply') from None
        if not isinstance(data, dict):
            raise ValueError('not a Retell event')
        call = _checked(data.get('call'))
        # The analysis, and with it the extraction, comes last. The call is
        # over by then, so nothing needs its LLM.
        done = data.get('event') == 'call_analyzed'
        return _event(call, terminal=done, over=done)

    def fetch_call(self, provider_ref):
        call = self._get('/v2/get-call/%s' % _part(provider_ref))
        if call is None:
            return None
        try:
            _checked(call)
        except ValueError:
            return None   # reconcile sends it to a person
        over = call.get('call_status') in ('ended', 'error', 'not_connected')
        # Terminal only with something to record: words or answers, or a
        # reason that proves nothing was ever said. Without either, the
        # content is not there yet or is already deleted, and an empty
        # record would read as a silent call.
        # An empty string is what the analysis asks for when nothing was
        # said, so it is not content: the reconcile test's
        # empty_string_answers_no_words row stands for a free-text answer
        # left empty. A typed answer still counts, as false or 'none' do:
        # a call that answered "no one there" is recorded.
        said = bool(call.get('transcript_object')) or any(
            v is not None and v != '' for v in _answers(call).values())
        unconnected = verdict(_disposition(call))[0] == 'failed'
        return _event(call, terminal=over and (said or unconnected),
                      over=over)


def _is(value, kind):
    return value is None or (isinstance(value, kind)
                             and not isinstance(value, bool))


def _checked(call):
    """`call`, or ValueError if a field read below has the wrong type."""
    if not isinstance(call, dict):
        raise ValueError('not a Retell call')
    analysis, metadata = call.get('call_analysis'), call.get('metadata')
    turns = call.get('transcript_object')
    if not (_is(analysis, dict) and _is(metadata, dict) and _is(turns, list)
            and _is((analysis or {}).get('custom_analysis_data'), dict)
            and all(_is(call.get(k), str) for k in (
                'call_id', 'disconnection_reason', 'call_status'))
            and all(_is((metadata or {}).get(k), str) for k in (
                'action_id', 'tenant_id', 'llm_id'))
            and all(isinstance(t, dict) and _is(t.get('role'), str)
                    and _is(t.get('content'), str) for t in turns or ())
            and all(_is(call.get(k), int)
                    and 0 <= (call.get(k) or 0) <= _MAX_MS for k in (
                'start_timestamp', 'end_timestamp'))):
        raise ValueError('not the documented call shape')
    return call


def _when(ms):
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(
        tzinfo=None)


def _answers(call):
    return (call.get('call_analysis') or {}).get('custom_analysis_data') or {}


def _disposition(call):
    disposition = _DISPOSITIONS.get(call.get('disconnection_reason'),
                                    'unknown')
    if disposition == 'human':
        # Who hung up does not show who was there, so a person needs the
        # call's own answer to say so. Both end needs_review either way.
        if (call.get('call_analysis') or {}).get('in_voicemail'):
            return 'voicemail'
        reached = _answers(call).get('reached')
        if reached == 'ivr':
            return 'ivr_only'
        if reached != 'human':
            return 'unknown'
    return disposition


def _keys(turn):
    """The keys of one press_digit invocation, or None if they cannot be
    read. Retell documents `arguments` as a stringified JSON object and does
    not name the key that holds the digits, so exactly one value in it must
    read as keys."""
    try:
        args = json.loads(turn.get('arguments') or '')
    except (TypeError, ValueError, RecursionError):
        return None
    found = [str(v) for v in (args.values() if isinstance(args, dict) else ())
             if type(v) in (str, int) and _KEYS.fullmatch(str(v))]
    return found[0] if len(found) == 1 else None


def _key_runs(call):
    """CallEvent.key_runs, from transcript_with_tool_calls. A shape it cannot
    read is None, never an error: a report refused over its keys would lose
    the call's only transcript. A press is known by its documented role and
    its type or name; one Retell logged some other way is not seen here. No
    real report of a press has been read yet (#1282)."""
    turns = call.get('transcript_with_tool_calls')
    if not isinstance(turns, list) or not all(
            isinstance(t, dict) for t in turns):
        return None
    runs, current = [], []
    for turn in turns + [{'role': 'user'}]:
        if turn.get('role') == 'user':
            if current:
                runs.append(tuple(current))
            current = []
        elif (turn.get('role') == 'tool_call_invocation' and KEYPAD_TOOL[
                'type'] in (turn.get('type'), turn.get('name'))):
            current.append(_keys(turn))
    return tuple(runs)


def _steps(call):
    """CallEvent.steps, from transcript_with_tool_calls, or None when it is
    not a list this can read, or lists no tool call at all: then it does not
    show whether keys were pressed. Ending the call, and a tool's own answer, are
    left out: neither is a sign of a menu. A role not known here is kept as
    'other', since it may be one."""
    turns = call.get('transcript_with_tool_calls')
    if not isinstance(turns, list) or not all(
            isinstance(t, dict) for t in turns) or not _tool_calls(call)[0]:
        return None
    steps, end = [], CALL_TOOLS[0]['type']
    for turn in turns:
        role, words = turn.get('role'), turn.get('content')
        # Called "end_call" by whichever of its two names it has, not one.
        named = [n for n in (turn.get('type'), turn.get('name'))
                 if n is not None]
        ending = (role == 'tool_call_invocation' and bool(named)
                  and all(n == end for n in named))
        if role in ('agent', 'user') and isinstance(words, str):
            steps.append((_ROLES[role], words))
        elif not (role == 'tool_call_result' or ending):
            steps.append((OTHER, ''))
    return tuple(steps)


def _tool_calls(call):
    """(seen, unrecognised): how many tool calls the report lists, and how
    many of those are neither a press nor ending the call, the only two the
    call's LLM is given. (0, 0) if unreadable."""
    turns = call.get('transcript_with_tool_calls')
    calls = [t for t in (turns if isinstance(turns, list) else ())
             if isinstance(t, dict)
             and t.get('role') == 'tool_call_invocation']
    known = {KEYPAD_TOOL['type'], CALL_TOOLS[0]['type']}
    return len(calls), sum(
        1 for t in calls
        if not any(t.get(k) == name for k in ('type', 'name')
                   for name in known))


def _event(call, *, terminal, over):
    # As place_call sent it and the signed body returns it.
    metadata = call.get('metadata') or {}
    if over and not metadata.get('llm_id'):
        # place_call always sends one, so Retell has changed what it
        # returns, and each call's script will stay there until the sweep.
        # Not yet bound to any action: this says nothing of whose call it
        # is. The call id only, and only if it has an id's shape and a
        # letter (_loggable), so a phone number never passes. Retell
        # documents no prefix to match: OpenAPI revision 2026-12-17-a20b09a
        # gives call ids both with and without 'call_' as examples.
        logger.warning('retell call over with no llm_id in its metadata: '
                       'call_id=%s', _loggable(call.get('call_id')))
    seen, unrecognised = _tool_calls(call)
    return CallEvent(
        provider_ref=call.get('call_id') or '',
        metadata_action_id=metadata.get('action_id') or '',
        metadata_tenant_id=metadata.get('tenant_id') or '',
        release_ref=(metadata.get('llm_id') or '') if over else '',
        terminal=terminal,
        disposition=_disposition(call) if terminal else 'unknown',
        turns=tuple((_ROLES[t['role']], t.get('content') or '')
                    for t in call.get('transcript_object') or ()
                    if t.get('role') in _ROLES),
        extracted=dict(_answers(call)),
        key_runs=_key_runs(call),
        steps=_steps(call),
        tool_calls_seen=seen,
        tool_calls_unrecognised=unrecognised,
        started_at=_when(call.get('start_timestamp')),
        ended_at=_when(call.get('end_timestamp')))
