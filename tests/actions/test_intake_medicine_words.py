"""What the review page and the clinic's form say of a medicine the record
says not to take, one on hold, and one the person says they stopped.

The sentences are our clinician reviewer's, written out here whole: a changed
word turns these red. Synthetic data only.
"""

import json
import re

import pytest

from r6 import medicine_words
from r6.redaction import apply_redaction
from r6.sdc.intake import intake_questionnaire
from r6.sdc.pdf import MEDICINES_LEFT_OFF, PAUSED_NOT_ASKED
from r6.sdc.populate import medicine_orders, populate_questionnaire
from tests.actions.test_intake_left_off_medicines import (  # noqa: F401
    DO_NOT,
    PLANTED,
    PROPOSAL,
    _asked,
    _notes,
    _order,
    _pdf,
    page,
)
from tests.actions.test_review_flow import MED_A, PATIENT

METOPROLOL, UNKNOWN = '6918', '999999999'
DAY, LATER = {'authoredOn': '2026-03-02'}, {'authoredOn': '2026-03-03'}
HOLD = {'status': 'on-hold'}
REASONS = ('http://terminology.hl7.org/CodeSystem/'
           'medicationrequest-status-reason')
SWELL = (' If you have swelling of your face, lips, tongue or throat, or '
         'trouble breathing, call 911.')
STILL = ' If you still take it, call your pharmacist or clinic today.'
NO_REASON = ' We do not see the reason. Ask your clinic.'
WROTE = ('On March 2, 2026, your clinic wrote that you should not take '
         'lisinopril 10 mg.')
CHANGED = ('Lisinopril 10 mg: Your prescription changed. Follow your newest '
           'label. Call your pharmacist if you are not sure.' + SWELL)
DISAGREE = ("Your records say NOT to take lisinopril 10 mg. They also list "
            "it as a medicine you take. We can't tell which is right. Call "
            "your pharmacist or clinic today, before your next dose if "
            "possible. If no one answers, call a 24-hour pharmacy or nurse "
            "line." + SWELL)
SUGGESTED = ("A note in your record suggests you might not need lisinopril "
             "10 mg. It is not an order. Don't change how you take it until "
             "you talk to your clinic. Call them today." + SWELL)
NOT_CLEAR = ('Your record is not clear about lisinopril 10 mg. Call your '
             'pharmacist or clinic today to ask if you should take it.'
             + SWELL)
HELD = ("Paused: Your clinic paused this medicine. Don't take it again until "
        'your clinic tells you to. If you are still taking it, call them '
        'today.')
HELD_SAFELY = ('Paused: Your record says this medicine is paused. If you '
               'still take it, call your clinic or pharmacist now, before '
               'your next dose. It can be unsafe to stop all at once.')
TOLD = ('You told us you stopped lisinopril 10 mg. Call your clinic today so '
        'they know. Some medicines are not safe to stop all at once.')


def _safely(name):
    return ('Your record says not to take %s. If you still take it, call '
            'your pharmacist or clinic now, before your next dose. This '
            'medicine can be unsafe to stop all at once. Ask how to stop it '
            "safely. If you can't reach anyone, call a nurse line or go to "
            'urgent care.' % name + SWELL)


def _given(*orders):
    return medicine_orders([apply_redaction(o) for o in orders],
                           {'resourceType': 'Patient', 'id': 'test-patient-1'})


@pytest.mark.parametrize('orders,heading,says', [
    ([_order(**DO_NOT, **DAY)], 'Stopped medicines',
     WROTE + NO_REASON + STILL + SWELL),
    ([_order(**DO_NOT, **DAY), _order(rid='b', **LATER)],
     'Medicines to ask about', CHANGED),
    # Older, undated, only reported, or not surely active: we can't tell.
    *(([_order(**DO_NOT, **DAY), _order(rid='b', **more)],
       'Medicines to ask about', DISAGREE)
      for more in ({}, DAY, {'authoredOn': '2026-04'},
                   {'authoredOn': '2999-01-01'},
                   dict(LATER, reportedBoolean=True),
                   dict(LATER, status='unknown'))),
    # Two that say so are one, and the newer prescription is after neither.
    ([_order(**DO_NOT, **DAY), _order(rid='b', **DO_NOT),
      _order(rid='c', **LATER)], 'Medicines to ask about', DISAGREE),
    ([_order(**DO_NOT, **PROPOSAL)], 'Medicines to ask about', SUGGESTED),
    *(([_order(status=s, **DO_NOT)], 'Medicines to ask about', NOT_CLEAR)
      for s in ('on-hold', 'stopped', 'completed', 'draft', None)),
    # Unsafe to stop at once, or of a kind we cannot tell.
    ([_order(METOPROLOL, **DO_NOT, **DAY)], 'Stopped medicines',
     _safely('metoprolol')),
    ([_order(METOPROLOL, **DO_NOT, **DAY), _order(METOPROLOL, 'b', **LATER)],
     'Medicines to ask about', _safely('metoprolol')),
    ([_order(UNKNOWN, **DO_NOT)], 'Stopped medicines',
     _safely("a medicine we can't name")),
])
def test_one_sentence_for_each_medicine(orders, heading, says):
    """MUTATION: change a word; or read an undated, future or reported entry
    as a newer prescription; or drop the words for an unsafe one -> red."""
    for given in (orders, orders[::-1]):
        [(under, _, said)] = medicine_words.not_to_take(_given(*given))
        assert (under, said) == (heading, says)


