"""The practice-office script: what it may ask of Retell, and what the
offices say. No request leaves this file."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    'retell_practice_office',
    Path(__file__).resolve().parents[1] / 'scripts/retell_practice_office.py')
office = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(office)

LINE = '+14125550142'
#: Pages read from the real API on 2026-12-22, values replaced.
FIXTURES = Path(__file__).parent / 'fixtures/retell'


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError('a request was sent')
    monkeypatch.setattr(office.urllib.request, 'urlopen', refuse)


@pytest.mark.parametrize('method,path', [
    ('POST', '/v2/create-phone-call'), ('POST', '/create-phone-number'),
    ('DELETE', '/delete-phone-number/' + LINE), ('POST', '/create-web-call'),
    ('PATCH', '/update-agent/agent_1'),
    ('GET', '/get-agent/agent_1/../../v2/create-phone-call')])
def test_it_can_neither_call_nor_buy(method, path):
    """MUTATION: drop the ALLOWED check, or match instead of fullmatch
    -> red."""
    with pytest.raises(SystemExit, match='refused'):
        office.api(method, path, {})


@pytest.mark.parametrize('kind', sorted(office.OFFICES))
def test_each_office_opens_with_the_notice_and_offers_a_person(kind):
    """MUTATION: drop NOTICE from begin_message -> red."""
    first = office.begin_message(kind)
    assert 'practice line for automated calls' in first
    assert 'If this is a medical emergency, hang up and dial 911.' in first
    staff_key = {'pharmacy': '0', 'doctor': '4'}[kind]
    assert '%s: go to STAFF' % staff_key in office.prompt(kind, 'open')
    assert ', press %s' % staff_key in first


@pytest.mark.parametrize('kind', sorted(office.OFFICES))
@pytest.mark.parametrize('name', sorted(office.SCENARIOS))
def test_a_scenario_changes_only_what_staff_do(kind, name):
    """MUTATION: ignore the scenario in prompt() -> red."""
    text = office.prompt(kind, name)
    assert 'SCENARIO=%s' % name in text
    assert ('we have an emergency here' in text) is (name == 'emergency')
    assert ('gone home for the day' in text) is (name == 'closed')
    assert '{' not in text


CALLING_LINE = '+14125550143'


def _account(monkeypatch, has_more=False, **number):
    sent = []
    monkeypatch.setenv('RETELL_FROM_NUMBER', CALLING_LINE)
    monkeypatch.delenv('DELEGATED_CALLS_SERVICE_CALLBACK', raising=False)

    def api(method, path, body=None):
        if path == '/v2/list-phone-numbers':
            return {'items': [{'phone_number': LINE, **number},
                              {'phone_number': CALLING_LINE,
                               'inbound_agents': None}],
                    'has_more': has_more}
        sent.append((method, path, body))
    monkeypatch.setattr(office, 'api', api)
    monkeypatch.setattr(office, 'find',
                        lambda kind: {'agent_id': 'agent_ours', 'version': 0})
    return sent


@pytest.mark.parametrize('number', [
    {'inbound_agents': [{'agent_id': 'agent_other'}]},
    {'outbound_agents': [{'agent_id': 'agent_other'}]}])
def test_it_never_takes_a_number_in_use(monkeypatch, number):
    """MUTATION: drop either list -> red."""
    sent = _account(monkeypatch, **number)
    with pytest.raises(SystemExit, match='already has another agent'):
        office.attach('pharmacy', LINE)
    assert sent == []


def test_it_never_takes_the_calling_line(monkeypatch):
    """Even with no agent on it, when it looks like a free number.
    MUTATION: drop the line, the callback, the unset check or the
    not-in-account check -> red."""
    sent = _account(monkeypatch, inbound_agents=None)
    with pytest.raises(SystemExit, match='that is the calling line'):
        office.attach('pharmacy', CALLING_LINE)
    monkeypatch.setenv('DELEGATED_CALLS_SERVICE_CALLBACK', LINE)
    with pytest.raises(SystemExit, match='that is the calling line'):
        office.attach('pharmacy', LINE)
    monkeypatch.delenv('DELEGATED_CALLS_SERVICE_CALLBACK')
    monkeypatch.setenv('RETELL_FROM_NUMBER', '+14125550199')
    with pytest.raises(SystemExit, match='RETELL_FROM_NUMBER is not in'):
        office.attach('pharmacy', LINE)
    monkeypatch.setenv('RETELL_FROM_NUMBER', ' ')
    with pytest.raises(SystemExit, match='RETELL_FROM_NUMBER is not set'):
        office.attach('pharmacy', LINE)
    assert sent == []


def test_it_reads_the_pages_the_real_api_sends(monkeypatch, capsys):
    """MUTATION: read another key than items, has_more or inbound_agents
    -> red."""
    pages = {
        '/v2/list-agents': (FIXTURES / 'list_agents.json').read_text(),
        '/v2/list-phone-numbers':
            (FIXTURES / 'list_phone_numbers.json').read_text(),
        '/get-agent/agent_fixture':
            (FIXTURES / 'get_agent.json').read_text(),
        '/get-retell-llm/llm_stored': '{"general_prompt": "SCENARIO=closed"}'}
    monkeypatch.setattr(office, 'api',
                        lambda method, path, body=None: json.loads(pages[path]))
    office.status()
    assert capsys.readouterr().out == (
        'pharmacy: scenario closed, has a number\ndoctor: not created\n')


def test_a_free_number_is_attached(monkeypatch):
    sent = _account(monkeypatch, inbound_agents=None)
    office.attach('pharmacy', LINE)
    assert [s[:2] for s in sent] == [('PATCH', '/update-phone-number/' + LINE)]
    assert sent[0][2]['inbound_agents'][0]['agent_id'] == 'agent_ours'
    with pytest.raises(SystemExit, match='not in this Retell account'):
        office.attach('pharmacy', '+14125550199')


def test_the_keys_received_are_the_callers_presses():
    """MUTATION: count tool calls too -> red."""
    assert office.keys_received({
        'call_status': 'ended', 'transcript_with_tool_calls': [
            {'role': 'agent', 'content': 'press 0'},
            {'role': 'dtmf', 'digit': '0'},
            {'role': 'tool_call_invocation', 'name': 'press_digit'},
            {'role': 'dtmf', 'digit': '#'}, {'role': 'dtmf', 'digit': 0},
            {'role': 'dtmf'}]}) == (6, ['0', '#', '0', '?'])


def test_no_call_found_says_how_many_were_read(monkeypatch):
    """MUTATION: drop the count -> red."""
    monkeypatch.setattr(office, 'find', lambda kind: {'agent_id': 'agent_ours'})
    monkeypatch.setattr(office, 'api', lambda *a: {'items': []})
    with pytest.raises(SystemExit, match='among the 0 calls read'):
        office.last('pharmacy')


@pytest.mark.parametrize('call,said', [
    ({'call_status': 'ended'}, 'not a count of zero'),
    ({'call_status': 'ended', 'transcript_with_tool_calls': {}},
     'not a count of zero'),
    ({'call_status': 'ended', 'transcript_with_tool_calls': ['x']},
     'not a count of zero'),
    ({'call_status': 'ongoing', 'transcript_with_tool_calls': []},
     'not a count of zero'),
    ({'call_status': 'ended', 'transcript_with_tool_calls': [
        {'role': 'agent', 'content': 'hi'}]},
     '1 turns read, 0 presses received: none')])
def test_no_transcript_is_not_reported_as_no_keys(
        monkeypatch, capsys, call, said):
    """MUTATION: read an absent transcript as empty, or drop the status, list
    or turn check -> red."""
    monkeypatch.setattr(office, 'find', lambda kind: {'agent_id': 'agent_ours'})
    monkeypatch.setattr(office, 'api', lambda method, path, body=None: (
        {'items': [{'agent_id': 'agent_ours', 'call_id': 'call_1'}]}
        if path == '/v3/list-calls' else call))
    office.last('pharmacy')
    out = capsys.readouterr().out
    assert said in out
    assert ('presses received' in out) is ('turns read' in said)


@pytest.mark.parametrize('has_more', [True, None])
def test_part_of_a_list_is_never_reported_as_all_of_it(
        monkeypatch, capsys, has_more):
    """MUTATION: drop the has_more check, or read either list without it
    -> red."""
    real_find = office.find
    sent = _account(monkeypatch, has_more=has_more)
    with pytest.raises(SystemExit, match='whole list'):
        office.status()
    with pytest.raises(SystemExit, match='whole list'):
        office.attach('pharmacy', LINE)
    assert sent == []
    assert capsys.readouterr().out == ''
    monkeypatch.setattr(office, 'api', lambda *a: {
        'items': [], 'has_more': has_more})
    with pytest.raises(SystemExit, match='whole list'):
        real_find('pharmacy')


def test_every_number_and_address_said_is_made_up():
    """MUTATION: put another fax number or street in OFFICES -> red."""
    said = json.dumps([office.OFFICES, office.SCENARIOS, office.NOTICE])
    rest = re.sub(r'555-555-01[0-9]{2}', '', said)
    assert set(re.findall(r'[0-9]{3,}', rest)) == {'911', '100', '200'}
    streets = re.findall(r'Address [0-9]+ (\w+)', said)
    assert streets == ['Example'] * len(office.OFFICES)
