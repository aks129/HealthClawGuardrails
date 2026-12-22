"""The Retell voice adapter, against HTTP fixtures. No test reaches the
network: every request goes to a router that answers from
tests/fixtures/retell/ and fails on anything it does not know.

Two fixtures are live: get_agent.json and get_retell_llm.json were saved,
scrubbed, by scripts/retell_preflight_check.py against the real account on
2026-12-16. The other three, call_analyzed.json, create_phone_call.json and
create_retell_llm.json, are written from Retell's published API schema; no
call has been placed to record them.

MUTATION, each run against the committed tree, then a test that fails
under it (one in another file is named with it):
  preflight: engine unreadable
      -> test_preflight_refuses_a_response_missing_what_is_always_sent
  preflight: another engine type with an llm_id
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: engine dict guard
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: pre_session_tools
      -> test_preflight_reads_only_documented_fields
  preflight: post_session_tools
      -> test_preflight_reads_only_documented_fields
  preflight: absent memory config is fine
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: memory read unchecked
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: memory update unchecked
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: absent memory key is fine
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: expressive mode
      -> test_preflight_reads_only_documented_fields
  preflight: colloquial mode
      -> test_preflight_reads_only_documented_fields
  preflight: handbook ignored
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: an all-off handbook passes
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: events unchecked
      -> test_preflight_webhook_events
  preflight: events wrong type
      -> test_preflight_webhook_events
  preflight: unset events refused
      -> test_preflight_webhook_events
  preflight: knowledge base
      -> test_preflight_reads_only_documented_fields
  preflight: MCP half
      -> test_preflight_reads_only_documented_fields
  preflight: states half
      -> test_preflight_reads_only_documented_fields
  preflight: tools wrong type
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: tool entry wrong type
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: missing setting not refused
      -> test_preflight_fails_closed_without_a_setting
  preflight: PUBLIC_BASE_URL not required
      -> test_preflight_fails_closed_without_a_setting
  outcome type with no analysis type
      -> test_a_call_step_failure_is_unknown
  storage: setting unchecked
      -> test_preflight_reads_only_documented_fields
  storage: unset setting allowed
      -> test_preflight_refuses_with_one_reason_per_branch
  storage: PII-scrubbed setting allowed
      -> test_preflight_refuses_with_one_reason_per_branch
  storage: signed links unchecked
      -> test_preflight_reads_only_documented_fields
  storage: unset signed links allowed
      -> test_preflight_refuses_with_one_reason_per_branch
  storage: any truthy value signs links
      -> test_preflight_refuses_with_one_reason_per_branch
  reconcile: missing reason reads as never connected
      -> test_disconnection_reasons_map_to_dispositions
  preflight: webhook only under PUBLIC_BASE_URL
      -> test_preflight_refuses_a_webhook_that_is_not_the_callback
  preflight: webhook unchecked
      -> test_preflight_refuses_a_webhook_that_is_not_the_callback
  preflight: keypad tool allowed
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: agent's always-returned fields unchecked
      -> test_preflight_refuses_a_response_missing_what_is_always_sent
  preflight: LLM's always-returned fields unchecked
      -> test_preflight_refuses_a_response_missing_what_is_always_sent
  recording notice unchecked
      -> test_a_first_message_that_does_not_say_recorded_is_refused
  prompt sent as a dynamic variable
      -> test_place_call_sends_only_the_sealed_fields
  tenant dropped by the adapter
      -> test_place_call_sends_only_the_sealed_fields
  llm_id left out of the metadata
      -> test_place_call_sends_only_the_sealed_fields
  LLM id shape unchecked
      -> test_an_llm_id_that_is_not_an_id_dials_nothing
  LLM id not logged before the call
      -> test_the_llm_id_is_logged_before_the_call_goes_out
  404 and 409 read as refusals
      -> test_a_refused_call_is_classified
  other answers read as not placed
      -> test_a_refused_call_is_classified
  call transport errors keep their class
      -> test_a_call_step_failure_is_unknown
  refused call keeps its LLM
      -> test_a_failed_llm_delete_does_not_change_the_verdict
  LLM deleted when the call may be live
      -> test_a_refused_call_is_classified
  release: id unchecked
      -> test_release_sends_nothing_for_an_id_that_is_not_an_id
  release: transport failure raises
      -> test_a_failed_llm_delete_does_not_change_the_verdict
  release: failure not logged
      -> test_a_failed_release_logs_the_id_only
  voice.release lets a failure through
      -> test_voice_release_never_changes_the_verdict
  route: release before the record
      -> test_the_script_is_released_after_the_call_is_recorded
  route: never releases
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  reconcile: over call keeps its script
      -> test_reconcile_after_deletion_goes_to_a_person
  reconcile: recorded call keeps its script
      -> test_reconcile_after_deletion_goes_to_a_person
  release named before the call is over
      -> test_a_running_call_releases_nothing
  call_ended releases
      -> test_only_a_finished_call_names_what_to_release
  call_ended is terminal
      -> test_call_analyzed_is_the_terminal_event
  fetch: a running call is over
      -> test_a_running_call_releases_nothing
  fetch: terminal with nothing said
      -> test_fetch_call_reads_get_call_for_reconcile
  fetch: never-connected needs words
      -> test_reconcile_fails_a_call_that_never_connected_after_deletion
  fetch: empty answers count as said
      -> test_reconcile_after_deletion_goes_to_a_person
  parse: shape unchecked
      -> test_a_malformed_body_raises_value_error
  parse: deep nesting escapes
      -> test_a_malformed_body_raises_value_error
  parse: time range unchecked
      -> test_a_malformed_body_raises_value_error
  parse: llm_id type unchecked
      -> test_a_malformed_body_raises_value_error
  fetch_call: malformed body raises
      -> test_fetch_call_reads_get_call_for_reconcile
  hangup is always a person
      -> test_a_hangup_is_human_only_if_the_call_says_a_person_answered
  hangup on voicemail is a person
      -> test_disconnection_reasons_map_to_dispositions
  opening stops saying recorded
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  release: long timeout
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  release: 200 read as not deleted
      -> test_a_delete_that_answers_200_or_204_deleted
  preflight: stored prompt and greeting unchecked
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: greeting unchecked
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: voice_prompt unchecked
      -> test_preflight_refuses_with_one_reason_per_branch
  preflight: reads the latest LLM, not the agent's
      -> test_preflight_passes_a_clean_agent
  route: releases a report it refused
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  route: a tenant mismatch counted as bound
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  {{ check skips agent_prompt
      -> test_a_variable_in_sealed_text_is_refused_before_any_request
  {{ check skips voicemail_message
      -> test_a_variable_in_sealed_text_is_refused_before_any_request
  {{ in sealed text allowed
      -> test_a_variable_in_sealed_text_is_refused_before_any_request
  tenant dropped by the executor
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  tenant read from the wrong key
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  tenant read from outside metadata
      -> test_the_rails_call_resolves_by_its_own_signed_webhook
  quote fields not asked for
      -> test_the_analysis_schema_carries_a_quote_for_every_field
  LLM create timeout reads as may-have-dialled
      -> test_a_timed_out_llm_create_is_never_sent
  signature: timestamp length unbounded
      -> test_an_oversized_timestamp_is_a_bad_signature
  signature: timestamp not signed
      -> test_a_signed_malformed_body_is_an_audited_400
  signature: tolerance removed
      -> test_verify_webhook_refuses_a_time_outside_the_window
  signature: future timestamps allowed
      -> test_verify_webhook_refuses_a_time_outside_the_window
  signature: plain ==
      -> test_verify_webhook_compares_in_constant_time
  signature: no key still verifies
      -> test_verify_webhook_refuses_everything_without_a_key
  signature: wrong header
      -> test_a_signed_malformed_body_is_an_audited_400
  mid-call error reads as never connected
      -> test_disconnection_reasons_map_to_dispositions
  ids not escaped in paths
      -> test_a_ref_cannot_change_the_path_it_is_read_from
  release: the agent's own LLM deletable
      -> test_release_never_deletes_the_llm_the_agent_runs
  release: an unreadable agent deletes anyway
      -> test_release_deletes_nothing_when_the_agent_cannot_be_read
  release: agent read with the long timeout
      -> test_release_deletes_exactly_the_named_llm
  release: agent read errors escape
      -> test_release_deletes_nothing_when_the_agent_cannot_be_read
  refusal cleanup reads the agent
      -> test_a_failed_llm_delete_does_not_change_the_verdict
  no-llm_id warning dropped
      -> test_a_finished_call_with_no_llm_id_is_logged
  no-llm_id warning while the call runs
      -> test_no_llm_id_warning_while_there_is_nothing_to_release
  no-llm_id warning for every finished call
      -> test_no_llm_id_warning_while_there_is_nothing_to_release
  no-llm_id warning logs any call id
      -> test_a_call_id_that_is_not_an_id_is_not_logged
  log dropped: LLM create unanswered
      -> test_a_timed_out_llm_create_is_never_sent
  log dropped: LLM create gave no usable id
      -> test_an_llm_id_that_is_not_an_id_dials_nothing
  log dropped: release id is not an id
      -> test_release_sends_nothing_for_an_id_that_is_not_an_id
  id log gate: no letter required
      -> test_a_call_id_that_is_not_an_id_is_not_logged
  release logs an id with no letter: agent unreadable
      -> test_release_never_logs_an_llm_id_with_no_letter
  release logs an id with no letter: the agent runs it
      -> test_release_never_logs_an_llm_id_with_no_letter
  release logs an id with no letter: delete refused
      -> test_release_never_logs_an_llm_id_with_no_letter
  LLM create unreadable reads as may-have-dialled
      -> test_an_unreadable_llm_create_dials_nothing
  log dropped: LLM create answered unreadably
      -> test_an_unreadable_llm_create_dials_nothing
  log dropped: call outcome unknown on a status
      -> test_a_refused_call_is_classified
  log dropped: call outcome unknown on no call id
      -> test_an_answer_with_no_call_id_is_logged_as_unknown
  log dropped: call outcome unknown on an unreadable answer
      -> test_an_answer_with_no_call_id_is_logged_as_unknown
  preflight: a null handbook is refused
      -> test_preflight_passes_an_absent_or_null_handbook
  preflight: a non-integer version reads the latest
      -> test_preflight_refuses_with_one_reason_per_branch
  refusal log dropped: sealed text has a variable
      -> test_each_refusal_logs_why
  refusal log dropped: no recording notice
      -> test_each_refusal_logs_why
  refusal log dropped: Retell refused the call
      -> test_each_refusal_logs_why
  fetch: empty-string answers count as said
      -> test_reconcile_after_deletion_goes_to_a_person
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
from flask import url_for

from models import db
from r6.actions import voice
from r6.actions.call_records import CallRecord
from r6.actions.models import ProposedAction
from r6.actions.playbooks import (OUTCOME_TYPES, load_all, outcome_schema,
                                  render)
from r6.actions.rails import _ProviderTransportError, delegated_call
from r6.actions.registry import _REGISTRY
from r6.actions.voice import retell
from r6.models import AuditEventRecord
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
        first_message='Hi, this is an AI assistant, and this call is being '
                      'recorded and transcribed. I\'m calling on behalf of '
                      'Sunny. Am I speaking with Northside Family Practice?',
        agent_prompt='CALL RULES ... Step 2, only after step 1. Ask: Could '
                     'you tell me your opening hours?',
        voicemail_message='Sorry, wrong number. Goodbye.',
        outcome_schema=copy.deepcopy(OUTCOME_SCHEMA),
        max_duration_s=600,
        metadata={'action_id': 'act-1', 'attempt_id': 'attempt-1',
                  'tenant_id': TENANT},
        idempotency_key='attempt-1')


class _Raw(bytes):
    """A response body that is not JSON."""


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, _Raw):
            raise requests.exceptions.JSONDecodeError('unreadable', '', 0)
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
    # get-retell-llm defaults to the latest version; read the one the
    # agent runs (version 0 in the recorded agent).
    assert http.sent[1]['params'] == {'version': 0}


def test_preflight_reads_the_latest_llm_only_when_the_agent_names_none(http):
    status, agent = http.routes[('GET', AGENT)]
    http.routes[('GET', AGENT)] = (status, dict(agent, response_engine={
        'type': 'retell-llm', 'llm_id': 'llm_stored'}))
    assert retell.RetellVoiceProvider().preflight() == []
    assert http.sent[1]['params'] is None


AGENT, LLM = '/get-agent/agent_fixture', '/get-retell-llm/llm_stored'
TOOLS = 'the agent has session tools attached'
MEMORY = 'the agent does not have contact memory explicitly off'
REWRITES = ('the agent adds provider prompt text or rewrites what it says '
            '(handbook, expressive or colloquial mode)')
STORAGE = 'the agent may keep transcripts and recordings'
OPEN_LINKS = 'the agent does not sign its recording links'
HANGS_UP = 'the agent hangs up at a phone menu'
SAYS = 'the agent LLM says more than the placeholder'
LLM_EXTRA = 'the agent LLM has MCP servers or states'
LLM_TOOL = 'the agent LLM has a tool beyond end_call'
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
    # "An empty object enables the Retell-provided prompt": an empty entry,
    # and, read the other way, an empty config.
    (AGENT, 'handbook_config', {'conversational': {}}, REWRITES),
    (AGENT, 'handbook_config', {}, REWRITES),
    (AGENT, 'handbook_config', False, REWRITES),
    # Every entry off is still a config: what it does is not documented.
    (AGENT, 'handbook_config', {'conversational': None,
                                'high_empathy': False}, REWRITES),
    (AGENT, 'handbook_config', 'on', REWRITES),
    (AGENT, 'enable_expressive_mode', True, REWRITES),
    (AGENT, 'enable_colloquial_model', True, REWRITES),
    (AGENT, 'response_engine',
     {'type': 'conversation-flow', 'conversation_flow_id': 'x'}, NO_LLM),
    (AGENT, 'response_engine',
     {'type': 'conversation-flow', 'llm_id': 'llm_stored'}, NO_LLM),
    (AGENT, 'response_engine', 'absent', NO_LLM),
    (AGENT, 'response_engine', 'retell-llm', NO_LLM),
    # A version that is not an integer: no guessing which LLM runs.
    (AGENT, 'response_engine', {'type': 'retell-llm', 'llm_id': 'llm_stored',
                                'version': '0'}, NO_LLM),
    (AGENT, 'response_engine', {'type': 'retell-llm', 'llm_id': 'llm_stored',
                                'version': True}, NO_LLM),
    (LLM, 'knowledge_base_ids', ['knowledge_base_1'],
     'the agent LLM has a knowledge base attached'),
    (LLM, 'mcps', [{'name': 'mcp', 'url': BASE}], LLM_EXTRA),
    (LLM, 'states', [{'name': 'one'}], LLM_EXTRA),
    (LLM, 'general_tools', [{'type': 'transfer_call', 'name': 'to_desk'}],
     LLM_TOOL),
    (LLM, 'general_tools', ['end_call'], LLM_TOOL),
    (LLM, 'general_tools', {'type': 'end_call'}, LLM_TOOL),
    (LLM, 'general_tools', 5, LLM_TOOL),
    # Text the stored LLM would say if a call ever ran on it.
    (LLM, 'general_prompt', 'Ask for the member\'s date of birth.', SAYS),
    (LLM, 'general_prompt', 'absent', SAYS),
    (LLM, 'begin_message', 'Hello, this is the clinic line.', SAYS),
    (LLM, 'begin_message', 'absent', SAYS),
    (LLM, 'voice_prompt', 'Sound like a nurse.', SAYS),
    (AGENT, 'ivr_option', {'action': {'type': 'hangup'}}, HANGS_UP),
    (AGENT, 'ivr_option', {}, HANGS_UP),
    # A call's own LLM may have the keypad; the stored one only hangs up.
    (LLM, 'general_tools', [{'type': 'press_digit', 'name': 'press_digit'}],
     LLM_TOOL),
])
def test_preflight_refuses_with_one_reason_per_branch(
        http, path, key, value, reason):
    _set(http, path, **{key: value})
    assert retell.RetellVoiceProvider().preflight() == [reason]


@pytest.mark.parametrize('path,key,value', [
    (AGENT, 'handbook_config', None), (AGENT, 'handbook_config', 'absent')])
def test_preflight_passes_an_absent_or_null_handbook(http, path, key, value):
    _set(http, path, **{key: value})
    assert retell.RetellVoiceProvider().preflight() == []


@pytest.mark.parametrize('path,reason', [
    (AGENT, 'the agent could not be read'), (LLM, NO_LLM)])
def test_preflight_refuses_what_it_cannot_read(http, path, reason):
    http.routes[('GET', path)] = (404, {})
    assert retell.RetellVoiceProvider().preflight() == [reason]


@pytest.mark.parametrize('webhook', [
    None, 5, 'https://app.example.test/r6/actions/voice-callback/retell',
    BASE + '.evil.test/r6/actions/voice-callback/retell',
    # Under PUBLIC_BASE_URL but not the voice callback: every report, and
    # with it every transcript, would be lost.
    BASE + '/r6/actions/callback/retell',
    BASE + '/r6/actions/voice-callback/retell/x',
    BASE + '/r6/actions/voice-callback/fake'])
def test_preflight_refuses_a_webhook_that_is_not_the_callback(http, webhook):
    _set(http, AGENT, webhook_url=webhook)
    assert retell.RetellVoiceProvider().preflight() == [
        "the agent webhook is not this server's voice callback"]


def test_the_webhook_preflight_wants_is_the_route_that_verifies(app):
    with app.test_request_context():
        assert url_for('actions.voice_callback',
                       provider='retell') == retell.WEBHOOK_PATH


@pytest.mark.parametrize('path,key,reason', [
    (AGENT, 'agent_id', 'the agent could not be read'),
    (AGENT, 'version', 'the agent could not be read'),
    (AGENT, 'last_modification_timestamp', 'the agent could not be read'),
    (LLM, 'llm_id', NO_LLM),
    (LLM, 'last_modification_timestamp', NO_LLM),
])
def test_preflight_refuses_a_response_missing_what_is_always_sent(
        http, path, key, reason):
    """The schema says these are always returned. Without one, the body is
    not the documented one, and its absent settings prove nothing."""
    _set(http, path, **{key: 'absent'})
    assert retell.RetellVoiceProvider().preflight() == [reason]


class _Seen(dict):
    """A response body that remembers every key it was asked for."""
    asked = set()

    def get(self, key, default=None):
        _Seen.asked.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        _Seen.asked.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        _Seen.asked.add(key)
        return super().__contains__(key)


def test_preflight_reads_only_documented_fields(http):
    """Each top-level name preflight reads from the agent or the LLM is in
    one of the two response schemas, taken from Retell's OpenAPI file
    (tests/fixtures/retell/documented_fields.json says which revision).
    A misspelt name would read as absent, which preflight takes as unset.

    What it does not cover: the names checked against the union of both
    schemas, not each body against its own; and names inside nested
    objects (response_engine's type, llm_id and version, contact memory's
    two flags) are not tracked. Contact memory fails
    closed; a wrong version name would read the latest LLM, which
    test_preflight_passes_a_clean_agent catches by its request."""
    documented = json.loads((FIXTURES / 'documented_fields.json').read_text())
    _Seen.asked = set()
    for path in (AGENT, LLM):
        status, body = http.routes[('GET', path)]
        http.routes[('GET', path)] = (status, _Seen(body))
    _Seen.asked.clear()
    assert retell.RetellVoiceProvider().preflight() == []
    agent_fields = set(documented['AgentResponse']['fields'])
    llm_fields = set(documented['RetellLLMResponse']['fields'])
    assert _Seen.asked <= agent_fields | llm_fields
    for name in ('enable_colloquial_model', 'enable_expressive_mode',
                 'handbook_config', 'contact_memory_config',
                 'pre_session_tools', 'post_session_tools',
                 'data_storage_setting', 'opt_in_signed_url', 'webhook_url',
                 'webhook_events', 'ivr_option'):
        assert name in _Seen.asked and name in agent_fields, name
    for name in ('general_tools', 'knowledge_base_ids', 'mcps', 'states'):
        assert name in _Seen.asked and name in llm_fields, name
    assert set(documented['AgentResponse']['always']) == \
        retell._AGENT_ALWAYS
    assert set(documented['RetellLLMResponse']['always']) == \
        retell._LLM_ALWAYS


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
        # The LLM's id rides along, so the report of the call names what
        # to delete.
        'metadata': {'action_id': 'act-1', 'attempt_id': 'attempt-1',
                     'tenant_id': TENANT, 'llm_id': 'llm_percall'},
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


@pytest.mark.parametrize('field', ['first_message', 'agent_prompt',
                                   'voicemail_message'])
def test_a_variable_in_sealed_text_is_refused_before_any_request(http, field):
    """Retell fills {{name}} from variables it holds, contact memory among
    them, in any of the three texts."""
    sealed = _sealed()
    sealed[field] += ' {{contact_memory}}'
    with pytest.raises(_ProviderTransportError):
        retell.RetellVoiceProvider().place_call(**sealed)
    assert http.sent == []


def test_the_sealed_opening_says_what_place_call_requires():
    """The opening every plan seals passes the recording check."""
    assert retell.RECORDING_NOTICE in render.OPENING


@pytest.mark.parametrize('first', [
    'Hi, this is an AI assistant, and this call is being transcribed.',
    'Hi, this is an AI assistant. This call is recorded.',
])
def test_a_first_message_that_does_not_say_recorded_is_refused(http, first):
    """Retell records every call while it runs."""
    sealed = _sealed()
    sealed['first_message'] = first
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**sealed)
    assert exc.value.outcome_unknown is False
    assert http.sent == []


@pytest.mark.parametrize('body', [{}, {'llm_id': ''}, {'llm_id': 5},
                                  {'llm_id': '../x'}, {'llm_id': 'a' * 129}])
def test_an_llm_id_that_is_not_an_id_dials_nothing(http, caplog, body):
    http.routes[('POST', '/create-retell-llm')] = (201, body)
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False
    assert [s['path'] for s in http.sent] == ['/create-retell-llm']
    assert ('retell LLM create gave no usable id: attempt=attempt-1 HTTP 201'
            in caplog.text)


def test_the_llm_id_is_logged_before_the_call_goes_out(http, caplog):
    """If nothing about the call ever comes back, the log line is how the
    script at Retell is found."""
    routed = requests.request   # the http fixture's router

    def request(method, url, **kw):
        if url.endswith('/v2/create-phone-call'):
            assert 'llm_id=llm_percall attempt=attempt-1' in caplog.text
            raise requests.Timeout()
        return routed(method, url, **kw)

    caplog.set_level('INFO', logger='r6.actions.voice.retell')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr('requests.request', request)
        with pytest.raises(_ProviderTransportError) as exc:
            retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is True


def test_a_failed_llm_create_dials_nothing(http, caplog):
    http.routes[('POST', '/create-retell-llm')] = (500, {})
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False
    assert [s['path'] for s in http.sent] == ['/create-retell-llm']
    assert ('retell LLM create gave no usable id: attempt=attempt-1 HTTP 500'
            in caplog.text)


def test_a_timed_out_llm_create_is_never_sent(http, monkeypatch, caplog):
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
    # No status: the create was never answered.
    assert 'retell LLM create unanswered: attempt=attempt-1' in caplog.text


def test_an_unreadable_llm_create_dials_nothing(http, caplog):
    """Answered, so not 'unanswered'; nothing dialled, so not unknown."""
    http.routes[('POST', '/create-retell-llm')] = (201, _Raw(b'<html>'))
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False
    assert [s['path'] for s in http.sent] == ['/create-retell-llm']
    assert ('retell LLM create answered unreadably: attempt=attempt-1 '
            'HTTP 201') in caplog.text
    assert 'unanswered' not in caplog.text


UNKNOWN_LINE = 'retell call outcome unknown: attempt=attempt-1 HTTP %d'


@pytest.mark.parametrize('status,unknown', [
    (400, False), (401, False), (402, False), (422, False), (429, False),
    (302, True), (404, True), (409, True), (500, True), (502, True)])
def test_a_refused_call_is_classified(http, caplog, status, unknown):
    http.routes[('POST', '/v2/create-phone-call')] = (status, {})
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is unknown
    # The per-call LLM holds the person's details. It goes when no call
    # can be using it, and stays while one might be.
    assert [s['path'] for s in http.sent[2:]] == (
        [] if unknown else ['/delete-retell-llm/llm_percall'])
    # An unknown answer says which one; a refusal has its own line.
    assert ((UNKNOWN_LINE % status) in caplog.text) is unknown


@pytest.mark.parametrize('body', [{}, {'call_id': ''}, {'call_id': 5},
                                  _Raw(b'<html>')])
def test_an_answer_with_no_call_id_is_logged_as_unknown(http, caplog, body):
    """A 2xx may have dialled, so the rail judges it unknown; the log says
    which attempt and which status."""
    http.routes[('POST', '/v2/create-phone-call')] = (201, body)
    if isinstance(body, _Raw):
        with pytest.raises(_ProviderTransportError) as exc:
            retell.RetellVoiceProvider().place_call(**_sealed())
        assert exc.value.outcome_unknown is True
    else:
        placed = retell.RetellVoiceProvider().place_call(**_sealed())
        assert placed.provider_ref == ''
    assert (UNKNOWN_LINE % 201) in caplog.text


@pytest.mark.parametrize('case,line', [
    ('variable', 'retell call not sent: sealed text has a variable: '
                 'attempt=attempt-1'),
    ('no notice', 'retell call not sent: no recording notice: '
                  'attempt=attempt-1'),
    *[(status, 'retell call refused: attempt=attempt-1 HTTP %d' % status)
      for status in (400, 401, 402, 422, 429)]])
def test_each_refusal_logs_why(http, caplog, case, line):
    """A revoked key, no credit and a lost recording notice all end as a
    provider error; the log says which, by attempt id and status only."""
    sealed = _sealed()
    if case == 'variable':
        sealed['agent_prompt'] += ' {{contact_memory}}'
    elif case == 'no notice':
        sealed['first_message'] = 'Hi, this is an AI assistant.'
    else:
        http.routes[('POST', '/v2/create-phone-call')] = (
            case, {'message': 'Sunny 412-555-0177'})
    with pytest.raises(_ProviderTransportError):
        retell.RetellVoiceProvider().place_call(**sealed)
    assert caplog.messages == [line]
    assert 'Sunny' not in caplog.text


@pytest.mark.parametrize('error', [
    requests.Timeout, requests.ConnectionError,
    requests.exceptions.ChunkedEncodingError, requests.RequestException,
    requests.exceptions.InvalidJSONError])
def test_a_call_step_failure_is_unknown(http, monkeypatch, error):
    """Once the call request may have left, no failure says it did not
    dial: failed would invite a second call."""
    routed = requests.request   # the http fixture's router

    def request(method, url, **kw):
        if url.endswith('/v2/create-phone-call'):
            http.sent.append({'path': '/v2/create-phone-call'})
            raise error()
        return routed(method, url, **kw)

    monkeypatch.setattr('requests.request', request)
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is True
    # It may be live, so its LLM stays.
    assert not any('delete' in s['path'] for s in http.sent)


@pytest.mark.parametrize('body', [b'not json', b''])
def test_an_unreadable_call_answer_is_unknown(http, body):
    http.routes[('POST', '/v2/create-phone-call')] = (201, _Raw(body))
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is True
    assert not any('delete' in s['path'] for s in http.sent)


@pytest.mark.parametrize('answer', [requests.Timeout, 500])
def test_a_failed_llm_delete_does_not_change_the_verdict(http, monkeypatch,
                                                         answer):
    """Retell refused the call, and then the delete of its LLM fails: the
    call is still known not placed, and nothing raises."""
    http.routes[('POST', '/v2/create-phone-call')] = (400, {})
    routed = requests.request   # the http fixture's router

    def request(method, url, **kw):
        if method == 'DELETE':
            http.sent.append({'method': 'DELETE', 'path': url})
            if answer is requests.Timeout:
                raise requests.Timeout()
            return _Resp(answer, {})
        return routed(method, url, **kw)

    monkeypatch.setattr('requests.request', request)
    with pytest.raises(_ProviderTransportError) as exc:
        retell.RetellVoiceProvider().place_call(**_sealed())
    assert exc.value.outcome_unknown is False
    assert [s['path'] for s in http.sent if s['method'] == 'DELETE'] == [
        retell.API + '/delete-retell-llm/llm_percall']
    # The id was made in this call, so the agent is not read first.
    assert [s['method'] for s in http.sent] == ['POST', 'POST', 'DELETE']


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
    # Only the bound report asks for its script to go: the one with no
    # tenant was refused, and the 401 was not signed.
    assert [s['path'] for s in http.sent if s['method'] == 'DELETE'] == [
        '/delete-retell-llm/llm_percall']
    assert http.sent[-1]['method'] == 'DELETE'
    assert http.sent[-1]['timeout'] == retell.RELEASE_TIMEOUT_S == 2


def test_a_signed_malformed_body_is_an_audited_400(client, http,
                                                   monkeypatch):
    monkeypatch.setenv('VOICE_PROVIDER', 'retell')
    raw = b'{"event": "call_analyzed", "call": []}'
    assert client.post('/r6/actions/voice-callback/retell', data=raw,
                       headers=_signed(raw)).status_code == 400
    details = [a.detail for a in AuditEventRecord.query.all()]
    assert details == ['voice webhook rejected: malformed body']


def test_an_adapter_bug_is_not_a_malformed_body(monkeypatch):
    """A fault in this code raises as itself, so the route reports it as
    the server's, not as the provider sending a bad body."""
    def broken(call):
        raise TypeError('a bug')

    monkeypatch.setattr(retell, '_disposition', broken)
    with pytest.raises(TypeError):
        retell.RetellVoiceProvider().parse_event(
            (FIXTURES / 'call_analyzed.json').read_bytes())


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
    b'\xff', b'[' * 200_000,
    b'{"event": "call_analyzed", "call": {"metadata": {"llm_id": 5}}}',
    b'{"event": "call_analyzed", "call": {"metadata": {"action_id": []}}}',
    b'{"event": "call_analyzed", "call": {"transcript_object":'
    b' [{"role": "user", "content": 5}]}}',
    b'{"event": "call_analyzed", "call": {"start_timestamp": -1}}',
    b'{"event": "call_analyzed", "call": {"start_timestamp": "1"}}',
    b'{"event": "call_analyzed", "call": {"end_timestamp": true}}',
    b'{"event": "call_analyzed", "call": {"call_analysis":'
    b' {"custom_analysis_data": []}}}',
    b'{"event": "call_analyzed", "call": {"call_id": 5}}',
], ids=range(20))
def test_a_malformed_body_raises_value_error(raw):
    with pytest.raises(ValueError):
        retell.RetellVoiceProvider().parse_event(raw)


