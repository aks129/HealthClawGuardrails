"""The outcome read of a delegated call.

Each record is written by the signed webhook (tests/actions/
test_voice_webhook.py), through the fake adapter.

A summary of the mutations each test must catch (run with
PYTHONDONTWRITEBYTECODE=1); the PR's mutation table is the full record:
  include extracted values in the answer -> ..._outcome_carries_no_callee_string
  let an agent-turn quote count          -> ..._outcome_carries_no_callee_string
  drop the audit                         -> ..._outcome_carries_no_callee_string
  drop the bool answer-word check        -> ..._bool_quote_must_carry_the_value
  accept a negation as a no              -> ..._bool_quote_must_carry_the_value
  count a turn with a word not plain     -> ..._bool_quote_must_carry_the_value
  drop each clause of _stated, one by one -> ..._datetime_quote_must_carry_the_value
  add a word that refuses to _PLAIN      -> ..._datetime_quote_must_carry_the_value
  drop a character that is not read      -> ..._character_that_is_not_read_...
  convert a number in the text with int  -> ..._number_too_long_to_convert_...
  check the quote only, or the turn only -> ..._datetime_quote_must_carry_the_value
  leave astimezone outside the try       -> ..._value_no_zone_can_hold_is_not_quoted
  catch ValueError only                  -> ..._value_no_zone_can_hold_is_not_quoted
  drop OSError from the zone lookup      -> ..._zone_file_that_cannot_be_opened_...
  skip the callee-zone conversion        -> ..._aware_value_is_read_in_the_callee_zone
  drop the kind filter                   -> ..._another_kind_has_no_outcome
  drop the action's tenant filter        -> ..._record_moved_to_the_reader_is_not_read
  drop the record's tenant filter        -> ..._record_of_another_tenant_is_not_read
  drop the grant                         -> ..._outcome_needs_a_tenant_token
  drop the caveat                        -> ..._answer_has_exactly_these_keys
  read stored JSON without checking it   -> ..._unreadable_stored_record_fails_closed
  evaluate a record with no callee words -> ..._no_callee_speech_is_not_evaluated
  evaluate a call with no readable turn  -> ..._no_readable_callee_speech_is_...
  count a turn with "?" in it            -> ..._bool_quote_must_carry_the_value
  count a turn with "!" in it            -> ..._bool_quote_must_carry_the_value
  let a plain word stand by a no         -> ..._bool_quote_must_carry_the_value
  count a turn of punctuation as speech  -> ..._no_callee_speech_is_not_evaluated
  evaluate with no value extracted       -> ..._no_values_extracted_is_not_evaluated
  count an enum value as extracted       -> ..._no_values_extracted_is_not_evaluated
  count a value with no quote as checkable -> ..._no_values_extracted_is_...
  leave not_quoted out of the caveat     -> ..._answer_has_exactly_these_keys
  leave the other yes words out of the caveat -> ..._answer_has_exactly_these_keys
  call any unreadable turn no_readable_callee_speech -> ..._bool_quote_must_carry_the_value
  evaluate only a call that quoted a field -> ..._bool_quote_must_carry_the_value
  serve call text from another route     -> ..._only_these_modules_touch_the_call_text
  evaluate despite a playbook mismatch   -> ..._outcome_says_which_case_applies
  report no fields as evaluated          -> ..._outcome_says_which_case_applies
  type only the playbook's own fields    -> ..._engine_fields_are_typed_by_the_one_owner
  audit the 404 miss                     -> ..._a_miss_is_unaudited_and_names_nothing
  echo the action id in the 404          -> ..._a_miss_is_unaudited_and_names_nothing
  drop each clause of _urgent_care_possible
    or _agent_was_answered               -> ..._possible_urgent_care_advice_...
"""
import json
from datetime import timedelta

import pytest

from models import db
from r6.actions import call_outcome
from r6.actions.call_records import CallRecord
from r6.actions.models import ProposedAction
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token
from tests.actions.test_delegated_call_rail import (SENTINEL, TENANT,
                                                    _close_tenant, _row)
from tests.actions.test_voice_webhook import _details, _post, _provider


@pytest.fixture
def fake(monkeypatch):
    return _provider(monkeypatch)


def _recorded(client, fake, extracted, turns, disposition='human'):
    action_id = _row(age=timedelta(minutes=1))
    raw = json.dumps({'provider_ref': 'fake_ref_1', 'action_id': action_id,
                      'tenant_id': TENANT,
                      'terminal': True, 'disposition': disposition,
                      'turns': turns, 'extracted': extracted}).encode()
    assert _post(client, fake, raw).status_code == 200
    return action_id


def _tenant_token():
    return {'X-Tenant-Id': TENANT,
            'X-Step-Up-Token': generate_step_up_token(TENANT)}


def test_outcome_carries_no_callee_string(client, fake):
    action_id = _recorded(client, fake, extracted={
        'answer_given': True, 'answer_given_quote': 'yes we are open',
        'answer_time': '2026-12-15T15:00:00',
        'answer_time_quote': 'Tuesday at 3pm',
        'business_confirmed': True,
        'business_confirmed_quote': 'yes, it is',   # the agent said it
        'reached': SENTINEL, 'reached_quote': SENTINEL,
        'notes': SENTINEL, SENTINEL: True,
    }, turns=[['agent', 'Hi, this is an AI assistant calling the clinic.'],
              ['agent', 'Yes, it is.'],
              ['callee', 'Yes, we are open.'],
              ['callee', 'Come by Tuesday at 3pm.'],
              # Its own turn: "two" in it is a number no time accounts for.
              ['callee', SENTINEL]])
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 200
    assert SENTINEL not in resp.get_data(as_text=True)
    body = resp.get_json()
    assert body['disposition'] == 'human'
    assert body['quoted'] == {'answer_given': True,
                                 'answer_time': '2026-12-15T15:00:00'}
    assert set(body['not_quoted']) == {
        'business_confirmed', 'reached', 'callee_advised_urgent_care',
        'follow_up'}
    assert any(d == 'call outcome read' for d in _details())


