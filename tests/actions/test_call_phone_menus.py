"""Phone menus on a delegated call (#1141): who may press keys, what the
person is told, and what is kept afterwards. No network, synthetic data."""
import json
import types

import pytest

from r6.actions.playbooks import load_all, parse_playbook
from r6.actions.playbooks.render import (CALL_RULES, MENU_NOTICE_EXCEPTION,
                                         MENU_RULE,
                                         SERVICE_CALL_RULES,
                                         allows_keypad,
                                         render_call_script)
from r6.actions.voice import CallEvent, keypad_flags, retell

NAME, CALLBACK = 'Sentinelle', '+14125550123'
END_AT_MENU = ('or a phone menu, say nothing about the person you are calling '
               'for. End the call.\n')


def _script(identifies):
    book = load_all()['office-info']
    if identifies == 'person':
        raw = {'id': 'office-info', 'version': 1, 'title': 'Ask',
               'callee_kinds': ['clinic'], 'slots': {}, 'commitments': [],
               'request_template': 'Could you tell me your hours?',
               'outcome': {'answer_given': {'type': 'bool'}}}
        book = parse_playbook(raw, 'office-info')
    assert book.identifies == identifies
    return render_call_script(
        book, contact_label='Elm Dental', callee_kind='clinic',
        facts={'preferred_name': NAME, 'callback_phone': CALLBACK},
        stated={'topic': 'hours'} if identifies == 'service' else {},
        service_name='Sample Service', service_callback='+14125550199')


# --- who may press keys ------------------------------------------------------

def test_only_the_call_that_names_no_one_may_use_a_menu():
    """MUTATION: rules = SERVICE_CALL_RULES on both branches -> red."""
    person, service = _script('person'), _script('service')
    assert NAME in person.first_message
    assert person.agent_prompt.startswith(CALL_RULES)
    assert MENU_RULE not in person.agent_prompt
    assert END_AT_MENU in person.agent_prompt
    assert service.agent_prompt.startswith(SERVICE_CALL_RULES)
    assert MENU_RULE in service.agent_prompt
    assert END_AT_MENU not in service.agent_prompt
    # A menu's answer is not a wrong party, which would end the call.
    step = 'A phone menu is not an answer: follow rule 2.'
    assert step in service.agent_prompt
    assert step not in person.agent_prompt
    for value in (NAME, '0123'):
        assert value not in service.first_message + service.agent_prompt


def test_the_two_rule_sets_differ_only_in_rules_two_and_six():
    """MUTATION: SERVICE_CALL_RULES = CALL_RULES -> red."""
    ours, theirs = CALL_RULES.split('\n'), SERVICE_CALL_RULES.split('\n')
    assert len(ours) == len(theirs)
    assert [a[:2] for a, b in zip(ours, theirs) if a != b] == [
        '2.', '6.']


def test_only_a_recorded_menu_notice_is_excepted_from_rule_six():
    """The rule itself stays whole on both calls, and only the call that may
    use a menu has the exception. MUTATION: put it in CALL_RULES, or replace
    the rule with it -> red."""
    rule = ('6. If anyone mentions an emergency or urgent symptoms, say the '
            'person will contact them directly, and end the call.')
    six = {name: [line for line in _script(name).agent_prompt.split('\n')
                  if line.startswith('6.')] for name in ('person', 'service')}
    assert six['person'] == [rule]
    assert six['service'] == [rule + MENU_NOTICE_EXCEPTION]
    for words in ('the recorded notice a phone menu plays to every caller',
                  'is not a mention of an emergency or urgent symptoms',
                  'If a person mentions an emergency, or you cannot tell '
                  'whether it is a recording, there is no exception.'):
        assert words in MENU_NOTICE_EXCEPTION


@pytest.mark.parametrize('words', [
    'use the keypad only to reach a person',
    'Never enter or say a name, number, date or code a menu asks for',
    'Never choose to pay, refill, enroll, book, cancel or change anything',
    'End the call after 10 key presses, or after 4 minutes',
    'say that you are an AI assistant, that this call is being recorded and '
    'transcribed and which service you are calling from',
])
def test_the_menu_rule_keeps_its_limits(words):
    """MUTATION: drop any one of these from MENU_RULE -> red."""
    assert words in MENU_RULE


@pytest.mark.parametrize('identifies,tools', [
    ('person', ['end_call']), ('service', ['end_call', 'press_digit'])])
def test_the_keypad_goes_only_to_a_prompt_with_the_menu_rule(
        identifies, tools):
    """MUTATION: append KEYPAD_TOOL whatever the prompt says -> red."""
    made = retell._tools(_script(identifies).agent_prompt)
    assert [t['type'] for t in made] == tools
    assert 0 <= retell.KEYPAD_TOOL['delay_ms'] <= 5000


