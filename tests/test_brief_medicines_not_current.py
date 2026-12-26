"""The visit brief and orders that are not current medicines (#1293, #1379).

The rule is r6/medication_standing.py. Synthetic data only; `text` and
`display` carry a planted marker that must not reach the brief.
"""

import json

import pytest

from r6.brief.engine import (
    DOSE_NOT_LISTED,
    MEDICINE_UNNAMED,
    build_medications,
)
from r6.models import R6Resource, db
from r6.voice import PATIENT, SAMPLE

pytestmark = pytest.mark.extension

RXNORM = 'http://www.nlm.nih.gov/research/umls/rxnorm'
PLANTED = 'Planted Upstream Person'
TELL = ' Tell the clinic if you take it.'
NOT_TO_USE = ('There is an order on record not to use this. Check with a '
              'pharmacist or doctor.')
ODD = [5, 'x', True, None, [], ['x'], {}, {'coding': 5}, {'coding': 'x'},
       {'coding': True}, {'coding': [5]}, {'coding': None},
       {'coding': {'code': 'x'}}]
CHECK = ' Check with a pharmacist or doctor.'
UNCLEAR = ("We couldn't read all of this record, so we can't tell if this is "
           'a current medicine.')
NOT_STATED = "This record doesn't say if this is a current medicine."
CURRENT = ('Metformin 500 mg', DOSE_NOT_LISTED)
#: fields of the order -> its name and its sentence
APART = [
    ({'doNotPerform': True}, 'Order not to use: Penicillin', NOT_TO_USE),
    ({'doNotPerform': True, 'intent': 'plan', 'reportedBoolean': True},
     'Order not to use: Penicillin', NOT_TO_USE),
    ({'doNotPerform': 'yes'}, "We can't tell: Penicillin",
     "We couldn't read whether this is an order to use the medicine or an "
     'order not to use it. Check with a pharmacist or doctor.'),
    ({'intent': 'proposal'}, 'Only planned: Penicillin',
     'This was suggested, not prescribed.' + TELL),
    ({'intent': 'option'}, 'Only planned: Penicillin',
     'This was suggested, not prescribed.' + TELL),
    ({'intent': 'plan'}, 'Planned or reported: Penicillin',
     'This is not a prescription we can confirm.' + TELL),
]


def _order(code='7980', rid='odd', **fields):
    return {'resourceType': 'MedicationRequest', 'id': rid,
            'status': 'active', 'intent': 'order',
            'subject': {'reference': 'Patient/p1'},
            'medicationCodeableConcept': {'text': PLANTED, 'coding': [
                {'system': RXNORM, 'code': code, 'display': PLANTED}]},
            **fields}


def _rows(*orders, **kwargs):
    return [(f.label, f.value) for f in build_medications(orders, **kwargs)]


@pytest.mark.parametrize('fields,label,value', APART, ids=repr)
def test_it_is_named_apart_after_the_current_ones(fields, label, value):
    """MUTATION: list it under its bare name -> red.
    MUTATION: keep the order of the read -> red."""
    assert _rows(_order(**fields), _order('861007', 'm')) == [
        CURRENT, (label, value)]


def test_an_order_not_to_use_comes_before_the_other_notes():
    """MUTATION: show the notes in the order of the read -> red."""
    labels = [label for label, _ in _rows(
        _order(intent='plan'), _order(intent='proposal'),
        _order(doNotPerform=True))]
    assert [label.split(':')[0] for label in labels] == [
        'Order not to use', 'Only planned', 'Planned or reported']


@pytest.mark.parametrize('fields', [
    {}, {'doNotPerform': False}, {'intent': None}, {'intent': 'nonsense'},
    {'intent': 'plan', 'reportedBoolean': True},
    {'intent': 'plan', 'requester': {'reference': 'Patient/p1'}}], ids=repr)
def test_one_that_may_be_current_keeps_its_plain_name(fields):
    """A reported plan is often a medicine bought without a prescription.
    MUTATION: set every plan apart -> red."""
    assert _rows(_order(**fields)) == [('Penicillin', DOSE_NOT_LISTED)]


@pytest.mark.parametrize('status,value', [
    ('unknown', NOT_STATED), (None, UNCLEAR),
    ('', UNCLEAR), ('nonsense', UNCLEAR),
    (['active'], UNCLEAR), ({'code': 'active'}, UNCLEAR),
    (5, UNCLEAR)], ids=repr)
def test_a_status_that_does_not_tell_keeps_the_row_and_says_so(status, value):
    """MUTATION: drop it -> red. MUTATION: drop either sentence -> red."""
    value += CHECK
    assert _rows(_order(status=status)) == [('Penicillin', value)]
    if status is None:
        order = _order()
        del order['status']
        assert _rows(order) == [('Penicillin', value)]


@pytest.mark.parametrize('status', ['on-hold', 'ended', 'stopped',
                                    'completed', 'cancelled',
                                    'entered-in-error', 'draft'])
@pytest.mark.parametrize('extra', [
    {}, {'intent': 'plan', 'reportedBoolean': True}], ids=repr)
def test_a_past_or_paused_order_is_still_left_off(status, extra):
    """As before, reported or not. MUTATION: list one on hold -> red."""
    assert _rows(_order(status=status, **extra), _order('861007')) == [
        CURRENT]


@pytest.mark.parametrize('status,note', [
    ('active', ''), ('on-hold', ' The record says the order is on hold.'),
    (None, " We can't tell if the order still applies."),
    ('unknown', " We can't tell if the order still applies."),
    (['active'], " We can't tell if the order still applies.")], ids=repr)