def _outcome(client, fake, extracted, callee):
    action_id = _recorded(client, fake, extracted=extracted,
                          turns=[['callee', text] for text in callee])
    return client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()


@pytest.mark.parametrize('value,quote,turn,quoted', [
    (True, 'yes', 'Yes, we are open.', True),
    (False, 'no', 'No.', True),
    (True, 'we', 'No, we are open.', False),           # no polarity
    (True, 'we', 'We are open.', False),               # no polarity
    (True, 'we are open', 'Yes, we are open.', False),  # turn only
    (True, 'no', 'No.', False),                        # contradicts
    (True, 'yes', 'Yes. Actually no, we are closed.', False),  # both said
    (False, 'nope', 'Nope.', True),
    (False, 'nah', 'Nah, sorry.', False),    # any word beside a no refuses it
    # A negation is not an answer: "don't know" and "can't say" say neither.
    (False, "don't know", "I don't know if we can advise that.", False),
    (False, "can't say", "I can't say, you would need to ask.", False),
    (False, 'not', 'We are not sure.', False),
    (False, 'not', 'We are not open.', False),
    (False, 'not', 'Not.', False),                 # a negation alone
    # A negation or a no anywhere in the turn: no yes is carried. None is a
    # plain word, so the allow-list refuses the turn.
    (True, 'yes', "Yes. We can't.", False),
    (True, 'yes', 'Yes. We cant.', False),             # no apostrophe
    (True, 'yes', 'Yes. We arent.', False),
    (True, 'yes', 'Yes. No.', False),
    (False, 'no', 'No. Yes.', False),
    # A character that is not read could turn the answer round. Each call
    # has a second, readable turn: the unreadable turn is set aside, so no
    # turn left holds the quote, and the field is not quoted while the call
    # is evaluated (not no_readable_callee_speech). The quote row after
    # them has one turn and an unreadable quote: no_values_extracted.
    (True, 'yes', ['Yes. \u041d\u0435\u0442.', 'Thank you.'], False),
    (True, 'yes', ['Yes \U0001f44e', 'Thank you.'], False),
    (True, 'yes \U0001f44e', 'Yes, we are open.', False),
    (True, 'yes', 'Yes \u2014 we\u2019re open\u2026', True),   # typeset
    # The whole turn holds only plain words, with no "?" or "!" anywhere.
    (True, 'yes', 'Yes. We are open.', True),
    (False, 'no', 'No. Problem is, we are closed.', False),
    (False, 'no', 'No problem, this is the clinic.', False),
    (False, 'no problem', 'No problem, this is the clinic.', False),
    (False, 'no', 'No idea, let me check.', False),
    (False, 'no', 'No worries, go ahead.', False),
    (False, 'no', 'No problem. No.', False),
    (True, 'yes', 'Yes, no idea though.', False),      # a no beside a yes
    (True, 'yes', 'Yes?', False),
    (False, 'no', 'No?', False),
    (True, 'yes?', 'Yes? Who is this?', False),
    (True, 'yes', 'Yes, who is calling?', False),
    (True, 'yes', 'Yes, sorry, wrong number.', False),
    (True, 'yes', 'Yes? Yes, we are open.', False),
    (True, 'yes', 'Yes. We are closed.', False),
    # A question or an exclamation that ends after a full stop or ellipsis.
    (True, 'yes', 'Yes\u2026?', False),
    (True, 'yes', 'Yes...?', False),
    (True, 'yes', 'Yes!?', False),
    (True, 'yes', 'Yes. Who is calling?', False),
    (True, 'yes', 'Yes. Sorry, wrong number.', False),
    # A no stands alone: any other word beside it refuses it, since plain
    # words can affirm together.
    (False, 'no', 'No, no.', True),
    (False, 'no', 'No, that works.', False),
    (False, 'no', "No, that's fine.", False),
    (False, 'no', 'No, sure, we can do that.', False),
    (False, 'no', 'No, we can do that.', False),
    (False, 'no', 'No, we are open.', False),
    (False, 'no', 'No, it is available.', False),
    # Known limits, pinned: real no's refused, since a word stands beside.
    (False, 'no', 'No, we are closed.', False),
    (False, 'nope', 'Nope, not today.', False),
    (False, 'no', 'No, I am sorry.', False),
    # Known limit, pinned: plain words that hedge together.
    (True, 'yes', "Yes, we'll see.", True),
    # Known limits, pinned: common confirmations refused, since one word in
    # the turn is not plain, or it holds "!".
    (True, 'yes', 'Yes, this is the clinic.', False),
    (True, 'yes', 'Yes. This is the clinic.', False),
    (True, 'yes', 'Yes! We are open.', False),
    (True, 'yes', 'Yes, we are open. Come by Tuesday at 3 pm.', False),
    (True, 'yes', 'Yes, we are open today.', False),
    (False, 'no', 'No, we are closed today.', False),
    (True, 'yeah', "Yeah, that's right.", False),
])
def test_bool_quote_must_carry_the_value(client, fake, value, quote, turn,
                                         quoted):
    turns = turn if isinstance(turn, list) else [turn]
    body = _outcome(client, fake, {'answer_given': value,
                                   'answer_given_quote': quote}, turns)
    # Every row with a readable quote reaches the comparison, so none passes
    # by examining nothing. The one unreadable-quote row is named here, not
    # worked out with the code under test.
    assert body['evaluation'] == ('no_values_extracted'
                                  if quote == 'yes \U0001f44e'
                                  else 'evaluated')
    assert ('answer_given' in body['quoted']) is quoted
    if quoted:
        assert body['quoted']['answer_given'] is value