def test_the_menu_rule_quoted_later_in_a_prompt_gives_no_keypad():
    """Nor do service rules from before the current ones. MUTATION:
    MENU_RULE in agent_prompt -> red."""
    assert allows_keypad(SERVICE_CALL_RULES)
    earlier = SERVICE_CALL_RULES.replace(MENU_NOTICE_EXCEPTION, '')
    assert earlier != SERVICE_CALL_RULES
    for prompt in (earlier, CALL_RULES + MENU_RULE, CALL_RULES + SERVICE_CALL_RULES,
                   None, ''):
        assert not allows_keypad(prompt)


def test_the_tools_sent_are_the_ones_chosen(monkeypatch):
    """MUTATION: 'general_tools': list(CALL_TOOLS) -> red."""
    sent = []

    def request(method, url, **kw):
        sent.append((url, kw.get('json')))
        body = ({'llm_id': 'llm_1'} if 'create-retell-llm' in url
                else {'call_id': 'call_1'})
        return types.SimpleNamespace(status_code=201, json=lambda: body)

    monkeypatch.setattr(retell, '_safe_request', request)
    script = _script('service')
    retell.RetellVoiceProvider().place_call(
        to_e164='+14125550177', first_message=script.first_message,
        agent_prompt=script.agent_prompt,
        voicemail_message=script.voicemail_message,
        outcome_schema={'fields': []}, max_duration_s=600, metadata={},
        idempotency_key='attempt-1')
    assert sent[0][1]['general_tools'] == [*retell.CALL_TOOLS,
                                           retell.KEYPAD_TOOL]


# --- what the person is told -------------------------------------------------

@pytest.mark.parametrize('identifies,shown', [
    ('person', False), ('service', True)])
def test_the_card_says_when_keys_may_be_pressed(app, identifies, shown):
    """MUTATION: 'menu_keys': True, or drop any sentence asserted here from
    the card -> red."""
    from flask import render_template
    from r6.actions.review import _call_card
    action = types.SimpleNamespace(expires_at=None, payload={
        'contact': {}, 'disclosures': [], 'commitments': [],
        'agent_prompt': _script(identifies).agent_prompt})
    with app.test_request_context():
        page = render_template('_call_plan_card.html', kind_label='Call',
                               call=_call_card(action))
    assert ('id="menu-keys"' in page) is shown
    assert ("told to keep listening past a menu's recorded" in page) is shown
    for told in ('and to end the call if a person mentions an emergency.',
                 'it is told to say again that it is an AI assistant and ask '
                 'whether this is the right business.'):
        assert (told in ' '.join(page.split())) is shown
    # The rule still backs this line on both. 'A person', not 'anyone': the
    # service call listens past a menu's recorded notice.
    assert 'Stay on if a person mentions an emergency.' in page
    # Both rule sets still back this line.
    assert ('Say anything about you to voicemail, a machine or a phone menu.'
            in page)


# --- what is kept ------------------------------------------------------------

def _press(arguments, **extra):
    return dict({'role': 'tool_call_invocation', 'tool_call_id': 't',
                 'type': 'press_digit', 'name': 'press_digit',
                 'arguments': arguments}, **extra)


def _digit(keys):
    return _press(json.dumps({'digit': keys}))


SAID = {'role': 'user', 'content': 'Press 2 for the front desk.'}
SPOKE = {'role': 'agent', 'content': 'One moment.'}


@pytest.mark.parametrize('turns,runs', [
    ([], ()),
    ([SAID, _digit('2'), SAID, _digit('0')], (('2',), ('0',))),
    # Single presses with nothing said between them are one stretch, and
    # the agent's own words do not split it.
    ([SAID, _digit('0'), _digit('4'), SPOKE, _digit('1')], (('0', '4', '1'),)),
    ([_digit('0412*#')], (('0412*#',),)),
    ([_press('{"digits": 7}')], (('7',),)),
    # Known by its name when the type is missing.
    ([_press('{"digit": "1"}', type=None)], (('1',),)),
    # Unreadable: said, never guessed.
    ([_press('not json')], ((None,),)), ([_press(None)], ((None,),)),
    ([_press('[1]')], ((None,),)), ([_press('{}')], ((None,),)),
    ([_press('{"digit": "1", "delay": "2"}')], ((None,),)),
    ([_press('{"digit": true}')], ((None,),)),
    # One press that cannot be read hides neither itself nor its neighbour.
    ([_digit('2'), _press('{}')], (('2', None),)),
    ([_press('{}')] * 3, ((None, None, None),)),
    # The other side's keypress and other tools are not ours.
    ([{'role': 'dtmf', 'digit': '5'}], ()),
    ([{'role': 'tool_call_invocation', 'type': 'end_call',
       'name': 'end_call', 'arguments': '{"digit": "5"}'}], ()),
    # No list, or not a list of turns: the provider did not say.
    ('absent', None), (None, None), ('x', None), ([5], None),
])
def test_the_keys_are_read_from_the_report(turns, runs):
    """MUTATION: return found[0] if found -> red."""
    call = {} if turns == 'absent' else {'transcript_with_tool_calls': turns}
    assert retell._key_runs(call) == runs


