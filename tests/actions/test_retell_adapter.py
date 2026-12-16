"""The Retell voice adapter, against HTTP fixtures. No test reaches the
network: every request goes to a router that answers from
tests/fixtures/retell/ and fails on anything it does not know.

The fixtures are written from Retell's published API schema, not recorded.

The mutations each test catches are the table in the description of #1252,
which added this file. They are not listed again here, so there is one list.
"""
import copy
import hashlib
import hmac
import json
import time
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from models import db
from r6.actions import voice
from r6.actions.call_records import CallRecord
from r6.actions.models import ProposedAction
from r6.actions.playbooks import OUTCOME_TYPES, load_all, outcome_schema
from r6.actions.rails import _ProviderTransportError, delegated_call
from r6.actions.registry import _REGISTRY
from r6.actions.voice import retell
from tests.actions.test_delegated_call_rail import _reap, _row

FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures' / 'retell'
BASE = 'https://staging.example.test'
TO = '+14125550177'
TENANT = 'tenant-sample-1'

# Retell's own SDK test vector (retell-python-sdk, tests/test_webhook_auth.py
# at bfc5712): the docs page describes the scheme but prints no vector.
SDK_BODY = b'{"event":"call_ended"}'
SDK_KEY = 'test-api-key'
SDK_TIMESTAMP = 1_700_000_000_000
SDK_DIGEST = '07024cabe7dd8f6d1c6e4a8324ca92c812e6ad4a7ee506c04f7e462e3321823e'

#: What the builder seals for office-info.
OUTCOME_SCHEMA = outcome_schema(load_all()['office-info'])


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


def _sealed():
    """The fields of a sealed office-info plan the adapter is handed."""
    return dict(
        to_e164=TO,
        first_message='Hi, this is an AI assistant calling on behalf of '
                      'Sunny. This call is transcribed. Am I speaking with '
                      'Northside Family Practice?',
        agent_prompt='CALL RULES ... Step 2, only after step 1. Ask: Could '
                     'you tell me your opening hours?',
        voicemail_message='Sorry, wrong number. Goodbye.',
        outcome_schema=copy.deepcopy(OUTCOME_SCHEMA),
        max_duration_s=600,
        metadata={'action_id': 'act-1', 'attempt_id': 'attempt-1',
                  'tenant_id': TENANT},
        idempotency_key='attempt-1')


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return copy.deepcopy(self._body)


@pytest.fixture
def http(monkeypatch):
    """Route provider HTTP to fixtures. `http.routes` maps (method, path)
    to (status, body); `http.sent` records every request."""
    class Router:
        sent = []
        routes = {
            ('DELETE', '/delete-retell-llm/llm_percall'): (204, None),
            ('GET', '/get-agent/agent_fixture'):
                (200, _fixture('get_agent.json')),
            ('GET', '/get-retell-llm/llm_stored'):
                (200, _fixture('get_retell_llm.json')),
            ('POST', '/create-retell-llm'):
                (201, _fixture('create_retell_llm.json')),
            ('POST', '/v2/create-phone-call'):
                (201, _fixture('create_phone_call.json')),
            ('GET', '/v2/get-call/call_fixture'):
                (200, _fixture('call_analyzed.json')['call']),
        }

    def request(method, url, **kw):
        assert url.startswith(retell.API), url
        Router.sent.append(dict(kw, method=method,
                                path=url[len(retell.API):]))
        status, body = Router.routes[(method, url[len(retell.API):])]
        return _Resp(status, body)

    monkeypatch.setattr('requests.request', request)
    monkeypatch.setenv('RETELL_API_KEY', SDK_KEY)
    monkeypatch.setenv('RETELL_AGENT_ID', 'agent_fixture')
    monkeypatch.setenv('RETELL_FROM_NUMBER', '+14125550100')
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE)
    return Router


def test_retell_is_in_the_closed_adapter_map():
    assert isinstance(voice.get_adapter('retell'), retell.RetellVoiceProvider)
    assert isinstance(voice.get_adapter('retell'), voice.VoiceProvider)


# --- preflight -----------------------------------------------------------

def test_preflight_passes_a_clean_agent(http):
    assert retell.RetellVoiceProvider().preflight() == []
    assert [s['path'] for s in http.sent] == [
        '/get-agent/agent_fixture', '/get-retell-llm/llm_stored']
    assert http.sent[0]['params'] == {'version': 'latest'}