def test_engine_fields_are_typed_by_the_one_owner(client, fake):
    """The engine's own fields take their types from the playbook module's
    outcome_schema, as the playbook's do: business_confirmed is a bool and
    can be quoted; reached is an enum and never is."""
    body = _outcome(client, fake, {
        'business_confirmed': True, 'business_confirmed_quote': 'yes',
        'reached': 'human', 'reached_quote': 'yes'},
        ['Yes, it is.'])
    assert body['quoted'] == {'business_confirmed': True}
    assert 'reached' in body['not_quoted']


PM = '2026-12-15T15:00:00'
AM = '2026-12-15T03:00:00'
T10 = '2026-12-15T10:00:00'
T11 = '2026-12-15T11:00:00'
T12 = '2026-12-15T12:00:00'
M15 = '2026-12-15T15:15:00'
T3 = '2026-12-03T15:00:00'
PM9 = '2026-12-15T21:00:00'
MAY4 = '2027-05-04T15:00:00'   # a Tuesday


DATETIME_ROWS = [
    (PM, 'Tuesday at 3pm', True),
    (PM, 'Tuesday at 3 p.m.', True),
    (PM, 'Tuesday at 3 in the afternoon', True),
    (PM, 'Tuesday at 15:00', True),             # 24-hour, unambiguous
    (PM, 'the 15th at 3:00 pm', True),
    (AM, 'Tuesday at 3am', True),
    (AM, 'Tuesday at 3 in the morning', True),
    (PM, 'Tuesday at 3', False),                # am or pm unsaid
    (AM, 'Tuesday at 3', False),
    (PM, 'Tuesday at 3am', False),              # the other half of the day
    (AM, 'Tuesday at 3pm', False),
    (PM, 'the 15th at 3:00', False),
    (PM, 'come by at three', False),      # no number the value can be read in
    (PM, 'Wednesday at 3pm', False),      # another day
    (PM, 'Tuesday at 4pm', False),        # another hour
    (PM, 'at 3pm', False),                # no day at all
    # 10, 11 and 12 are 12-hour forms too: they need am or pm.
    (T10, 'Tuesday at 10 am', True),
    (T10, 'Tuesday at 10 pm', False),
    (T10, 'Tuesday at 10', False),
    (T11, 'Tuesday at 11 am', True),
    (T11, 'Tuesday at 11 pm', False),
    (T11, 'Tuesday at 11', False),
    (T12, 'Tuesday at 12 noon', True),
    (T12, 'Tuesday at 12 pm', True),
    (T12, 'Tuesday at 12 am', False),
    (T12, 'Tuesday at 12', False),
    # One number is the minute or the day, never both.
    (M15, 'the 15th at 3:15 pm', True),
    (M15, 'Tuesday at 15:15', True),
    (M15, '3:15 pm', False),
    (M15, 'at 15:15', False),
    # On the hour, a quote that names another minute does not state it.
    (PM, 'Tuesday at 3:00 pm', True),
    (PM, 'Tuesday at 3:30 pm', False),
    (PM, 'Tuesday at 15:30', False),
    # A quote that names two different times states neither.
    (PM, 'Tuesday at 3 pm, actually 4 pm', False),
    (PM, 'Tuesday at 4 pm, no, 3 pm', False),
    (PM, 'Tuesday at 3:00, sorry, 3:30 pm', False),
    (AM, 'Tuesday at 3 am, I mean 4 am', False),
    (PM, 'Tuesday at 3 pm, yes, 3 pm', True),
    (AM, 'Tuesday at 3:15 am', False),          # 3:15 is not 3:00
    (M15, 'Tuesday at 3:20 pm', False),         # 3:20 is not 3:15
    (PM, 'Tuesday at 4 in the afternoon', False),
    # A number is the day only as an ordinal or after its month.
    (PM, '3 pm, we have 15 people', False),
    (T3, '3 pm, 3 pm', False),
    (T3, 'the 3rd at 3 pm', True),
    (PM, 'December 15 at 3 pm', True),
    (PM, 'December 16 at 3 pm', False),
    (PM, 'Tuesday, we have 15 people', False),  # no minute: not 15:00
    (PM, 'Tuesday the 15th', False),            # the day twice, no hour
    # "I am" names no half of the day.
    (AM, 'I am free Tuesday at 3', False),
    (PM, 'I am free Tuesday at 3 pm', True),
    (PM, 'we have 3 people Tuesday afternoon', False),
    # Known limit, pinned: without "people" every word is plain, so the 3
    # reads as the hour, though it may be a count.
    (PM, 'We have 3 on Tuesday afternoon', True),
    # The half of the day is said beside the hour, not somewhere else.
    (PM, 'Tuesday afternoon at 3', True),
    (PM, '3 on Tuesday afternoon', True),
    (PM, "Tuesday at 3 o'clock in the afternoon", True),
    (AM, 'Good morning, Tuesday at 3', False),
    (AM, 'Am I free, Tuesday at 3', False),
    (AM, 'am I free, Tuesday at 3', False),
    (AM, 'Tuesday at 3, am I free', False),
    # "am" right beside the hour, so only the "I am" and "am I" rule refuses
    # these. In the rows above a comma or a weekday stands between.
    (AM, 'I am in at 3 on Tuesday', False),
    (AM, "Tuesday at 3 o'clock am I free", False),
    # Right after a number, "am" is the half of the day by design.
    (AM, 'Tuesday at 3 am I free', True),
    (AM, 'We are open in the morning. Tuesday at 3', False),
    (PM, 'Good afternoon, 3 on Tuesday', False),
    (AM, 'Good morning, Tuesday at 3 am', True),
    # No one says the seconds, so a value that has them is not stated.
    ('2026-12-15T15:00:45', 'Tuesday at 3 pm', False),
    ('2026-12-15T15:00:00.5', 'Tuesday at 3 pm', False),
    # A time that is turned down, or is not the time meant.
    (PM, "We can't do Tuesday at 3 pm", False),
    (PM, 'We cannot do Tuesday at 3 pm', False),
    (PM, 'no openings Tuesday at 3 pm', False),
    (PM, 'not Tuesday at 3 pm, Wednesday at 4 pm', False),
    (PM, 'anything but Tuesday at 3 pm', False),
    (PM, "Tuesday at 3 pm won't work", False),
    (PM, 'Tuesday at 3 pm is taken', False),
    (PM, 'Tuesday at 3 pm is gone', False),
    (PM, 'Tuesday at 3 pm went to somebody else', False),
    (PM, 'We are full Tuesday at 3 pm', False),
    (PM, 'The doctor is off Tuesday at 3 pm', False),
    (PM, 'Tuesday, January 15 at 3 pm', False),
    (PM, 'next Tuesday at 3 pm', False),
    (PM, 'I have work Tuesday at 3 pm', False),
    (PM, 'I have an appointment Tuesday at 3 pm', False),
    (PM, 'We can do Tuesday at 3 pm', True),
    # Known limit, pinned: each word is plain alone, and together they hedge.
    (PM, "Tuesday at 3 pm, we'll see", True),
    (PM, 'Yes, we have an opening Tuesday the 15th at 3 pm', True),
    (PM, 'Can you do Tuesday at 3 pm?', False),
    # Known limits, pinned: a question with no question mark, and a half of
    # the day from a next sentence with no full stop before it.
    (PM, 'Can you do Tuesday at 3 pm', True),
    (AM, 'Tuesday at 3 in the morning we are open', True),
    # Known limit, pinned: the week, the month and the year are not compared.
    ('2026-12-22T15:00:00', 'Tuesday at 3 pm', True),
    ('2026-10-15T15:00:00', 'the 15th at 3 pm', True),
    # A half of the day in the next sentence or clause is not this hour's.
    (AM, 'Tuesday at 3. In the morning we are open', False),
    (AM, 'Tuesday at 3.In the morning we are open', False),
    (AM, 'Tuesday at 3, in the morning we are open', False),
    (PM, 'Tuesday afternoon, at 3', True),
    (PM, '3 p. m. on Tuesday', True),
    (PM, 'Tuesday at 3 pm, 3 a. m.', False),
    # A minute belongs to its hour only with no break between them.
    (M15, 'Tuesday at 3.15 pm', True),
    (M15, 'Tuesday at 3. 15 pm', False),
    (M15, 'Tuesday at 3, 15 pm', False),
    # "May" is a month only beside its day.
    (MAY4, 'Tuesday, May 4 at 3 pm', True),
    (MAY4, 'the 4th of May at 3 pm', True),
    (MAY4, 'We may have Tuesday at 3 pm', False),
    (MAY4, 'The 4th may be free at 3 pm', False),
    # Known limits, pinned: these are refused though the callee agrees.
    (PM, 'No, Tuesday at 3 pm works', False),
    (PM, 'Tuesday at three p.m.', False),
    (PM, 'Tuesday at 3 pm with Dr. Smith', False),
    # Each of these holds plain words only, so the number, month or half of
    # the day is all that can refuse it.
    (PM, 'Tuesday at 3 pm, 4 pm', False),
    (PM, 'Tuesday at 15', False),
    (PM, 'Tuesday at 3 pm, 3 a.m.', False),
    (PM, 'Tuesday at 3 pm, noon', False),
    (PM, 'Tuesday at 3 pm, the 16th', False),
    (PM, 'Tuesday in January at 3 pm', False),
    # The turn, not only the quote: an extractor that quotes the first half
    # of a correction does not get it quoted.
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, actually 4 pm.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm. Sorry, 3:30 pm.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, no wait, Wednesday.'),
    (PM, '3 pm on the 15th', False, 'Wednesday, 3 pm on the 15th.'),
    (PM, 'Tuesday at 3 pm', True, 'Yes, Tuesday at 3 pm works, see you.'),
    # Any number or half of the day the value does not account for.
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, actually 4.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, actually four.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, actually noon.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, sorry, 3 in the morning.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, sorry, 3 a.m.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, no wait, the 3rd.'),
    (PM9, 'Tuesday at 9 pm', False, 'Tuesday at 9 pm, sorry, 9 am.'),
    (PM, 'the 15th at 3 pm', False, 'the 15th at 3 pm, no wait, the 16th.'),
    (M15, 'Tuesday at 3:15 pm', False, 'Tuesday at 3:15 pm, no, 3 pm.'),
    (M15, 'Tuesday afternoon at 3', False, 'Tuesday afternoon at 3:15.'),
    (PM, 'Tuesday the 15', False, 'Tuesday the 15th.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm. No, tomorrow.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm. Sorry, tomorrow.'),
    (PM, 'Tuesday at 3 pm', False, "We can't do Tuesday at 3 pm."),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, sorry, 3 am I mean.'),
    (PM, 'Tuesday at 3 pm', True, 'Good morning. Tuesday at 3 pm.'),
    # The time of a turn whose yes is refused can still be quoted.
    (PM, 'Tuesday at 3 pm', True, 'Yes, we are open. Come by Tuesday at 3 pm.'),
]


