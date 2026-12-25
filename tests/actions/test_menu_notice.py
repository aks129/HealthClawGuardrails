"""A call whose report does not show the recording notice after its last menu
is flagged for a person (#1282). Every report here is made up, in Retell's
documented shape: no real report of a key press has been read yet.

The mutation each test catches, run on a committed tree with
PYTHONDONTWRITEBYTECODE=1, each replacement asserted to apply once:
  a key press is no sign of a menu        -> ..._a_report_without_the_notice_...
  the notice counts before anyone answers -> ..._a_report_without_the_notice_...
  menu words are no sign of a menu        -> ..._a_report_without_the_notice_...
  "representative" is no sign of a menu   -> ..._a_report_without_the_notice_...
  words not read are taken for a person's -> ..._a_report_without_the_notice_...
  half the notice is enough               -> ..._a_report_without_the_notice_...
  a denial is a notice                    -> ..._a_report_without_the_notice_...
  a turn not known is left out            -> ..._a_report_without_the_notice_...
  a report with no steps is not flagged   -> ..._a_report_that_cannot_be_read_...
  everything is flagged                   -> ..._a_report_with_the_notice_...
  a press also named end_call is left out -> ..._a_report_without_the_notice_...
  full stops run words together           -> ..._a_report_without_the_notice_...
  a denied flag is any false value        -> ..._a_record_with_no_readable_flag_...
  the answer leaves the flag out          -> ..._the_record_the_audit_row_and_...
  a tool's answer is a sign of a menu     -> ..._a_report_with_the_notice_...
  ending the call is a sign of a menu     -> ..._a_report_with_the_notice_...
  the flag is not stored                  -> ..._the_record_the_audit_row_and_...
  a call that never connected is flagged  -> ..._a_call_that_never_connected_...
  a missing flag reads as false           -> ..._a_record_with_no_readable_flag_...
  the opening line is reworded            -> ..._the_sealed_opening_is_the_notice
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


def _event(turns, reason='agent_hangup', call_id='call_1'):
    call = {'call_id': call_id, 'call_status': 'ended',
            'disconnection_reason': reason}
    if turns != 'absent':
        call['transcript_with_tool_calls'] = turns
    return retell.RetellVoiceProvider().parse_event(
        json.dumps({'event': 'call_analyzed', 'call': call}).encode())


def _flag(turns, reason='agent_hangup'):
    """The stored flag for a made-up report."""
    action_id = _row(timedelta(minutes=1))
    record_terminal_event(db.session.get(ProposedAction, action_id),
                          _event(turns, reason), 'retell')
    record = CallRecord.query.filter_by(action_id=action_id).one()
    return json.loads(record.flags_json)['notice_unconfirmed']


@pytest.mark.parametrize('turns', [
    # One menu, and several, the notice said once a person comes on.
    [MENU, OPEN, PRESS, RESULT, PERSON, AGAIN, ASK, END],
    [MENU, OPEN, PRESS, MENU, PRESS, RESULT, PERSON, AGAIN, ASK, END],
    # A transfer repeats the menu, and the person is told after it.
    [MENU, PRESS, _callee('Transferring you now.'), MENU, PERSON, AGAIN],
    # No key press and no menu: the opening line was the person's to hear.
    [PERSON, OPEN, ASK, END], [OPEN, PERSON, ASK],
    [PERSON, OPEN, dict(END, type=None)],
    # A tool's answer is not a sign of a menu.
    [PERSON, OPEN, RESULT, ASK],
])
def test_a_report_with_the_notice_in_time_is_not_flagged(app, turns):
    assert _flag(turns) is False


@pytest.mark.parametrize('turns', [
    # The plain case: the notice before the key press only.
    [MENU, OPEN, PRESS, RESULT, PERSON, ASK, END],
    # Several menus: said after the first, not after the last.
    [MENU, PRESS, PERSON, AGAIN, MENU, PRESS, PERSON, ASK],
    [PERSON, AGAIN, PRESS, PERSON, ASK],
    # The transfer repeats the menu, and only the menu is told.
    [MENU, PRESS, PERSON, AGAIN, MENU, PERSON, ASK],
    # Said after the last key press, but before anyone answered.
    [MENU, PRESS, AGAIN, PERSON, ASK],
    # Put through to someone else after the notice.
    [PERSON, OPEN, _callee("Hold on, I'll transfer you."), PERSON, ASK],
    # No key press, but a menu: its words, or what is said to one that only
    # takes speech.
    [MENU, OPEN, PERSON, ASK],
    [_callee('How may I help?'), OPEN, _agent('Representative.'), PERSON, ASK],
    # A menu in words this does not read, or a turn with none.
    [_callee('Para espa\u00f1ol, uno.'), OPEN, ASK],
    [_callee('...'), OPEN, ASK],
    # Never said, or garbled, cut off, split or denied.
    [PERSON, ASK], [],
    [PERSON, _agent('Hi, this is an AI assistant, and this call is bean '
                    'reported and trans.')],
    [PERSON, _agent('Hi, this is an AI assistant.'), ASK],
    [PERSON, _agent('This call is being recorded and transcribed.'), ASK],
    [PERSON, _agent('This is an AI assistant, and this call'), PERSON,
     _agent('is being recorded and transcribed.')],
    [PERSON, _agent('This is not an AI assistant. This call is being '
                    'recorded and transcribed.')],
    # The other side saying it is not the agent saying it.
    [_callee(OPEN['content']), ASK],
    # After the notice, something this code does not know.
    [PERSON, OPEN, _tool('tone_sender'), ASK],
    [PERSON, OPEN, dict(END, type='press_digit'), ASK],
    [PERSON, OPEN, dict(END, type={}, name=None), ASK],
    [PERSON, OPEN, _callee('Thanks.Press 1 to go on.'), PERSON, ASK],
    [PERSON, OPEN, {'role': 'dtmf', 'digit': '5'}, ASK],
    [PERSON, OPEN, {'role': 'user', 'content': None}, ASK],
    [PERSON, OPEN, {'content': 'no role'}, ASK],
])
def test_a_report_without_the_notice_in_time_is_flagged(app, turns):
    assert _flag(turns) is True


@pytest.mark.parametrize('turns', ['absent', None, 'x', [5], [OPEN, 5]])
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