AGENT, LLM = '/get-agent/agent_fixture', '/get-retell-llm/llm_stored'
TOOLS = 'the agent has session tools attached'
MEMORY = 'the agent does not have contact memory explicitly off'
REWRITES = ('the agent adds provider prompt text or rewrites what it says '
            '(handbook, expressive or colloquial mode)')
STORAGE = 'the agent may keep transcripts and recordings'
OPEN_LINKS = 'the agent does not sign its recording links'
LLM_EXTRA = 'the agent LLM has MCP servers or states'
LLM_TOOL = 'the agent LLM has a tool beyond end_call and press_digit'
NO_LLM = 'the agent does not run a readable Retell LLM'


def _set(http, path, **changes):
    status, body = http.routes[('GET', path)]
    body = dict(body, **changes)
    http.routes[('GET', path)] = (
        status, {k: v for k, v in body.items() if v != 'absent'})


@pytest.mark.parametrize('path,key,value,reason', [
    (AGENT, 'pre_session_tools', [{'type': 'app'}], TOOLS),
    (AGENT, 'post_session_tools', [{'type': 'app'}], TOOLS),
    (AGENT, 'contact_memory_config',
     {'enable_read': True, 'enable_update': False}, MEMORY),
    (AGENT, 'contact_memory_config',
     {'enable_read': False, 'enable_update': True}, MEMORY),
    (AGENT, 'contact_memory_config', {'enable_read': False}, MEMORY),
    (AGENT, 'contact_memory_config', 'absent', MEMORY),
    (AGENT, 'contact_memory_config', [], MEMORY),
    # Retell stores everything unless told otherwise.
    (AGENT, 'data_storage_setting', 'absent', STORAGE),
    (AGENT, 'data_storage_setting', None, STORAGE),
    (AGENT, 'data_storage_setting', 'everything', STORAGE),
    (AGENT, 'data_storage_setting', 'everything_except_pii', STORAGE),
    (AGENT, 'data_storage_setting', ['basic_attributes_only'], STORAGE),
    (AGENT, 'opt_in_signed_url', 'absent', OPEN_LINKS),
    (AGENT, 'opt_in_signed_url', None, OPEN_LINKS),
    (AGENT, 'opt_in_signed_url', False, OPEN_LINKS),
    (AGENT, 'opt_in_signed_url', 'true', OPEN_LINKS),
    # An empty entry turns a handbook on, with Retell's own prompt.
    (AGENT, 'handbook_config', {'conversational': {}}, REWRITES),
    (AGENT, 'handbook_config', 'on', REWRITES),
    (AGENT, 'enable_expressive_mode', True, REWRITES),
    (AGENT, 'enable_colloquial_model', True, REWRITES),
    (AGENT, 'response_engine',
     {'type': 'conversation-flow', 'conversation_flow_id': 'x'}, NO_LLM),
    (AGENT, 'response_engine',
     {'type': 'conversation-flow', 'llm_id': 'llm_stored'}, NO_LLM),
    (AGENT, 'response_engine', 'absent', NO_LLM),
    (AGENT, 'response_engine', 'retell-llm', NO_LLM),
    (LLM, 'knowledge_base_ids', ['knowledge_base_1'],
     'the agent LLM has a knowledge base attached'),
    (LLM, 'mcps', [{'name': 'mcp', 'url': BASE}], LLM_EXTRA),
    (LLM, 'states', [{'name': 'one'}], LLM_EXTRA),
    (LLM, 'general_tools', [{'type': 'transfer_call', 'name': 'to_desk'}],
     LLM_TOOL),
    (LLM, 'general_tools', ['end_call'], LLM_TOOL),
    (LLM, 'general_tools', {'type': 'end_call'}, LLM_TOOL),
    (LLM, 'general_tools', 5, LLM_TOOL),
])
def test_preflight_refuses_with_one_reason_per_branch(
        http, path, key, value, reason):
    _set(http, path, **{key: value})
    assert retell.RetellVoiceProvider().preflight() == [reason]


def test_preflight_allows_handbooks_that_are_all_off(http):
    _set(http, AGENT, handbook_config={'conversational': None,
                                       'high_empathy': False})
    assert retell.RetellVoiceProvider().preflight() == []