@pytest.mark.parametrize('value,quote,quoted,turn', [
    row if len(row) == 4 else row + (None,) for row in DATETIME_ROWS])
def test_datetime_quote_must_carry_the_value(client, fake, value, quote,
                                             quoted, turn):
    """turn None wraps the quote in words that state no time or day."""
    if turn is None:
        turn = 'Sure, ' + quote + ', see you then.'
    body = _outcome(client, fake, {'answer_time': value,
                                   'answer_time_quote': quote}, [turn])
    assert ('answer_time' in body['quoted']) is quoted
    assert body['evaluation'] == 'evaluated'


@pytest.mark.parametrize('said', [
    ' \u041d\u0435\u0442, \u0437\u0430\u043d\u044f\u0442\u043e.',   # "No, it is taken."
    ' \u4e0d\u884c',                # "won't do"
    ' \U0001f645', ' \u274c',       # an emoji, a cross
    ' \uff13', ' \u00bd', ' \u00b2',   # full-width 3, a half, superscript 2
    ' e\u0301', '\u0336',           # combining accent, strike-through
    '\u200b', '\u202e', '\x00',     # characters with no shape of their own
    ' / 4 pm', ' +1', ' ~', ' *', ' = [no]',
])
def test_a_character_that_is_not_read_leaves_a_time_not_quoted(client, fake,
                                                               said):
    """Dropping it would leave "Tuesday at 3 pm" and nothing else, which
    the first pair shows is quoted. A second, readable turn keeps the call
    evaluated, so only the field is refused when the turn is unreadable."""
    for quote, turn, quoted, evaluation in (
            ('Tuesday at 3 pm', 'Tuesday at 3 pm', {'answer_time': PM},
             'evaluated'),
            ('Tuesday at 3 pm', 'Tuesday at 3 pm' + said, {}, 'evaluated'),
            # An unreadable quote is compared with nothing.
            ('Tuesday at 3 pm' + said, 'Tuesday at 3 pm', {},
             'no_values_extracted')):
        body = _outcome(client, fake, {'answer_time': PM,
                                       'answer_time_quote': quote},
                        [turn, 'Thank you.'])
        assert (body['quoted'], body['evaluation']) == (quoted, evaluation)