@pytest.mark.parametrize('runs,flags', [
    (None, {'keys_reported': False}),
    ((), dict(keys_reported=True, keys_pressed=0, long_key_run=False,
              keys_unread=False)),
    ((('2',), ('0',)), dict(keys_reported=True, keys_pressed=2, long_key_run=False,
                      keys_unread=False)),
    ((('12',),), dict(keys_reported=True, keys_pressed=2, long_key_run=False,
                   keys_unread=False)),
    ((('123',),), dict(keys_reported=True, keys_pressed=3, long_key_run=True,
                       keys_unread=False)),
    ((('1', '2', '3'),), dict(keys_reported=True, keys_pressed=3,
                              long_key_run=True, keys_unread=False)),
    (((None,), ('1',)), dict(keys_reported=True, keys_pressed=2,
                             long_key_run=False, keys_unread=True)),
    # Eight presses none of which can be read: still a long run.
    (((None,) * 8,), dict(keys_reported=True, keys_pressed=8,
                          long_key_run=True, keys_unread=True)),
    ((('2', None, None),), dict(keys_reported=True, keys_pressed=3,
                                long_key_run=True, keys_unread=True)),
])
def test_flags_count_keys_and_mark_a_long_run(runs, flags):
    """MUTATION: LONG_KEY_RUN = 4 -> red; count only the presses that were
    read -> red."""
    if runs is not None:
        flags = dict(flags, tool_calls_seen=5, tool_calls_unrecognised=4)
    assert keypad_flags(CallEvent('ref', 'act', True, 'human', key_runs=runs,
                                  tool_calls_seen=5,
                                  tool_calls_unrecognised=4)) == flags


END = {'role': 'tool_call_invocation', 'type': 'end_call', 'name': 'end_call',
       'arguments': '{}'}


@pytest.mark.parametrize('turns,seen,unrecognised', [
    ([], 0, 0), ([SAID, SPOKE], 0, 0),
    # One call each, told apart: the agent ending the call, and a press this
    # code does not know.
    ([END], 1, 0), ([{**END, 'type': None}], 1, 0),
    ([{**END, 'name': None}], 1, 0),
    # A press Retell logged under a name not known here is still a tool call.
    ([_press('{"digit": "1"}', type='dtmf_tone', name='tone')], 1, 1),
    ([_digit('1'), SAID, _digit('2'), END], 3, 0),
    ([_press('{}', type={}, name=None)], 1, 1),
    (None, 0, 0), ([5], 0, 0),
])
def test_no_keys_with_and_without_tool_calls_read_differently(
        turns, seen, unrecognised):
    """MUTATION: tool_calls_seen always 0, or counting only presses -> red;
    count end_call, or a known press, as unrecognised -> red."""
    call = {'call_id': 'call_1', 'transcript_with_tool_calls': turns}
    event = retell._event(call, terminal=True, over=False)
    assert event.tool_calls_seen == seen
    assert event.tool_calls_unrecognised == unrecognised


def test_the_record_and_audit_say_how_many_keys_never_which(app):
    """A report with a date of birth keyed in: the flags catch it, and the
    digits are stored nowhere. MUTATION: drop flags_json= -> red."""
    from models import db
    from r6.actions.call_records import CallRecord, record_terminal_event
    from r6.actions.models import ProposedAction
    from r6.models import AuditEventRecord
    keyed = '04121961'
    body = {'call': {
        'call_id': 'call_1', 'call_status': 'ended',
        'disconnection_reason': 'agent_hangup',
        'transcript_with_tool_calls': [SAID, _digit(keyed)]},
        'event': 'call_analyzed'}
    event = retell.RetellVoiceProvider().parse_event(json.dumps(body).encode())
    assert event.key_runs == ((keyed,),)
    action = ProposedAction(id='act-menu', tenant_id='tenant-menu',
                            kind='delegated-call', payload={},
                            status='executing')
    db.session.add(action)
    db.session.commit()
    record_terminal_event(action, event, 'retell')
    record = CallRecord.query.filter_by(action_id='act-menu').one()
    assert json.loads(record.flags_json) == {
        'keys_reported': True, 'tool_calls_seen': 1,
        'tool_calls_unrecognised': 0, 'keys_pressed': 8, 'long_key_run': True,
        'keys_unread': False, 'notice_unconfirmed': True}
    details = [a.detail for a in AuditEventRecord.query.filter_by(
        tenant_id='tenant-menu') if 'call ended' in (a.detail or '')]
    assert len(details) == 1
    assert 'keys_pressed=8; long_key_run=True' in details[0]
    stored = ''.join(str(getattr(record, c.name))
                     for c in CallRecord.__table__.columns)
    assert keyed not in stored + details[0]