@pytest.mark.parametrize('path,reason', [
    (AGENT, 'the agent could not be read'), (LLM, NO_LLM)])
def test_preflight_refuses_what_it_cannot_read(http, path, reason):
    http.routes[('GET', path)] = (404, {})
    assert retell.RetellVoiceProvider().preflight() == [reason]


@pytest.mark.parametrize('webhook', [
    None, 5, 'https://app.example.test/r6/actions/voice-callback/retell',
    BASE + '.evil.test/r6/actions/voice-callback/retell'])
def test_preflight_refuses_a_webhook_off_public_base_url(http, webhook):
    _set(http, AGENT, webhook_url=webhook)
    assert retell.RetellVoiceProvider().preflight() == [
        'the agent webhook is not under PUBLIC_BASE_URL']


@pytest.mark.parametrize('events,refused', [
    ('absent', False), (None, False), ([], True), (5, True),
    (['call_started', 'call_ended'], True),
    (['call_ended', 'call_analyzed'], False)])
def test_preflight_webhook_events(http, events, refused):
    """Unset (absent or null) is Retell's default, which includes
    call_analyzed. A list set without it is refused."""
    _set(http, AGENT, webhook_events=events)
    reasons = retell.RetellVoiceProvider().preflight()
    assert reasons == (['the agent webhook does not receive call_analyzed']
                       if refused else [])


@pytest.mark.parametrize('name', [
    'RETELL_API_KEY', 'RETELL_AGENT_ID', 'RETELL_FROM_NUMBER',
    'PUBLIC_BASE_URL'])
def test_preflight_fails_closed_without_a_setting(http, monkeypatch, name):
    monkeypatch.delenv(name)
    assert retell.RetellVoiceProvider().preflight() == [
        '%s is not set' % name]
    assert http.sent == []


# --- placing a call ------------------------------------------------------

def test_place_call_uses_a_per_call_llm_not_a_template(http):
    sealed = _sealed()
    placed = retell.RetellVoiceProvider().place_call(**sealed)
    assert placed.provider_ref == 'call_fixture'
    llm, call = http.sent
    assert llm['path'] == '/create-retell-llm'
    assert llm['json']['general_prompt'] == sealed['agent_prompt']
    assert llm['json']['begin_message'] == sealed['first_message']
    assert llm['json']['start_speaker'] == 'user'
    assert call['json']['agent_override']['agent']['response_engine'] == {
        'type': 'retell-llm', 'llm_id': 'llm_percall'}
    # No variable reaches a prompt: the ids ride as metadata only.
    assert 'retell_llm_dynamic_variables' not in call['json']
    assert 'retell_llm' not in call['json']['agent_override']


def test_place_call_sends_the_tenant_as_call_metadata(http):
    """The tenant goes to Retell as call metadata, which comes back in the
    signed webhook body. Never as a dynamic variable."""
    retell.RetellVoiceProvider().place_call(**_sealed())
    call = http.sent[1]['json']
    assert call['metadata']['tenant_id'] == TENANT
    assert 'retell_llm_dynamic_variables' not in call


def test_place_call_sends_only_the_sealed_fields(http):
    sealed = _sealed()
    retell.RetellVoiceProvider().place_call(**sealed)
    llm, call = http.sent
    assert llm['json'] == {
        'general_prompt': sealed['agent_prompt'],
        'begin_message': sealed['first_message'],
        'start_speaker': 'user',
        'general_tools': list(retell.CALL_TOOLS),
        'knowledge_base_ids': [],
    }
    assert call['json'] == {
        'from_number': '+14125550100',
        'to_number': TO,
        'override_agent_id': 'agent_fixture',
        'override_agent_version': 'latest',
        'agent_override': {'agent': {
            'response_engine': {'type': 'retell-llm',
                                'llm_id': 'llm_percall'},
            'max_call_duration_ms': 600_000,
            'voicemail_option': {'action': {
                'type': 'static_text', 'text': sealed['voicemail_message']}},
            'post_call_analysis_data': retell.analysis_fields(
                OUTCOME_SCHEMA),
        }},
        'metadata': {'action_id': 'act-1', 'attempt_id': 'attempt-1',
                     'tenant_id': TENANT},
        'idempotency_key': 'attempt-1',
    }