def test_a_number_too_long_to_convert_is_not_quoted(client, fake):
    """int() refuses a string of more than 4300 digits."""
    for end in ('', 'th'):
        body = _outcome(client, fake, {'answer_time': PM,
                                       'answer_time_quote': 'Tuesday at 3 pm'},
                        ['Tuesday at 3 pm ' + '9' * 5000 + end])
        assert 'answer_time' in body['not_quoted']


def test_a_correction_in_a_later_turn_is_not_seen(client, fake):
    """Known limit, pinned: only turns that hold the quote are read. The
    caveat in the answer says so."""
    body = _outcome(client, fake, {'answer_time': PM,
                                   'answer_time_quote': 'Tuesday at 3 pm'},
                    ['Tuesday at 3 pm.', 'Oh, no, that one is taken.'])
    assert body['quoted'] == {'answer_time': PM}
    assert 'corrected later in the call' in body['caveat']


def test_an_unreadable_later_turn_is_not_seen(client, fake):
    """Known limit, pinned: an unreadable character refuses the turn that
    holds the quote, but a later turn in another script is set aside
    without notice, as a turn that does not hold the quote is read for nothing."""
    body = _outcome(client, fake, {'answer_time': PM,
                                   'answer_time_quote': 'Tuesday at 3 pm'},
                    ['Tuesday at 3 pm.',
                     '\u041d\u0435\u0442, \u0437\u0430\u043d\u044f\u0442\u043e.'])
    assert (body['quoted'], body['evaluation']) == ({'answer_time': PM},
                                                    'evaluated')


def test_a_quote_in_two_turns_is_read_from_either(client, fake):
    """Known limit, pinned: a short quote such as "yes" can sit in more than
    one callee turn. The field is quoted if any turn that holds it carries
    the value, so a turn that refuses it does not stop a later one."""
    body = _outcome(client, fake, {'answer_given': True,
                                   'answer_given_quote': 'yes'},
                    ['Yes. No.', 'Yes, we are open.'])
    assert (body['quoted'], body['evaluation']) == ({'answer_given': True},
                                                    'evaluated')


def test_the_answer_has_exactly_these_keys(client, fake):
    """The answer carries exactly these keys, and CAVEAT says each limit
    a reader of the JSON needs."""
    body = _outcome(client, fake, {}, ['Yes.'])
    assert set(body) == {'action_id', 'status', 'disposition', 'duration_s',
                         'evaluation', 'quoted', 'not_quoted', 'caveat',
                         'possible_urgent_care_advice'}
    assert body['caveat'] == call_outcome.CAVEAT
    for said in ('not confirmed', 'week, month and year were not',
                 'local time of the office', 'not_quoted is unknown, not false',
                 'no question mark', 'no exclamation mark',
                 'turn holds nothing but the no',
                 'possible_urgent_care_advice true means',
                 'and that is not confirmed',
                 'False does not mean no such advice was given',
                 'When possible_urgent_care_advice is true, or '
                 'callee_advised_urgent_care is true in quoted, tell the '
                 'person at once',
                 'other yes words such as "correct"'):
        assert said in body['caveat']


@pytest.mark.parametrize('turns,disposition,closed', [
    ([], 'human', False),
    ([], 'no_answer', False),
    ([['agent', 'Hi, this is an AI assistant.']], 'voicemail', False),
    ([['callee', '  ']], 'human', False),
    # Silence, or audio the provider could not make out.
    ([['callee', '...']], 'human', False),
    ([['callee', '\u2026']], 'human', False),
    ([['callee', '?']], 'human', False),
    # Nothing said is kept for a tenant that has disconnected (#1264).
    ([['callee', 'Yes, we are open.']], 'human', True),
])
def test_no_callee_speech_is_not_evaluated(client, fake, turns, disposition,
                                           closed):
    if closed:
        _close_tenant()
    action_id = _recorded(client, fake, disposition=disposition, turns=turns,
                          extracted={'answer_given': True,
                                     'answer_given_quote': 'yes'})
    body = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()
    assert body['evaluation'] == 'no_callee_speech'
    assert body['quoted'] == {}
    assert 'answer_given' in body['not_quoted']
    assert body['disposition'] == disposition