@pytest.mark.parametrize('reason,in_voicemail,disposition', [
    ('dial_no_answer', False, 'no_answer'),
    ('dial_busy', False, 'busy'),
    ('dial_failed', False, 'failed_to_connect'),
    ('invalid_destination', False, 'failed_to_connect'),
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


def test_a_hangup_on_a_menu_is_ivr_only():
    """MUTATION: drop the 'ivr' branch of _disposition -> red."""
    body = _fixture('call_analyzed.json')
    body['call']['call_analysis']['custom_analysis_data']['reached'] = 'ivr'
    event = retell.RetellVoiceProvider().parse_event(
        json.dumps(body).encode())
    assert event.disposition == 'ivr_only'


@pytest.mark.parametrize('reached', ['voicemail', 'none', None, []])
def test_a_hangup_is_human_only_if_the_call_says_a_person_answered(reached):
    """Who hung up does not show who was there."""
    body = _fixture('call_analyzed.json')
    body['call']['call_analysis']['custom_analysis_data']['reached'] = reached
    event = retell.RetellVoiceProvider().parse_event(
        json.dumps(body).encode())
    assert event.disposition == 'unknown'


def test_fetch_call_reads_get_call_for_reconcile(http):
    event = retell.RetellVoiceProvider().fetch_call('call_fixture')
    assert event.terminal is True and event.provider_ref == 'call_fixture'
    assert event.release_ref == 'llm_percall'
    assert http.sent[0]['path'] == '/v2/get-call/call_fixture'
    status, call = http.routes[('GET', '/v2/get-call/call_fixture')]
    http.routes[('GET', '/v2/get-call/call_fixture')] = (status, {
        k: v for k, v in call.items()
        if k not in ('call_analysis', 'transcript_object')})
    event = retell.RetellVoiceProvider().fetch_call('call_fixture')
    # Over, so its script can go; nothing said is left, so no record.
    assert (event.terminal, event.release_ref) == (False, 'llm_percall')
    http.routes[('GET', '/v2/get-call/call_fixture')] = (404, {})
    assert retell.RetellVoiceProvider().fetch_call('call_fixture') is None
    http.routes[('GET', '/v2/get-call/call_fixture')] = (
        200, dict(call, metadata='x'))
    assert retell.RetellVoiceProvider().fetch_call('call_fixture') is None


def _without(*keys):
    return lambda call: {k: v for k, v in call.items() if k not in keys}


#: What get-call may return once Retell has deleted a call's content, and
#: whether what is left is enough to be the call's record.
DELETED = {
    'analysis_gone': (_without('call_analysis'), True),
    'analysis_null': (lambda call: dict(call, call_analysis=None), True),
    'answers_gone': (lambda call: dict(call, call_analysis={
        'in_voicemail': False}), True),
    'transcript_gone': (_without('transcript', 'transcript_object'), True),
    'reason_gone': (_without('disconnection_reason'), True),
    'content_gone': (_without('call_analysis', 'transcript',
                              'transcript_object'), False),
    'empty_string_answers_no_words': (lambda call: dict(
        _without('transcript', 'transcript_object')(call),
        call_analysis={'in_voicemail': False, 'custom_analysis_data': {
            k: '' for k in call['call_analysis']['custom_analysis_data']}}),
        False),
    'empty_answers_no_words': (lambda call: dict(
        _without('transcript', 'transcript_object')(call),
        call_analysis={'in_voicemail': None,
                       'custom_analysis_data': {'reached': None}}), False),
    'metadata_gone': (_without('metadata'), None),
    'status_gone': (_without('call_status'), None),
    'basic_only': (lambda call: {k: call[k] for k in (
        'call_id', 'call_status', 'start_timestamp', 'end_timestamp',
        'metadata')}, False),
    'id_only': (lambda call: {'call_id': call['call_id']}, None),
}


@pytest.mark.parametrize('left', DELETED)
def test_reconcile_after_deletion_goes_to_a_person(client, http, monkeypatch,
                                                   left):
    """The webhook never came and Retell has deleted the call's content. A
    call that may have connected is never failed, an empty record is never
    stored as if it were the call's, and the script goes whenever the call
    is known to be over and still names it. None: not bound, so untouched."""
    monkeypatch.setenv('VOICE_PROVIDER', 'retell')
    monkeypatch.setitem(_REGISTRY, 'delegated-call',
                        delegated_call.DelegatedCallExecutor())
    action_id = _row(timedelta(hours=2), ref='call_fixture')
    call = http.routes[('GET', '/v2/get-call/call_fixture')][1]
    call['metadata'] = dict(call['metadata'], action_id=action_id)
    left_of, stored = DELETED[left]
    http.routes[('GET', '/v2/get-call/call_fixture')] = (200, left_of(call))
    _reap(client, monkeypatch)
    assert http.sent[0]['path'] == '/v2/get-call/call_fixture'
    action = ProposedAction.query.filter_by(id=action_id).one()
    assert action.status == 'needs_review'
    assert CallRecord.query.filter_by(action_id=action_id).count() == (
        stored is True)
    deleted = [s['path'] for s in http.sent if s['method'] == 'DELETE']
    assert deleted == ([] if stored is None
                       else ['/delete-retell-llm/llm_percall'])


def test_reconcile_fails_a_call_that_never_connected_after_deletion(
        client, http, monkeypatch):
    """The reason survives deletion and proves nothing was said."""
    monkeypatch.setenv('VOICE_PROVIDER', 'retell')
    monkeypatch.setitem(_REGISTRY, 'delegated-call',
                        delegated_call.DelegatedCallExecutor())
    action_id = _row(timedelta(hours=2), ref='call_fixture')
    call = http.routes[('GET', '/v2/get-call/call_fixture')][1]
    http.routes[('GET', '/v2/get-call/call_fixture')] = (200, {
        'call_id': 'call_fixture', 'call_status': 'not_connected',
        'disconnection_reason': 'dial_busy',
        'metadata': dict(call['metadata'], action_id=action_id)})
    _reap(client, monkeypatch)
    action = ProposedAction.query.filter_by(id=action_id).one()
    assert (action.status, action.outcome_summary) == ('failed', 'busy')
    assert CallRecord.query.filter_by(action_id=action_id).one(
        ).disposition == 'busy'


def test_a_running_call_releases_nothing(http):
    status, call = http.routes[('GET', '/v2/get-call/call_fixture')]
    http.routes[('GET', '/v2/get-call/call_fixture')] = (
        status, dict(call, call_status='ongoing'))
    event = retell.RetellVoiceProvider().fetch_call('call_fixture')
    assert (event.terminal, event.release_ref) == (False, '')


# --- release ---------------------------------------------------------------

def test_release_deletes_exactly_the_named_llm(http):
    retell.RetellVoiceProvider().release('llm_percall')
    assert [(s['method'], s['path']) for s in http.sent] == [
        ('GET', '/get-agent/agent_fixture'),
        ('DELETE', '/delete-retell-llm/llm_percall')]
    assert [s['timeout'] for s in http.sent] == [retell.RELEASE_TIMEOUT_S] * 2


def test_release_never_deletes_the_llm_the_agent_runs(http, caplog):
    """The id comes from the call's metadata, not from anything stored
    here: the agent's own LLM, the placeholder, is refused by name."""
    retell.RetellVoiceProvider().release('llm_stored')
    assert [s['method'] for s in http.sent] == ['GET']
    assert 'llm_id=llm_stored is the one the agent runs' in caplog.text


@pytest.mark.parametrize('answer', [
    requests.Timeout, (500, {}), (200, _Raw(b'<html>')), (200, None),
    (200, {'agent_id': 'a'}),
    (200, {'response_engine': {'type': 'retell-llm'}})])
def test_release_deletes_nothing_when_the_agent_cannot_be_read(
        http, monkeypatch, caplog, answer):
    routed = requests.request   # the http fixture's router

    def request(method, url, **kw):
        if method == 'GET':
            http.sent.append({'method': 'GET'})
            if answer is requests.Timeout:
                raise requests.Timeout()
            return _Resp(*answer)
        return routed(method, url, **kw)

    monkeypatch.setattr('requests.request', request)
    retell.RetellVoiceProvider().release('llm_percall')
    assert [s['method'] for s in http.sent] == ['GET']
    assert 'llm_id=llm_percall, the agent could not be read' in caplog.text


@pytest.mark.parametrize('ref', ['../x', 'llm percall', 'a' * 129, '\x00'])
def test_release_sends_nothing_for_an_id_that_is_not_an_id(http, caplog, ref):
    """Release has no attempt id, and the ref is untrusted, so the line
    carries neither."""
    retell.RetellVoiceProvider().release(ref)
    assert http.sent == []
    assert [r.getMessage() for r in caplog.records
            if r.name == retell.logger.name] == [
        'retell LLM not deleted: the id is not an id']


@pytest.mark.parametrize('status', [400, 404, 422, 500])
def test_a_failed_release_logs_the_id_only(http, caplog, status):
    """Gone already on a repeat, or still there: either way it is logged
    so it can be looked up, and nothing raises."""
    http.routes[('DELETE', '/delete-retell-llm/llm_percall')] = (
        status, {'message': 'Sunny 412-555-0177'})
    retell.RetellVoiceProvider().release('llm_percall')
    assert 'llm_id=llm_percall HTTP %d' % status in caplog.text
    assert 'Sunny' not in caplog.text


def test_a_release_that_times_out_is_logged_not_raised(http, monkeypatch,
                                                      caplog):
    routed = requests.request   # the http fixture's router

    def slow(method, url, **kw):
        assert kw['timeout'] == retell.RELEASE_TIMEOUT_S
        if method == 'GET':
            return routed(method, url, **kw)
        raise requests.Timeout()

    monkeypatch.setattr('requests.request', slow)
    retell.RetellVoiceProvider().release('llm_percall')
    assert 'llm_id=llm_percall HTTP Timeout' in caplog.text


@pytest.mark.parametrize('status', [200, 204])
def test_a_delete_that_answers_200_or_204_deleted(http, caplog, status):
    """The script counts both as deleted; so does release."""
    http.routes[('DELETE', '/delete-retell-llm/llm_percall')] = (status, None)
    retell.RetellVoiceProvider().release('llm_percall')
    assert 'not deleted' not in caplog.text


def test_voice_release_never_changes_the_verdict(caplog):
    class Broken:
        name = 'broken'

        def release(self, ref):
            raise RuntimeError('Sunny 412-555-0177')

    event = retell.RetellVoiceProvider().parse_event(
        (FIXTURES / 'call_analyzed.json').read_bytes())
    voice.release(Broken(), event)   # does not raise
    assert 'RuntimeError' in caplog.text and 'Sunny' not in caplog.text


def test_only_a_finished_call_names_what_to_release():
    body = _fixture('call_analyzed.json')
    parse = retell.RetellVoiceProvider().parse_event
    assert parse(json.dumps(body).encode()).release_ref == 'llm_percall'
    for event in ('call_started', 'call_ended'):
        body['event'] = event
        assert parse(json.dumps(body).encode()).release_ref == ''


NO_LLM_ID_WARNING = 'retell call over with no llm_id in its metadata'


@pytest.mark.parametrize('metadata', [
    {'action_id': 'a', 'tenant_id': 't'}, {'llm_id': ''}, {'llm_id': None},
    None])
def test_a_finished_call_with_no_llm_id_is_logged(http, caplog, metadata):
    """place_call always sends one: without it the script stays at
    Retell, so say so, by call id only. Both readers: the webhook's and
    reconcile's."""
    body = _fixture('call_analyzed.json')
    body['call']['metadata'] = metadata
    body['call']['transcript_object'][0]['content'] = 'Sunny 412-555-0177'
    retell.RetellVoiceProvider().parse_event(json.dumps(body).encode())
    assert caplog.messages == [NO_LLM_ID_WARNING + ': call_id=call_fixture']
    caplog.clear()
    http.routes[('GET', '/v2/get-call/call_fixture')] = (200, body['call'])
    retell.RetellVoiceProvider().fetch_call('call_fixture')
    assert caplog.messages == [NO_LLM_ID_WARNING + ': call_id=call_fixture']
    assert 'Sunny' not in caplog.text


@pytest.mark.parametrize('call_id', ['Sunny 412-555-0177', '412-555-0177',
                                     '4125550177'])
def test_a_call_id_that_is_not_an_id_is_not_logged(caplog, call_id):
    """Digits and dashes have an id's characters but no letter: a phone
    number is never logged."""
    body = _fixture('call_analyzed.json')
    body['call'].update(metadata={}, call_id=call_id)
    retell.RetellVoiceProvider().parse_event(json.dumps(body).encode())
    assert caplog.messages == [NO_LLM_ID_WARNING + ': call_id=(not an id)']


PHONE = '412-555-0177'


@pytest.mark.parametrize('site,line', [
    ('agent unreadable', 'llm_id=(not an id), the agent could not be read'),
    ('agent runs it', 'llm_id=(not an id) is the one the agent runs'),
    ('delete refused', 'llm_id=(not an id) HTTP 404')])
def test_release_never_logs_an_llm_id_with_no_letter(http, caplog, site,
                                                       line):
    """Each of release's lines that names the id: the value comes from
    signed metadata, but a phone number never reaches the log."""
    if site == 'agent unreadable':
        http.routes[('GET', AGENT)] = (500, {})
    elif site == 'agent runs it':
        _set(http, AGENT, response_engine={'type': 'retell-llm',
                                           'llm_id': PHONE})
    else:
        http.routes[('DELETE', '/delete-retell-llm/' + PHONE)] = (404, None)
    retell.RetellVoiceProvider().release(PHONE)
    assert '412' not in caplog.text
    assert 'retell LLM not deleted: ' + line in caplog.text


def test_no_llm_id_warning_while_there_is_nothing_to_release(http, caplog):
    """Named, or not over yet: nothing is missing."""
    parse = retell.RetellVoiceProvider().parse_event
    body = _fixture('call_analyzed.json')
    parse(json.dumps(body).encode())
    retell.RetellVoiceProvider().fetch_call('call_fixture')
    body['call']['metadata'] = {}
    for event in ('call_started', 'call_ended'):
        body['event'] = event
        parse(json.dumps(body).encode())
    status, call = http.routes[('GET', '/v2/get-call/call_fixture')]
    http.routes[('GET', '/v2/get-call/call_fixture')] = (
        status, dict(call, call_status='ongoing', metadata={}))
    retell.RetellVoiceProvider().fetch_call('call_fixture')
    assert NO_LLM_ID_WARNING not in caplog.text


def test_a_ref_cannot_change_the_path_it_is_read_from(http):
    http.routes[('GET', '/v2/get-call/..%2Fx%3Fy')] = (404, {})
    assert retell.RetellVoiceProvider().fetch_call('../x?y') is None