def test_the_analysis_schema_carries_a_quote_for_every_field(http):
    retell.RetellVoiceProvider().place_call(**_sealed())
    sent = http.sent[1]['json']['agent_override']['agent'][
        'post_call_analysis_data']
    by_name = {f['name']: f for f in sent}
    assert [f['name'] for f in sent] == [
        f['name'] for f in OUTCOME_SCHEMA['fields']]
    for field in OUTCOME_SCHEMA['fields']:
        if not field['name'].endswith('_quote'):
            assert by_name[field['name'] + '_quote']['type'] == 'string'
    assert by_name['reached']['choices'] == [
        'human', 'voicemail', 'ivr', 'none']
    assert by_name['answer_given']['type'] == 'boolean'
    assert by_name['answer_time']['type'] == 'string'


def test_every_type_the_rail_accepts_has_an_analysis_type():
    assert set(retell._ANALYSIS_TYPES) == set(OUTCOME_TYPES) | {'string'}


def test_a_variable_in_sealed_text_is_refused_before_any_request(http):
    sealed = _sealed()
    sealed['first_message'] += ' {{contact_memory}}'
    with pytest.raises(_ProviderTransportError):
        retell.RetellVoiceProvider().place_call(**sealed)
    assert http.sent == []


def test_a_failed_llm_create_dials_nothing(http):
    http.routes[('POST', '/create-retell-llm')] = (500, {})
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False
    assert [s['path'] for s in http.sent] == ['/create-retell-llm']


def test_a_timed_out_llm_create_is_never_sent(http, monkeypatch):
    """A timeout usually means 'may have acted'. Creating the LLM dials
    nothing, so here it means 'not sent'."""
    def timeout(method, url, **kw):
        http.sent.append(url)
        raise requests.Timeout()

    monkeypatch.setattr('requests.request', timeout)
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False
    assert http.sent == [retell.API + '/create-retell-llm']


@pytest.mark.parametrize('status,unknown', [(400, False), (502, True)])
def test_a_refused_call_is_classified(http, status, unknown):
    http.routes[('POST', '/v2/create-phone-call')] = (status, {})
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is unknown
    # The per-call LLM holds the person's details. It goes when no call
    # can be using it, and stays while one might be.
    assert [s['path'] for s in http.sent[2:]] == (
        [] if unknown else ['/delete-retell-llm/llm_percall'])


def test_a_failed_llm_delete_does_not_change_the_verdict(http, monkeypatch):
    http.routes[('POST', '/v2/create-phone-call')] = (400, {})
    route = retell._safe_request

    def request(method, url, **kw):
        if method == 'DELETE':
            raise _ProviderTransportError(outcome_unknown=True)
        return route(method, url, **kw)

    monkeypatch.setattr(retell, '_safe_request', request)
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False


# --- webhook signature ---------------------------------------------------

def test_verify_webhook_accepts_the_sdk_test_vector(monkeypatch):
    monkeypatch.setenv('RETELL_API_KEY', SDK_KEY)
    monkeypatch.setattr(retell, '_now_ms', lambda: SDK_TIMESTAMP + 1000)
    header = 'v=%d,d=%s' % (SDK_TIMESTAMP, SDK_DIGEST)
    provider = retell.RetellVoiceProvider()
    assert provider.verify_webhook({'X-Retell-Signature': header}, SDK_BODY)
    assert not provider.verify_webhook({'X-Retell-Signature': header},
                                       SDK_BODY + b' ')
    assert not provider.verify_webhook({'X-Signature': header}, SDK_BODY)


def test_verify_webhook_compares_in_constant_time(monkeypatch):
    seen = []
    monkeypatch.setenv('RETELL_API_KEY', SDK_KEY)
    monkeypatch.setattr(retell, '_now_ms', lambda: SDK_TIMESTAMP)
    monkeypatch.setattr(retell, 'equal',
                        lambda a, b: seen.append((a, b)) or a == b)
    assert retell.RetellVoiceProvider().verify_webhook(
        {'X-Retell-Signature': 'v=%d,d=%s' % (SDK_TIMESTAMP, SDK_DIGEST)},
        SDK_BODY)
    assert seen == [(SDK_DIGEST, SDK_DIGEST)]