@pytest.mark.parametrize('callee,evaluation', [
    (['S\u00ed, estamos abiertos.'], 'no_readable_callee_speech'),
    (['Hola, habla Jos\u00e9.', '\u2705'], 'no_readable_callee_speech'),
    # One readable turn is enough to evaluate.
    (['Hola, habla Jos\u00e9.', 'Yes, we are open.'], 'evaluated'),
])
def test_no_readable_callee_speech_is_not_evaluated(client, fake, callee,
                                                    evaluation):
    """The callee spoke, but in nothing that is read: that is not "checked,
    and found nothing"."""
    body = _outcome(client, fake, {'answer_given': True,
                                   'answer_given_quote': 'yes'}, callee)
    assert body['evaluation'] == evaluation
    assert ('answer_given' in body['quoted']) is (evaluation == 'evaluated')


@pytest.mark.parametrize('extracted,evaluation', [
    ({}, 'no_values_extracted'),
    ({'answer_given': None, 'answer_given_quote': 'yes'},
     'no_values_extracted'),
    ({'not_a_field': True}, 'no_values_extracted'),   # not declared
    # Never compared: enums, a value of the wrong type, no quote.
    ({'reached': 'human', 'follow_up': 'none'}, 'no_values_extracted'),
    ({'answer_given': 'yes', 'answer_given_quote': 'yes'},
     'no_values_extracted'),
    ({'answer_given': True}, 'no_values_extracted'),
    ({'answer_given': True, 'answer_given_quote': 'yes'}, 'evaluated'),
])
def test_no_values_extracted_is_not_evaluated(client, fake, extracted,
                                             evaluation):
    """The callee spoke, but no field could be compared with the call: a
    wrong key mapping would look the same on every call."""
    body = _outcome(client, fake, extracted, ['Yes, we are open.'])
    assert body['evaluation'] == evaluation
    assert set(body['not_quoted']) | set(body['quoted']) == {
        'answer_given', 'answer_time', 'business_confirmed', 'reached',
        'callee_advised_urgent_care', 'follow_up'}


def test_only_these_modules_touch_the_call_text():
    """call_records writes the transcript and the raw extracted fields.
    call_outcome reads both and serves typed values rebuilt from them.
    call_transcript reads the transcript alone and serves it to the
    action-approval credential (test_call_transcript.py). Any other module
    that names either column is a new reader to check."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    files = [root / 'main.py', *(root / 'r6').rglob('*.py')]
    touching = {column: sorted(str(path.relative_to(root)) for path in files
                               if column in path.read_text())
                for column in ('transcript_json', 'outcome_json')}
    assert touching == {
        'transcript_json': ['r6/actions/call_outcome.py',
                            'r6/actions/call_records.py',
                            'r6/actions/call_transcript.py'],
        'outcome_json': ['r6/actions/call_outcome.py',
                         'r6/actions/call_records.py']}


def test_outcome_needs_a_tenant_token(client, fake):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers={'X-Tenant-Id': TENANT})
    assert resp.status_code == 401


OTHER = 'voice-other-tenant'


def test_the_outcome_read_is_scoped_to_the_tenant(client, fake):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    outcome = client.get('/r6/actions/%s/outcome' % action_id, headers={
        'X-Tenant-Id': OTHER,
        'X-Step-Up-Token': generate_step_up_token(OTHER)})
    assert outcome.status_code == 404


def test_a_record_of_another_tenant_is_not_read(client, fake):
    """The action is this tenant's and the record, moved by hand, is not.
    No code path does this; it pins the second query's own filter."""
    action_id = _recorded(client, fake, extracted={}, turns=[])
    CallRecord.query.filter_by(action_id=action_id).update(
        {'tenant_id': OTHER})
    db.session.commit()
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 404


def test_a_record_moved_to_the_reader_is_not_read(client, fake):
    """The action is this tenant's and its record, moved by hand, is the
    reader's: only the action's own tenant filter answers 404. No code path
    does this; it pins the first query's filter."""
    action_id = _recorded(client, fake, extracted={}, turns=[])
    CallRecord.query.filter_by(action_id=action_id).update(
        {'tenant_id': OTHER})
    db.session.commit()
    resp = client.get('/r6/actions/%s/outcome' % action_id, headers={
        'X-Tenant-Id': OTHER,
        'X-Step-Up-Token': generate_step_up_token(OTHER)})
    assert resp.status_code == 404


@pytest.mark.parametrize('which', ['other-tenant', 'no-such-action'])
def test_a_miss_is_unaudited_and_names_nothing(client, fake, which):
    """The 404 is deliberately unaudited: it writes no row, and its body
    carries nothing stored, neither the action id nor any call text."""
    action_id = _recorded(client, fake,
                          extracted={'notes': SENTINEL},
                          turns=[['callee', SENTINEL]])
    tenant, path_id = ((OTHER, action_id) if which == 'other-tenant'
                       else (TENANT, 'act-missing'))
    before = AuditEventRecord.query.count()
    resp = client.get('/r6/actions/%s/outcome' % path_id, headers={
        'X-Tenant-Id': tenant,
        'X-Step-Up-Token': generate_step_up_token(tenant)})
    assert resp.status_code == 404
    db.session.expire_all()
    assert AuditEventRecord.query.count() == before
    text = resp.get_data(as_text=True)
    assert SENTINEL not in text and action_id not in text


@pytest.mark.parametrize('column,stored', [
    ('transcript_json', '[["callee"]]'),
    ('transcript_json', '[["callee", 5]]'),
    ('transcript_json', '[5]'),
    ('transcript_json', '{}'),
    ('transcript_json', 'not json'),
    ('outcome_json', '[1]'),
    ('outcome_json', 'not json'),
])
def test_unreadable_stored_record_fails_closed(client, fake, column, stored):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    CallRecord.query.filter_by(action_id=action_id).update({column: stored})
    db.session.commit()
    resp = client.get('/r6/actions/%s/outcome' % action_id, headers=dict(
        _tenant_token(), **{'X-Agent-Id': 'agent-7'}))
    assert resp.status_code == 422
    assert resp.get_json() == {'error': 'The call record could not be read'}
    [row] = AuditEventRecord.query.filter_by(
        detail='call outcome read refused; reason=unreadable').all()
    assert (row.agent_id, row.outcome) == ('agent-7', 'failure')


