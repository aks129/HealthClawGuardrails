"""A call whose report does not show the recording notice after its last menu
is flagged for a person (#1282). Every report here is made up, in Retell's
documented shape: no real report of a key press has been read yet.

The mutation each test catches, run on a committed tree with
PYTHONDONTWRITEBYTECODE=1, each replacement asserted to apply once:
  a_report_that_shows_...: everything flagged; end_call or a tool's answer
    is a sign of a menu.
  a_call_that_may_have_been_passed_on_...: any number of replies will do; two
    sentences in a turn count as one reply. Also an_ordinary_call_...
  a_report_without_the_notice_...: a key press, menu words, "representative",
    letters not read, a turn with no words or a turn not known is no sign; the
    notice counts before anyone answers, or with no reply; half the notice, or
    part of a word, is enough; a press also named end_call is left out; full stops
    run words together.
  a_notice_said_with_any_negation_...: negation is ignored, or misses "no",
    "not", "never", "nothing", "isn't" and "won't", or "isnt".
  any_break_inside_...: each of the eight marks, one mutation for each.
  a_report_that_lists_no_tool_call_...: it is read all the same.
  a_call_not_known_to_have_reached_...: how the call ended is ignored.
  a_call_that_never_connected_...: it is flagged.
  a_record_with_no_readable_flag_...: missing reads as false; any false value
    reads as false.
  the_record_the_audit_row_...: not stored; not in the answer.
  the_sealed_opening_...: the opening line is reworded.
"""
import json
from datetime import timedelta

import pytest

from models import db
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.models import ProposedAction
from r6.actions.playbooks.render import DISCLOSURE, MENU_RULE
from r6.actions.voice import retell
from r6.actions.voice.menu_notice import _is_notice
from r6.models import AuditEventRecord
from tests.actions.test_call_outcome import _tenant_token
from tests.actions.test_delegated_call_rail import TENANT, _row


def _agent(words):
    return {'role': 'agent', 'content': words}


def _callee(words):
    return {'role': 'user', 'content': words}


def _tool(name, arguments='{}'):
    return {'role': 'tool_call_invocation', 'tool_call_id': 't', 'type': name,
            'name': name, 'arguments': arguments}


OPEN = _agent(DISCLOSURE + " I'm calling from Sample Service.")
AGAIN = _agent('Hello, I am an A.I. assistant, and this call is being '
               'recorded and transcribed. Is this Elm Dental?')
MENU = _callee('Press 1 for hours. Press 2 for the front desk.')
PRESS = _tool('press_digit', '{"digit": "2"}')
RESULT = {'role': 'tool_call_result', 'tool_call_id': 't', 'content': 'ok'}
PERSON = _callee('Front desk, this is Sam.')
ASK = _agent('What are your hours on Tuesday?')
END = _tool('end_call')
YES = _callee('Yes, it is.')
HOURS = _callee('Nine to five.')


def _event(turns, reason='agent_hangup', reached='human'):
    call = {'call_id': 'call_1', 'call_status': 'ended',
            'disconnection_reason': reason,
            'call_analysis': {'custom_analysis_data': {'reached': reached}}}
    if turns != 'absent':
        call['transcript_with_tool_calls'] = turns
    return retell.RetellVoiceProvider().parse_event(
        json.dumps({'event': 'call_analyzed', 'call': call}).encode())


def _flag(turns, reason='agent_hangup', reached='human'):
    """The stored flag for a made-up report."""
    action_id = _row(timedelta(minutes=1))
    record_terminal_event(db.session.get(ProposedAction, action_id),
                          _event(turns, reason, reached), 'retell')
    record = CallRecord.query.filter_by(action_id=action_id).one()
    return json.loads(record.flags_json)['notice_unconfirmed']


#: Every report here ends with the agent ending the call, so it shows that
#: Retell listed the tool calls.
SHOWN = [
    # No menu: a person, the notice, one reply.
    [PERSON, OPEN, HOURS], [PERSON, OPEN, HOURS, ASK],
    # One menu, and several, the notice said once a person comes on.
    [MENU, OPEN, PRESS, RESULT, PERSON, AGAIN, HOURS],
    [MENU, OPEN, PRESS, MENU, PRESS, RESULT, PERSON, AGAIN, HOURS],
    # A transfer repeats the menu, and the person is told after it.
    [MENU, PRESS, _callee('Transferring you now.'), MENU, PERSON, AGAIN,
     HOURS],
    # Passed on, and the second person is told too.
    [PERSON, OPEN, _callee('Kim would know.'), PERSON, AGAIN, HOURS],
    # A tool's answer is not a sign of a menu.
    [PERSON, OPEN, RESULT, HOURS],
    [PERSON, OPEN, HOURS, dict(END, type=None)],
]