@pytest.mark.parametrize('header', [
    '', 'v=%d' % SDK_TIMESTAMP, 'd=%s,v=%d' % (SDK_DIGEST, SDK_TIMESTAMP),
    'v=%d,d=%s,x=1' % (SDK_TIMESTAMP, SDK_DIGEST),
    'v=%d,d=%s' % (SDK_TIMESTAMP, SDK_DIGEST.upper()),
    'v=%s,d=%s' % ('1' * 5000, SDK_DIGEST)])
def test_verify_webhook_refuses_a_malformed_header(monkeypatch, header):
    monkeypatch.setenv('RETELL_API_KEY', SDK_KEY)
    monkeypatch.setattr(retell, '_now_ms', lambda: SDK_TIMESTAMP)
    assert not retell.RetellVoiceProvider().verify_webhook(
        {'X-Retell-Signature': header}, SDK_BODY)


def _signed(raw, stamp=None, key=SDK_KEY):
    stamp = str(int(time.time() * 1000)) if stamp is None else stamp
    return {'X-Retell-Signature': 'v=%s,d=%s' % (stamp, hmac.new(
        key.encode(), raw + stamp.encode(), hashlib.sha256).hexdigest())}


@pytest.mark.parametrize('digits', [17, 400, 5000])
def test_an_oversized_timestamp_is_a_bad_signature(http, digits):
    """Correctly signed, so only the length can refuse it; and refused
    before int() or any arithmetic, which is what the patched clock says."""
    def clock():
        raise AssertionError('the timestamp was used')

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(retell, '_now_ms', clock)
        assert not retell.RetellVoiceProvider().verify_webhook(
            _signed(SDK_BODY, '9' * digits), SDK_BODY)


def test_verify_webhook_refuses_a_time_outside_the_window(monkeypatch):
    monkeypatch.setenv('RETELL_API_KEY', SDK_KEY)
    header = {'X-Retell-Signature': 'v=%d,d=%s' % (SDK_TIMESTAMP,
                                                   SDK_DIGEST)}
    for off, accepted in ((0, True), (1, False)):
        for side in (1, -1):
            now = SDK_TIMESTAMP + side * (retell.TOLERANCE_MS + off)
            monkeypatch.setattr(retell, '_now_ms', lambda now=now: now)
            assert retell.RetellVoiceProvider().verify_webhook(
                header, SDK_BODY) is accepted


def test_verify_webhook_refuses_everything_without_a_key(monkeypatch):
    """Signed with the empty key, which anyone can do."""
    monkeypatch.setenv('RETELL_API_KEY', '')
    monkeypatch.setattr(retell, '_now_ms', lambda: SDK_TIMESTAMP)
    digest = hmac.new(b'', SDK_BODY + str(SDK_TIMESTAMP).encode(),
                      hashlib.sha256).hexdigest()
    assert not retell.RetellVoiceProvider().verify_webhook(
        {'X-Retell-Signature': 'v=%d,d=%s' % (SDK_TIMESTAMP, digest)},
        SDK_BODY)


# --- the whole path ------------------------------------------------------

def test_the_rails_call_resolves_by_its_own_signed_webhook(client, http,
                                                           monkeypatch):
    """Executor to adapter to the signed webhook. The metadata the rail
    sent is what the body returns, so a tenant dropped anywhere on the way
    is refused here."""
    monkeypatch.setenv('VOICE_PROVIDER', 'retell')
    action_id = _row(age=timedelta(minutes=1), ref='call_fixture')
    result = delegated_call.DelegatedCallExecutor().execute(
        db.session.get(ProposedAction, action_id))
    assert (result.status, result.provider_ref) == ('executing',
                                                    'call_fixture')
    body = _fixture('call_analyzed.json')
    sent = http.sent[-1]['json']['metadata']

    def post(metadata, digits=None):
        body['call']['metadata'] = metadata
        raw = json.dumps(body, indent=1).encode()
        return client.post('/r6/actions/voice-callback/retell', data=raw,
                           headers=_signed(raw, digits))

    assert post(dict(sent, tenant_id='')).status_code == 404
    assert post(sent, '9' * 400).status_code == 401
    assert CallRecord.query.count() == 0
    resp = post(sent)
    assert (resp.status_code, resp.get_json().get('advanced')) == (200, True)
    record = CallRecord.query.one()
    assert (record.action_id, record.provider, record.disposition) == (
        action_id, 'retell', 'human')