@pytest.mark.parametrize('fields,label,value', APART, ids=repr)
def test_one_set_apart_says_when_it_may_not_apply(
        fields, label, value, status, note):
    """One on hold too: an order not to use a medicine must not vanish.
    MUTATION: leave off every order on hold -> red.
    MUTATION: drop either sentence -> red."""
    says, dot, tells = value.partition('. ')
    expected = says + '.' + note + ' ' + tells
    assert _rows(_order(status=status, **fields)) == [(label, expected)]


@pytest.mark.parametrize('odd', ODD, ids=repr)
@pytest.mark.parametrize('field', ['medicationCodeableConcept',
                                   'medicationReference'])
def test_a_medicine_we_cannot_read_keeps_its_row(field, odd):
    """MUTATION: read its codings without r6/safe_read.py -> red.
    MUTATION: name it from the reference -> red."""
    order = _order()
    del order['medicationCodeableConcept']
    order[field] = odd
    assert _rows(order) == [(MEDICINE_UNNAMED, DOSE_NOT_LISTED)]
    assert _rows(dict(order, doNotPerform=True)) == [
        ("Order not to use: a medicine we can't name", NOT_TO_USE)]


DISAGREE = (' The records disagree: this medicine is listed, and there is also '
            'an order not to use it. The strength may differ.')
ASK = ' Ask a pharmacist or doctor before you take it or stop it.'


@pytest.mark.parametrize('voice,ask', [(PATIENT, ASK), (SAMPLE, '')])
@pytest.mark.parametrize('code,name', [
    ('29046', 'Lisinopril'), ('314076', 'Lisinopril 10 mg')])
def test_both_orders_say_that_the_records_disagree(code, name, voice, ask):
    """One brings the other with it, and a page may show names alone.
    MUTATION: leave it out of the name or of the sentence -> red.
    MUTATION: keep the advice on sample records -> red."""
    against = ('Order not to use: Lisinopril (records disagree)',
               'There is an order on record not to use this.'
               + ('' if voice == SAMPLE else CHECK) + DISAGREE + ask)
    assert _rows(_order('29046', doNotPerform=True), _order(code),
                 _order('861007'), voice=voice) == [
        (name + ' (records disagree)', DOSE_NOT_LISTED + DISAGREE + ask),
        CURRENT, against]


def test_an_order_on_hold_is_not_shown_so_nothing_disagrees():
    """MUTATION: compare with paused orders too -> red."""
    assert _rows(_order(status='on-hold'), _order(doNotPerform=True)) == [
        ('Order not to use: Penicillin', NOT_TO_USE)]


def test_the_sample_sentences_ask_nothing_of_the_reader():
    """The headings are the same in both voices.
    MUTATION: drop the voice -> red.
    MUTATION: keep the advice in the sentence itself -> red."""
    values = [value for _, value in _rows(*(
        _order(**dict(fields, status=status))
        for fields in [{}] + [fields for fields, *_ in APART]
        for status in ('active', 'unknown', None)), voice=SAMPLE)]
    assert len(values) == 3 * (len(APART) + 1)
    assert not [v for v in values if {'you', 'check', 'tell'} & set(
        v.replace("can't tell", '').lower().split())]


@pytest.mark.parametrize('sample', [False, True])
def test_the_brief_opens_and_never_calls_one_current(
        app, client, tenant_id, tenant_headers, monkeypatch, sample):
    """Stored records, read through the route, with one odd status that
    stopped the whole brief. MUTATION: do not pass the voice -> red."""
    records = [{'resourceType': 'Patient', 'id': 'p1'},
               _order('861007', 'm', status='active'),
               _order('36567', rid='s', status=['active'])]
    # A malformed field of any other kind, through redaction and naming.
    records += [_order(rid='o%d' % i, medicationCodeableConcept=odd,
                       medicationReference=odd, dosageInstruction=odd,
                       intent=odd, requester=odd, reportedReference=odd)
                for i, odd in enumerate(ODD)]
    records += [_order(rid='f%d' % i, doNotPerform=odd, reported=odd,
                       reportedBoolean=odd)
                for i, odd in enumerate(ODD) if odd not in (True, None)]
    records += [_order(rid='a%d' % i, **fields)
                for i, (fields, *_) in enumerate(APART)]
    with app.app_context():
        for r in records:
            db.session.add(R6Resource(
                resource_type=r['resourceType'], resource_id=r['id'],
                resource_json=json.dumps(r), tenant_id=tenant_id))
        db.session.commit()
    monkeypatch.setattr('r6.internal_auth.internal_secret_presented',
                        lambda: sample)
    r = client.get('/r6/fhir/AppointmentBrief?voice=sample',
                   headers=tenant_headers)
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    assert PLANTED not in r.get_data(as_text=True)
    [section] = [s for s in r.get_json()['extension']
                 if s['url'].endswith('brief-section-medications')]
    rows = [(f['label'], f['value']) for f in (
        json.loads(e['valueString']) for e in section['extension'])]
    assert sorted(label for label, _ in rows) == sorted(
        ['Metformin 500 mg', 'Simvastatin'] + [MEDICINE_UNNAMED] * len(ODD)
        + ["We can't tell: Penicillin"] * (len(ODD) - 2)
        + [label for _, label, _ in APART])
    assert CURRENT in rows
    assert ('Simvastatin', UNCLEAR + ('' if sample else CHECK)) in rows
    for advice in (TELL, CHECK):
        assert any(advice in value for _, value in rows) is not sample
