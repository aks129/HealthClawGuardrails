"""When an order may be called a current medicine (#1293, #1300,
#1379).

The rule for `intent: plan` follows US Core's Medication List page
(https://hl7.org/fhir/us/core/medication-list.html), which uses it for
reported medicines. Synthetic data only.
"""

import pytest

from r6.medication_standing import (
    DO_NOT_TAKE,
    LISTED,
    MAY_HAVE_ENDED,
    NOT_CONFIRMED,
    ON_HOLD,
    ONLY_PLANNED,
    PAST,
    PAUSED,
    UNREADABLE,
    standing,
    status_note,
)

PAST_STATUSES = ['ended', 'stopped', 'completed', 'cancelled',
                 'entered-in-error', 'draft']
REPORTED = [{'reportedBoolean': True}, {'reported': True},
            {'reportedReference': {'reference': 'Practitioner/p'}},
            {'requester': {'reference': 'Patient/p'}},
            {'requester': {'reference': 'https://x.test/fhir/Patient/p'}},
            {'requester': {'reference': 'Patient/p/_history/2'}},
            {'requester': {'reference': 'RelatedPerson/r'}}]


def _order(**fields):
    return {'resourceType': 'MedicationRequest', 'status': 'active', **fields}


@pytest.mark.parametrize('intent', [
    'order', 'original-order', 'reflex-order', 'filler-order',
    'instance-order'])
@pytest.mark.parametrize('flag', [{}, {'doNotPerform': None},
                                  {'doNotPerform': False}], ids=repr)
def test_an_order_is_listed(intent, flag):
    assert standing(_order(intent=intent, **flag)) == LISTED


@pytest.mark.parametrize('intent', ['proposal', 'option'])
@pytest.mark.parametrize('mark', [{}, *REPORTED], ids=repr)
def test_a_proposal_or_an_option_is_only_planned(intent, mark):
    """MUTATION: drop either intent -> red.
    MUTATION: list a proposal that is marked as reported -> red."""
    assert standing(_order(intent=intent, **mark)) == ONLY_PLANNED


@pytest.mark.parametrize('mark', REPORTED, ids=repr)
def test_a_reported_plan_is_listed(mark):
    """MUTATION: drop any one of the marks -> red."""
    assert standing(_order(intent='plan', **mark)) == LISTED


@pytest.mark.parametrize('mark', [
    {}, {'reportedBoolean': False}, {'reportedBoolean': 'true'},
    {'reportedReference': {}}, {'reportedReference': 'Patient/p'},
    {'requester': {'reference': 'Practitioner/p'}},
    {'requester': {'reference': 'urn:uuid:p'}}, {'requester': 'Patient/p'},
    {'requester': {'reference': 'Practitioner/Patient'}},
    {'requester': {'reference': 'Practitioner/Patient/_history/1'}}], ids=repr)
def test_a_plan_with_no_such_mark_is_not_confirmed(mark):
    """MUTATION: list every plan -> red.
    MUTATION: take any requester as the person -> red."""
    assert standing(_order(intent='plan', **mark)) == NOT_CONFIRMED


@pytest.mark.parametrize('intent', ['order', 'proposal', 'plan', None, 5])
@pytest.mark.parametrize('status', ['active', 'on-hold', 'unknown', None,
                                    ['active']], ids=repr)
def test_an_order_not_to_use_is_that_whatever_else_it_says(intent, status):
    """A reported plan included.
    MUTATION: read the intent before the flag -> red."""
    order = _order(intent=intent, doNotPerform=True, reportedBoolean=True)
    assert standing(dict(order, status=status)) == DO_NOT_TAKE


@pytest.mark.parametrize('flag', ['true', 'false', 0, 1, [], [True], {}],
                         ids=repr)
def test_a_flag_that_is_not_true_or_false_is_unreadable(flag):
    """MUTATION: take any other flag as absent -> red."""
    assert standing(_order(intent='order', doNotPerform=flag)) == UNREADABLE


@pytest.mark.parametrize('status', PAST_STATUSES)
@pytest.mark.parametrize('fields', [
    {'intent': 'order'}, {'intent': 'proposal'},
    {'intent': 'plan', 'reportedBoolean': True}, {'doNotPerform': True},
    {'doNotPerform': 'x'}], ids=repr)
def test_a_past_status_comes_first(status, fields):
    """MUTATION: drop any past status -> red.
    MUTATION: read the flag or the intent before the status -> red."""
    assert standing(dict(_order(**fields), status=status)) == PAST


@pytest.mark.parametrize('field', ['status', 'intent'])
@pytest.mark.parametrize('value', [None, '', 'nonsense', 'unknown', 5, True,
                                   ['plan'], {'code': 'plan'}], ids=repr)
def test_an_unreadable_status_or_intent_stays_on_the_list(field, value):
    """The page asks the person about it. MUTATION: leave it off -> red."""
    assert standing(dict(_order(intent='order'), **{field: value})) == LISTED
    order = _order(intent='order')
    del order[field]
    assert standing(order) == LISTED


@pytest.mark.parametrize('fields,expected', [
    ({'intent': 'order'}, PAUSED), ({}, PAUSED),
    ({'intent': 'plan', 'reportedBoolean': True}, PAUSED),
    ({'intent': 'proposal'}, ONLY_PLANNED), ({'intent': 'plan'}, NOT_CONFIRMED),
    ({'doNotPerform': 'x'}, UNREADABLE), ({'doNotPerform': True}, DO_NOT_TAKE)],
    ids=repr)
def test_on_hold_is_paused_only_when_it_would_be_listed(fields, expected):
    """MUTATION: call one on hold listed -> red.
    MUTATION: read on-hold before the flag and the intent -> red."""
    assert standing(_order(**dict(fields, status='on-hold'))) == expected


@pytest.mark.parametrize('status,note', [
    ('active', ''), ('on-hold', ON_HOLD), ('unknown', MAY_HAVE_ENDED),
    (None, MAY_HAVE_ENDED), (['stopped'], MAY_HAVE_ENDED),
    ('nonsense', MAY_HAVE_ENDED)], ids=repr)
def test_the_note_on_the_status(status, note):
    """MUTATION: say nothing of one on hold, or of an unclear one -> red."""
    assert status_note({'status': status}) == note


@pytest.mark.parametrize('words', ['Do not take', 'proposal', 'stopped'])
def test_the_text_of_an_order_decides_nothing(words):
    """MUTATION: read the text for the flag -> red."""
    concept = {'text': words, 'coding': [{'display': words}]}
    assert standing(_order(
        intent='order', medicationCodeableConcept=concept, statusReason=concept,
        note=[{'text': words}], text={'div': words},
        dosageInstruction=[{'text': words}])) == LISTED