def _row_with(payload):
    """An executing call with its own sealed payload."""
    action = ProposedAction(tenant_id=TENANT, kind='delegated-call',
                            payload=payload)
    db.session.add(action)
    db.session.commit()
    ProposedAction.query.filter_by(id=action.id).update(
        {'status': 'executing', 'external_ref': 'fake_ref_1',
         'attempt_id': 'a-1'}, synchronize_session=False)
    db.session.commit()
    return action.id


@pytest.mark.parametrize('change,evaluation', [
    ({'outcome_fields': []}, 'no_fields_declared'),
    ({'playbook': {'id': 'office-info', 'version': 99}},
     'playbook_version_mismatch'),
    ({}, 'evaluated'),
])
def test_outcome_says_which_case_applies(client, fake, change, evaluation):
    from tests.actions.test_delegated_call_rail import _sealed_payload
    action_id = _row_with(dict(_sealed_payload(), **change))
    raw = json.dumps({'provider_ref': 'fake_ref_1', 'action_id': action_id,
                      'tenant_id': TENANT,
                      'terminal': True, 'disposition': 'human',
                      'turns': [['callee', 'Yes, we are open.']],
                      'extracted': {'answer_given': True,
                                    'answer_given_quote': 'yes'}}).encode()
    assert _post(client, fake, raw).status_code == 200
    body = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()
    assert body['evaluation'] == evaluation
    assert ('answer_given' in body['quoted']) is (evaluation == 'evaluated')


def test_aware_value_is_read_in_the_callee_zone(client, fake):
    """20:00 UTC is 15:00 in the contact's zone (America/New_York): the
    callee's "3 pm" states it, and the value comes back in that zone."""
    body = _outcome(client, fake, {'answer_time': '2026-12-15T20:00:00+00:00',
                                   'answer_time_quote': 'Tuesday at 3 pm'},
                    ['Sure, Tuesday at 3 pm, see you then.'])
    assert body['quoted'] == {'answer_time': '2026-12-15T15:00:00-05:00'}


def test_a_yes_to_another_question_is_quoted(client, fake):
    """Known limit, pinned so it stays visible, and the reason the key is
    "quoted": nothing ties the "yes" to the field it was filed under."""
    body = _outcome(client, fake, {
        'callee_advised_urgent_care': True,
        'callee_advised_urgent_care_quote': 'yes'},
        ['Yes, we are open.'])
    assert body['quoted'] == {'callee_advised_urgent_care': True}


URGENT = 'callee_advised_urgent_care'
_ASKED = ['agent', 'Should they go to urgent care?']
_ADVICE = ['callee', 'She needs to be seen in the ER tonight.']
_READ_BACK = 'she should go to the emergency room'
_BACK = ['agent', 'So she should go to the emergency room?']


@pytest.mark.parametrize('value,quote,turns,possible', [
    # The callee's own words, which no rule here can match.
    (True, 'go to urgent care', [['callee', 'Please go to urgent care.']],
     True),
    (True, 'Yes, go to urgent care.', [['callee', 'Yes, go to urgent care.']],
     True),
    (True, 'Go to the emergency room now',
     [['callee', 'Go to the emergency room now!']], True),
    (True, 'go to urgent care', [_ASKED, ['callee', 'Yes, go to urgent care']],
     True),   # the agent said the words too
    (True, 'go to urgent care',
     [['callee', 'You should go to'], ['agent', 'Yes?'],
      ['callee', 'urgent care.'],
      ['agent', 'Did you say they should go to urgent care?']], True),
    (True, 'go to urgent care',
     [['callee', 'Go to urgent care.'],
      ['agent', 'So they should go to urgent care?']], True),
    # Characters that are not read, in the turn, the quote or both.
    (True, 'vaya a urgencias', [['callee', 'S\u00ed, vaya a urgencias.']], True),
    (True, 'go to urgent care',
     [_ASKED, ['callee', 'Go to urgent care \u2705']], True),
    (True, 'consulte \u00e0 urg\u00eancia',
     [['callee', 'Consulte A\u0300 urge\u0302ncia'],
      ['agent', 'Consulte \u00e0 urg\u00eancia?']], True),
    # Marked, with no quote that can be placed.
    (True, None, [['callee', 'You need to be seen today.']], True),
    (True, '', [['callee', 'You need to be seen today.']], True),
    (True, '...', [['callee', 'You need to be seen today.']], True),
    (True, 7, [['callee', 'You need to be seen today.']], True),
    (True, 'you need to go to urgent care',
     [['callee', 'You need to, uh, go to urgent care.']], True),
    # Our agent's words alone, and what the callee said next.
    (True, _READ_BACK, [_ADVICE, _BACK, ['callee', 'Yes.']], True),
    (True, _READ_BACK, [_BACK, ['callee', 'Mm-hmm.']], True),
    (True, _READ_BACK, [_BACK, ['callee', 'I cannot say.']], True),
    (True, _READ_BACK, [_BACK, ['callee', 'S\u00ed.']], True),
    (True, _READ_BACK, [_BACK, ['callee', '...'], ['callee', 'Yes.']], True),
    (True, _READ_BACK, [_BACK, ['callee', 'No.']], False),
    (True, _READ_BACK, [_BACK, ['callee', '...'], ['callee', 'No.']], False),
    (True, '\u00bfDebe ir a urgencias?',
     [['agent', '\u00bfDebe ir a urgencias?'], ['callee', 'No.']], False),
    #  asked again after a no, and the words split over two agent turns
    (True, _READ_BACK,
     [_BACK, ['callee', 'No.'], _BACK, ['callee', 'Yes.']], True),
    (True, _READ_BACK,
     [['agent', 'So she should go'], ['callee', 'No.'],
      ['agent', 'to the emergency room?'], ['callee', 'Yes.']], True),
    #  a goodbye after the no is not an answer
    (True, _READ_BACK,
     [_BACK, ['callee', 'No.'], ['agent', 'Thank you. Goodbye.'],
      ['callee', 'Goodbye.']], False),
    #  words under a role we do not know are not known to be the agent's
    (True, _READ_BACK, [['other', _BACK[1]], ['callee', 'No.']], True),
    # Known limits, pinned so they stay visible: a no corrected in a later
    # turn, and a callee who did not speak again after our read-back.
    (True, _READ_BACK,
     [_BACK, ['callee', 'No.'], ['callee', 'Sorry, yes, send her in.']],
     False),
    (True, _READ_BACK, [_ADVICE, _BACK], False),
    # No one the call reached said anything.
    (True, 'go to urgent care', [_ASKED], False),
    (True, None, [_ASKED, ['callee', '...']], False),
    # Not marked.
    (False, 'go to urgent care', [['callee', 'Go to urgent care.']], False),
    (None, 'go to urgent care', [['callee', 'Go to urgent care.']], False),
    ('yes', 'go to urgent care', [['callee', 'Go to urgent care.']], False),
])
def test_possible_urgent_care_advice_is_told_unless_nothing_supports_it(
        client, fake, value, quote, turns, possible):
    """And it never makes the field quoted. The PR lists the mutations."""
    action_id = _recorded(client, fake, turns=turns, extracted={
        URGENT: value, URGENT + '_quote': quote})
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    body = resp.get_json()
    assert body['possible_urgent_care_advice'] is possible
    assert body['quoted'] == {} and URGENT in body['not_quoted']