@pytest.mark.parametrize('status', ['cancelled', 'entered-in-error'])
def test_an_order_taken_back_says_nothing(status):
    """MUTATION: word it as not clear -> red."""
    assert medicine_words.not_to_take(
        _given(_order(status=status, **DO_NOT))) == []


@pytest.mark.parametrize('reason,said', [
    ({'coding': [{'system': REASONS, 'code': 'sintol', 'display': PLANTED}]},
     ' Reason: it may have caused a side effect.'),
    ({'coding': [{'system': 'urn:x', 'code': 'sintol'}]}, NO_REASON),
    ({'text': PLANTED}, NO_REASON)], ids=['coded', 'other system', 'text'])
def test_a_reason_is_only_our_words_for_a_code(reason, said):
    """MUTATION: show the record's own text, or any system's code -> red."""
    order = _order(reasonCode=[reason], **DO_NOT, **DAY)
    for given in (apply_redaction(order), order):
        [(_, _, message)] = medicine_words.not_to_take(
            [(given, 'Lisinopril 10 mg')])
        assert message == WROTE + said + STILL + SWELL


@pytest.mark.parametrize('fields,others,says', [
    ({}, [], HELD),
    ({'code': METOPROLOL}, [], HELD_SAFELY),
    ({'code': UNKNOWN}, [], HELD_SAFELY),
    # No clinic is named as the one that paused it.
    ({'reportedBoolean': True}, [], HELD_SAFELY),
    ({'intent': None}, [], HELD_SAFELY),
    ({}, [_order(rid='b')], NOT_CLEAR)], ids=repr)
def test_one_on_hold_is_never_with_the_current_ones(
        page, fields, others, says):  # noqa: F811
    """MUTATION: ask "Still taking?" of it -> red. MUTATION: give an unsafe
    one the plain words -> red."""
    _, html = page(MED_A, _order(**HOLD, **fields), *others)
    assert len(_asked(html)) == 1 + len(others)
    card = html.split('id="meds-paused"')[1].split('<!-- Allergies')[0]
    assert says in card and 'name="paused-0"' in card


@pytest.mark.parametrize('answer', [None, 'remove'])
def test_the_clinics_form_has_it_under_paused(
        app, client, tenant_id, auth_headers, page,  # noqa: F811
        monkeypatch, answer):
    """MUTATION: put it with the current ones, or leave it out -> red.
    MUTATION: read its "Remove" as keep -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    action_id, _ = page(MED_A, _order(**HOLD))
    stored, text = _pdf(
        app, client, tenant_id, auth_headers, action_id,
        {'med-0': 'yes', 'nka': 'true',
         **({'paused-0': answer} if answer else {})})
    assert PLANTED not in stored + text and MEDICINES_LEFT_OFF not in text
    groups = {g['linkId']: json.dumps(g) for g in json.loads(stored)['item']}
    assert 'isinopril' not in groups['medications']
    if answer:
        assert 'isinopril' not in stored + text
        assert 'medications-paused' not in groups
        return
    current, rest = text.split('Medications on record as paused')
    assert 'etformin' in current and 'isinopril' not in current
    assert re.match(r' Medication Medication name: Lisinopril 10 mg %s'
                    % re.escape(PAUSED_NOT_ASKED), rest)


def test_saying_it_was_stopped_gets_a_message(page):  # noqa: F811
    """One for each row, out of sight until "Not anymore" is chosen.
    MUTATION: show it from the start; or the plain words for an unsafe one
    -> red."""
    _, html = page(_order(rid='a'), _order(METOPROLOL, 'b'))
    said = re.findall(r'data-told="(med-\d)" hidden>(.*?)</div>', html)
    assert dict(said) == {
        'med-0': TOLD,
        'med-1': 'You told us you stopped metoprolol. Call your clinic or '
                 'pharmacist now, before your next dose would be due. Some '
                 'medicines are not safe to stop all at once.'}
    assert "!== 'no'" in html
    assert 'Order not to use' not in html and _notes(html) == {}


def test_a_form_with_no_place_for_one_on_hold_still_lists_it():
    """MUTATION: leave it off every list that says nothing of it -> red."""
    form = intake_questionnaire()
    form['item'] = [g for g in form['item'] if g['linkId'] == 'medications']
    for on_it in (0, 1):
        qr, _ = populate_questionnaire(form, PATIENT, [_order(**HOLD)])
        assert json.dumps(qr).count('medications.item.name') == on_it
        form['item'][0]['item'][1].pop('extension', None)