def test_a_signed_malformed_body_is_an_audited_400(client, http,
                                                   monkeypatch):
    monkeypatch.setenv('VOICE_PROVIDER', 'retell')
    raw = b'{"event": "call_analyzed", "call": []}'
    assert client.post('/r6/actions/voice-callback/retell', data=raw,
                       headers=_signed(raw)).status_code == 400


# --- events and reconcile ------------------------------------------------

def test_call_analyzed_is_the_terminal_event():
    raw = (FIXTURES / 'call_analyzed.json').read_bytes()
    event = retell.RetellVoiceProvider().parse_event(raw)
    assert event.terminal is True
    assert event.provider_ref == 'call_fixture'
    assert event.metadata_action_id == 'act-1'
    assert event.disposition == 'human'
    assert event.turns[0] == ('callee',
                              'Northside Family Practice, how can I help?')
    assert event.turns[1][0] == 'agent'
    assert event.extracted == json.loads(raw)['call']['call_analysis'][
        'custom_analysis_data']
    assert event.started_at.isoformat() == '2025-12-16T16:00:00'

    ended = json.loads(raw)
    ended['event'] = 'call_ended'
    event = retell.RetellVoiceProvider().parse_event(
        json.dumps(ended).encode())
    assert event.terminal is False and event.disposition == 'unknown'


def test_the_tenant_round_trips_through_the_signed_body():
    body = _fixture('call_analyzed.json')
    parse = retell.RetellVoiceProvider().parse_event
    event = parse(json.dumps(body).encode())
    assert (event.metadata_action_id, event.metadata_tenant_id) == (
        'act-1', TENANT)
    del body['call']['metadata']['tenant_id']
    event = parse(json.dumps(body).encode())
    assert (event.metadata_action_id, event.metadata_tenant_id) == (
        'act-1', '')


@pytest.mark.parametrize('raw', [
    b'not json', b'[]', b'{"event": "call_analyzed", "call": []}',
    b'{"event": "call_analyzed", "call": {"metadata": "x"}}',
    b'{"event": "call_analyzed", "call": {"transcript_object": [1]}}',
    b'{"event": "call_analyzed", "call": {"call_analysis": "x"}}',
    b'{"event": "call_analyzed", "call": {"disconnection_reason": []}}',
    b'{"event": "call_analyzed", "call": {"transcript_object":'
    b' [{"role": {}}]}}',
    b'{"event": "call_analyzed", "call": {"start_timestamp": 1%s}}'
    % (b'0' * 30),
    b'{"event": "call_analyzed", "call": {"start_timestamp": 1%s}}'
    % (b'0' * 400),
    b'\xff', b'[' * 200_000], ids=range(12))
def test_a_malformed_body_raises_value_error(raw):
    with pytest.raises(ValueError):
        retell.RetellVoiceProvider().parse_event(raw)


@pytest.mark.parametrize('reason,in_voicemail,disposition', [
    ('dial_no_answer', False, 'no_answer'),
    ('dial_busy', False, 'busy'),
    ('dial_failed', False, 'failed_to_connect'),
    ('voicemail_reached', True, 'voicemail'),
    ('user_hangup', True, 'voicemail'),
    ('user_hangup', False, 'human'),
    ('agent_hangup', False, 'human'),
    ('ivr_reached', False, 'ivr_only'),
    ('max_duration_reached', False, 'ended_by_limit'),
] + [(reason, False, 'unknown') for reason in (
    # The rest of Retell's DisconnectionReason enum, and one it lacks.
    'user_requested_dnc user_requested_callback call_transfer inactivity '
    'concurrency_limit_reached no_concurrency_fallback no_valid_payment '
    'credit_exhausted budget_reached scam_detected '
    'telephony_provider_permission_denied telephony_provider_unavailable '
    'sip_routing_error marked_as_spam network_blocked user_declined '
    'error_llm_websocket_open error_llm_websocket_lost_connection '
    'error_llm_websocket_runtime error_llm_websocket_corrupt_payload '
    'error_no_audio_received error_asr error_retell error_unknown '
    'error_user_not_joined registered_call_timeout transfer_bridged '
    'transfer_cancelled manual_stopped call_take_over something_new').split()
])
def test_disconnection_reasons_map_to_dispositions(reason, in_voicemail,
                                                   disposition):
    body = _fixture('call_analyzed.json')
    body['call']['disconnection_reason'] = reason
    body['call']['call_analysis']['in_voicemail'] = in_voicemail
    event = retell.RetellVoiceProvider().parse_event(
        json.dumps(body).encode())
    assert event.disposition == disposition