@pytest.mark.parametrize('turns', SHOWN)
def test_a_report_that_shows_the_notice_reaching_them_is_not_flagged(
        app, turns):
    assert _flag(turns + [END]) is False


#: What someone says before the call is passed on. The first two are words
#: _MACHINE has; the rest are not, and only the rule catches them.
HANDOFFS = ['One moment, let me get her.', "I'll put you through to billing.",
            'Kim would know.', "She's right here.", 'Talk to my colleague.',
            'Billing does that, not us.', 'Sure.', 'Here you go', 'Yes.']


@pytest.mark.parametrize('words', HANDOFFS)
def test_a_call_that_may_have_been_passed_on_is_flagged(app, words):
    """With the second person's words in a turn of their own, after the agent
    says something, and joined on to the first person's."""
    assert _flag([PERSON, OPEN, _callee(words), PERSON, ASK, END]) is True
    assert _flag([PERSON, OPEN, _callee(words), ASK, HOURS, END]) is True
    joined = words.rstrip('.') + '. Hello, this is Kim'
    assert _flag([PERSON, OPEN, _callee(joined), END]) is True


def test_an_ordinary_call_is_flagged(app):
    """The cost: "yes, it is", then the answer, cannot be told from two
    people. A person reads the transcript."""
    assert _flag([PERSON, OPEN, YES, ASK, HOURS, END]) is True


@pytest.mark.parametrize('turns', [
    # The plain case: the notice before the key press only.
    [MENU, OPEN, PRESS, RESULT, PERSON, HOURS],
    # Several menus: said after the first, not after the last.
    [MENU, PRESS, PERSON, AGAIN, MENU, PRESS, HOURS],
    [PERSON, AGAIN, PRESS, HOURS],
    # The transfer repeats the menu, and only the menu is told.
    [MENU, PRESS, PERSON, AGAIN, MENU, HOURS],
    # Said before anyone answered, or with no reply to show who heard it.
    [MENU, PRESS, AGAIN, HOURS], [OPEN, HOURS], [PERSON, OPEN, ASK],
    # No key press, but a menu: its words, or what is said to one that only
    # takes speech.
    [MENU, OPEN, HOURS], [PERSON, OPEN, _callee('Press 1 for hours')],
    [PERSON, OPEN, _agent('Representative.'), HOURS],
    # A menu in words this does not read, or a turn with none.
    [PERSON, OPEN, _callee('Para espa\u00f1ol, uno')],
    [PERSON, OPEN, _callee('...')],
    [_callee('Thanks.Press 1 to go on.'), OPEN, HOURS],
    # Never said, or garbled, cut off, split or denied.
    [PERSON, ASK, HOURS],
    [PERSON, _agent('Hi, this is an AI assistant, and this call is bean '
                    'reported and trans.'), HOURS],
    [PERSON, _agent('Hi, this is an AI assistant.'), HOURS],
    [PERSON, _agent('This call is being recorded and transcribed.'), HOURS],
    [PERSON, _agent('This is an AI assistant, and this call'),
     _agent('is being recorded and transcribed.'), HOURS],
    [PERSON, _agent(OPEN['content'].replace('an AI', 'a human AI')), HOURS],
    # The other side saying it is not the agent saying it.
    [PERSON, _callee(DISCLOSURE), HOURS],
    # After the notice, something this code does not know.
    [PERSON, OPEN, _tool('tone_sender'), HOURS],
    [PERSON, OPEN, dict(END, type='press_digit'), HOURS],
    [PERSON, OPEN, dict(END, type={}, name=None), HOURS],
    [PERSON, OPEN, {'role': 'dtmf', 'digit': '5'}, HOURS],
    [PERSON, OPEN, {'role': 'user', 'content': None}, HOURS],
    [PERSON, OPEN, {'content': 'no role'}, HOURS],
])
def test_a_report_without_the_notice_in_time_is_flagged(app, turns):
    assert _flag(turns + [END]) is True