def test_possible_urgent_care_advice_is_not_told_twice(client, fake):
    """A quoted yes is told in `quoted` alone."""
    body = _outcome(client, fake, {URGENT: True, URGENT + '_quote': 'yes'},
                    ['Yes.'])
    assert body['quoted'] == {URGENT: True}
    assert body['possible_urgent_care_advice'] is False


def test_possible_urgent_care_advice_carries_no_words(client, fake):
    action_id = _recorded(client, fake, turns=[['callee', SENTINEL]],
                          extracted={URGENT: True,
                                     URGENT + '_quote': SENTINEL})
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.get_json()['possible_urgent_care_advice'] is True
    assert SENTINEL not in resp.get_data(as_text=True)


def test_no_other_field_is_possible_urgent_care_advice(client, fake):
    """The same words under another field stay in not_quoted, untold."""
    body = _outcome(client, fake, {
        'business_confirmed': True,
        'business_confirmed_quote': 'go to urgent care'},
        ['Go to urgent care.'])
    assert body['possible_urgent_care_advice'] is False
    assert 'business_confirmed' in body['not_quoted']


@pytest.mark.parametrize('change,possible', [
    ({'playbook': {'id': 'office-info', 'version': 99}}, True),
    ({'outcome_fields': ['answer_given']}, False),
])
def test_possible_urgent_care_advice_needs_the_sealed_field_alone(
        client, fake, change, possible):
    """A changed playbook does not hide it. A plan that never asked does."""
    from tests.actions.test_delegated_call_rail import _sealed_payload
    action_id = _row_with(dict(_sealed_payload(), **change))
    raw = json.dumps({'provider_ref': 'fake_ref_1', 'action_id': action_id,
                      'tenant_id': TENANT,
                      'terminal': True, 'disposition': 'human',
                      'turns': [['callee', 'Go to urgent care.']],
                      'extracted': {URGENT: True}}).encode()
    assert _post(client, fake, raw).status_code == 200
    body = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()
    assert body['possible_urgent_care_advice'] is possible


@pytest.mark.parametrize('value', ['0001-01-01T00:00:00Z',
                                   '9999-12-31T23:59:59-12:00'])
def test_a_value_no_zone_can_hold_is_not_quoted(client, fake, value):
    """Near the year limits the conversion to the contact's zone overflows.
    The value is not quoted, and the read still answers."""
    action_id = _recorded(client, fake, extracted={'answer_time': value},
                          turns=[['callee', 'Yes.']])
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 200
    assert resp.get_json()['evaluation'] == 'no_values_extracted'
    assert 'answer_time' in resp.get_json()['not_quoted']


def test_a_zone_file_that_cannot_be_opened_is_no_zone(client, fake,
                                                      monkeypatch):
    """Some zone data answers a bad name such as "America", a directory,
    with an OSError. Patched, because whether it does depends on the zone
    data installed. The read still answers, with the value's own offset."""
    def unreadable(name):
        raise IsADirectoryError(name)
    monkeypatch.setattr(call_outcome, 'ZoneInfo', unreadable)
    body = _outcome(client, fake, {'answer_time': '2026-12-15T15:00:00-05:00',
                                   'answer_time_quote': 'Tuesday at 3 pm'},
                    ['Tuesday at 3 pm.'])
    assert body['quoted'] == {'answer_time': '2026-12-15T15:00:00-05:00'}


def test_an_action_of_another_kind_has_no_outcome(client, fake):
    """A text with a call record of its own: only its kind is wrong, so the
    kind filter is what answers 404."""
    call_id = _recorded(client, fake, extracted={}, turns=[])
    sms = ProposedAction(tenant_id=TENANT, kind='sms', payload={})
    db.session.add(sms)
    db.session.commit()
    CallRecord.query.filter_by(action_id=call_id).update(
        {'action_id': sms.id}, synchronize_session=False)
    db.session.commit()
    assert CallRecord.query.filter_by(action_id=sms.id,
                                      tenant_id=TENANT).count() == 1
    resp = client.get('/r6/actions/%s/outcome' % sms.id,
                      headers=_tenant_token())
    assert resp.status_code == 404