@pytest.mark.parametrize('reached', ['voicemail', 'ivr', 'none', None, []])
def test_a_hangup_is_human_only_if_the_call_says_a_person_answered(reached):
    """Who hung up does not show who was there: a phone menu hangs up too."""
    body = _fixture('call_analyzed.json')
    body['call']['call_analysis']['custom_analysis_data']['reached'] = reached
    event = retell.RetellVoiceProvider().parse_event(
        json.dumps(body).encode())
    assert event.disposition == 'unknown'


def test_fetch_call_reads_get_call_for_reconcile(http):
    event = retell.RetellVoiceProvider().fetch_call('call_fixture')
    assert event.terminal is True and event.provider_ref == 'call_fixture'
    assert http.sent[0]['path'] == '/v2/get-call/call_fixture'
    status, call = http.routes[('GET', '/v2/get-call/call_fixture')]
    http.routes[('GET', '/v2/get-call/call_fixture')] = (status, dict(
        {k: v for k, v in call.items() if k != 'call_analysis'},
        call_status='ended'))
    assert retell.RetellVoiceProvider().fetch_call(
        'call_fixture').terminal is False
    http.routes[('GET', '/v2/get-call/call_fixture')] = (404, {})
    assert retell.RetellVoiceProvider().fetch_call('call_fixture') is None
    http.routes[('GET', '/v2/get-call/call_fixture')] = (
        200, dict(call, metadata='x'))
    assert retell.RetellVoiceProvider().fetch_call('call_fixture') is None


def _without(*keys):
    return lambda call: {k: v for k, v in call.items() if k not in keys}


#: What get-call may return once Retell has deleted a call's content.
DELETED = {
    'analysis_gone': _without('call_analysis'),
    'analysis_null': lambda call: dict(call, call_analysis=None),
    'analysis_empty': lambda call: dict(call, call_analysis={}),
    'answers_gone': lambda call: dict(call, call_analysis={
        'in_voicemail': False}),
    'transcript_gone': _without('transcript', 'transcript_object'),
    'metadata_gone': _without('metadata'),
    'status_gone': _without('call_status'),
    'reason_gone': _without('disconnection_reason'),
    'basic_only': lambda call: {k: call[k] for k in (
        'call_id', 'call_status', 'start_timestamp', 'end_timestamp')},
    'id_only': lambda call: {'call_id': call['call_id']},
}
#: The rows where get-call still carries enough to be the call's record.
STORED = {'answers_gone', 'transcript_gone', 'reason_gone'}


@pytest.mark.parametrize('left', DELETED)
def test_reconcile_after_deletion_goes_to_a_person(client, http, monkeypatch,
                                                   left):
    """The webhook never came and Retell has deleted the call's content. A
    call that may have connected is never failed, and an empty record is
    never stored as if it were the call's."""
    monkeypatch.setenv('VOICE_PROVIDER', 'retell')
    monkeypatch.setitem(_REGISTRY, 'delegated-call',
                        delegated_call.DelegatedCallExecutor())
    action_id = _row(timedelta(hours=2), ref='call_fixture')
    call = http.routes[('GET', '/v2/get-call/call_fixture')][1]
    call['metadata'] = dict(call['metadata'], action_id=action_id)
    http.routes[('GET', '/v2/get-call/call_fixture')] = (
        200, DELETED[left](call))
    _reap(client, monkeypatch)
    assert http.sent[-1]['path'] == '/v2/get-call/call_fixture'
    action = ProposedAction.query.filter_by(id=action_id).one()
    assert action.status == 'needs_review'
    stored = CallRecord.query.filter_by(action_id=action_id).count()
    assert stored == (left in STORED)


def test_a_ref_cannot_change_the_path_it_is_read_from(http):
    http.routes[('GET', '/v2/get-call/..%2Fx%3Fy')] = (404, {})
    assert retell.RetellVoiceProvider().fetch_call('../x?y') is None