@pytest.mark.parametrize('words', [
    "I'm an AI assistant, and no part of this call is being recorded and "
    'transcribed.',
    'This is not an AI assistant. This call is being recorded and '
    'transcribed.',
    "This isn't an AI assistant. This call is being recorded and "
    'transcribed.',
    'I was never an AI assistant. This call is being recorded and '
    'transcribed.',
    "I'm an AI assistant. This call is being recorded and transcribed? It "
    'won\u2019t be.',
    "I'm an AI assistant. That this call is being recorded and transcribed "
    'isnt so.',
    "I'm an AI assistant. Nothing on this call is being recorded and "
    'transcribed.',
])
def test_a_notice_said_with_any_negation_does_not_count(app, words):
    assert _flag([PERSON, _agent(words), HOURS, END]) is True


@pytest.mark.parametrize('mark', ['.', '?', '!', ';', '\n', '\u2013',
                                  '\u2014', '\u2026'])
def test_any_break_inside_the_one_reply_is_flagged(app, mark):
    joined = _callee('Sure%s this is Kim' % mark)
    assert _flag([PERSON, OPEN, joined, END]) is True


@pytest.mark.parametrize('turns', SHOWN[:2])
def test_a_report_that_lists_no_tool_call_is_flagged(app, turns):
    """It cannot show whether keys were pressed."""
    assert _flag(turns, 'user_hangup') is True


@pytest.mark.parametrize('reason,reached', [
    ('agent_hangup', 'ivr'), ('agent_hangup', None), ('user_hangup', 'x'),
    ('voicemail_reached', 'human'), ('ivr_reached', 'human'),
    ('max_duration_reached', 'human'), ('error_unknown', 'human')])
def test_a_call_not_known_to_have_reached_a_person_is_flagged(app, reason,
                                                              reached):
    assert _flag(SHOWN[0] + [END], reason, reached) is True


@pytest.mark.parametrize('turns', ['absent', None, 'x', [], [5],
                                   SHOWN[0] + [END, 5]])
def test_a_report_that_cannot_be_read_is_flagged(app, turns):
    assert _flag(turns) is True


def test_a_call_that_never_connected_is_not_flagged(app):
    """No one was there to hear it."""
    assert _flag([], 'dial_no_answer') is False


def test_the_record_the_audit_row_and_the_answer_all_show_the_flag(client):
    action_id = _row(timedelta(minutes=1))
    event = _event([MENU, OPEN, PRESS, PERSON, ASK])
    record_terminal_event(db.session.get(ProposedAction, action_id), event,
                          'retell')
    [row] = AuditEventRecord.query.filter_by(resource_id=action_id).all()
    assert row.detail.endswith('; notice_unconfirmed=True')
    record = CallRecord.query.filter_by(action_id=action_id).one()
    # Only the flag is kept: the steps it was read from are not.
    assert 'Front desk' not in row.detail + record.flags_json
    assert _answer(client, action_id)['notice_unconfirmed'] is True


def _answer(client, action_id):
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 200
    return resp.get_json()


@pytest.mark.parametrize('flags,shown', [
    ('{"notice_unconfirmed": false}', False),
    ('{"notice_unconfirmed": true}', True),
    # From before the flag, or not what this code writes.
    ('{"keys_reported": false}', True), ('{}', True), ('[]', True),
    ('not json', True), ('{"notice_unconfirmed": 0}', True),
])
def test_a_record_with_no_readable_flag_is_shown_as_flagged(client, flags,
                                                            shown):
    action_id = _row(timedelta(minutes=1))
    db.session.add(CallRecord(action_id=action_id, tenant_id=TENANT,
                              provider='retell', disposition='human',
                              flags_json=flags))
    db.session.commit()
    assert _answer(client, action_id)['notice_unconfirmed'] is shown


def test_the_sealed_opening_is_the_notice():
    """The words looked for are the ones the call is given to say."""
    assert _is_notice(DISCLOSURE)
    for words in ('you are an AI assistant',
                  'this call is being recorded and transcribed',
                  '"representative"'):
        assert words in MENU_RULE
