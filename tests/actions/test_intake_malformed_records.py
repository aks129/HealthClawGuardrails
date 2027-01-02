"""One malformed record must not stop the intake form (#1373, #1300, #1307).

Ingest stores a record whatever shape its fields have. Synthetic data only.
"""

import pytest

from r6.redaction import apply_redaction
from r6.sdc.intake import intake_questionnaire
from r6.sdc.populate import (
    MEDICINE_STATUS_UNCLEAR,
    MEDICINE_STATUS_UNCLEAR_URL,
    one_row_per_condition,
    populate_questionnaire,
)
from tests.actions.test_review_flow import (
    ABSENCE_LINE,
    ALLERGY_A,
    CONDITION_A,
    MED_A,
    MED_B,
    PATIENT,
    UNREADABLE_LINE,
    _get,
    _seed,
    _staged_form_fill,
)

ODD = [5, 'x', True, [], {}, [5], [None], [[]], {'coding': 'x'},
       {'coding': None}, {'coding': 5}, {'coding': [5]}, {'coding': [None]},
       {'coding': {'code': 'x'}}, {'coding': [{'code': ['x']}]},
       {'coding': [{'display': 5}]}, {'text': 5}, {'text': ['x']},
       [{'text': 5}], [{'manifestation': 5}],
       [{'manifestation': [5]}], [{'manifestation': [{'coding': 5}]}]]
FIELDS = [(MED_A, 'status'), (MED_A, 'subject'),
          (MED_A, 'medicationCodeableConcept'), (MED_A, 'dosageInstruction'),
          (ALLERGY_A, 'patient'), (ALLERGY_A, 'code'),
          (ALLERGY_A, 'clinicalStatus'), (ALLERGY_A, 'verificationStatus'),
          (ALLERGY_A, 'reaction'), (CONDITION_A, 'subject'),
          (CONDITION_A, 'code'), (CONDITION_A, 'clinicalStatus'),
          (CONDITION_A, 'verificationStatus')]


@pytest.fixture
def page(app, client, tenant_id, tenant_headers, auth_headers):
    """The review page for these records, as text."""
    def _page(*records):
        _seed(app, tenant_id, [PATIENT, *records])
        action_id = _staged_form_fill(client, tenant_headers, auth_headers)
        r = _get(client, auth_headers, action_id)
        assert r.status_code == 200
        return r.get_data(as_text=True)
    return _page


@pytest.mark.parametrize('redacted', [True, False])
@pytest.mark.parametrize('record,field', FIELDS,
                         ids=lambda v: v if isinstance(v, str)
                         else v['resourceType'])
def test_no_shape_of_one_field_stops_the_form(record, field, redacted):
    """MUTATION: read any of these fields without r6/safe_read.py -> red.
    A caller's own `content` on $populate is not redacted first, and what is
    not text is never an answer.
    MUTATION: leave a record out when a status cannot be read -> red."""
    answers = 0
    for odd in ODD:
        rows = [dict(record, **{field: odd})]
        if redacted:
            rows = one_row_per_condition([apply_redaction(rows[0])])
        qr, _ = populate_questionnaire(intake_questionnaire(), PATIENT, rows)
        found = [row for group in qr['item'] for row in group['item']
                 if row['linkId'].endswith('.item')]
        # Whose record it is is read, never guessed.
        left_off = field in ('subject', 'patient')
        assert len(found) == (0 if left_off else 1), odd
        for row in found:
            for leaf in row['item']:
                for answer in leaf.get('answer', []):
                    assert isinstance(answer['valueString'], str), odd
                    answers += 1
    # A record whose name cannot be read may have no answer to look at.
    assert answers or field in ('subject', 'patient', 'code',
                                'medicationCodeableConcept')


def test_the_page_opens_and_keeps_every_allergy(page):
    """The page still lists the good records, and the ones it can only name
    in part. MUTATION: skip an allergy whose code cannot be read -> red."""
    html = page(dict(MED_A, dosageInstruction=5), MED_B,
                dict(ALLERGY_A, code='x', reaction='x'),
                dict(CONDITION_A, clinicalStatus=[5]))
    assert 'name="med-1"' in html and 'name="allergy-0"' in html
    assert 'name="condition-0"' in html and ABSENCE_LINE not in html


@pytest.mark.parametrize('status,extra,listed', [
    (['active'], {}, True), ({}, {}, True),
    # An order not to use a medicine is never shown as one they take, and a
    # flag we cannot read may be one.
    (['active'], {'doNotPerform': True}, False),
    (['active'], {'doNotPerform': 'yes'}, False),
    (['active'], {'doNotPerform': 0}, False),
    ('stopped', {}, False)])
def test_a_medicine_with_an_unreadable_status_is_asked_about(
        page, status, extra, listed):
    """Left off, it would be missing without a word.
    MUTATION: read an unreadable status as not current -> red.
    MUTATION: ignore doNotPerform there -> red."""
    html = page(MED_B, dict(MED_A, status=status, **extra))
    assert ('name="med-1"' in html) is listed


@pytest.mark.parametrize('fields,marked', [
    *(({'status': status}, True) for status in (
        ['stopped'], {'code': 'cancelled'}, 5, None, 'unknown',
        'not-a-status')),
    *(({'intent': intent}, True) for intent in (
        None, 'nonsense', 5, ['order'], {'code': 'order'})),
    ({}, False), ({'status': 'on-hold'}, False),
    *(({'intent': intent}, False) for intent in (
        'original-order', 'reflex-order', 'filler-order', 'instance-order')),
    ({'intent': 'plan', 'reportedBoolean': True}, False)])
def test_populate_says_which_medicine_may_not_be_current(
        app, client, tenant_id, tenant_headers, fields, marked):
    """$populate asks nobody "Still taking?", and its answer reaches a model
    under "Current medications". MUTATION: leave the mark out -> red.
    MUTATION: mark every medicine -> red.
    MUTATION: read the status alone -> red."""
    _seed(app, tenant_id, [PATIENT, dict(
        MED_A, **{'status': 'active', 'intent': 'order', **fields})])
    r = client.post(
        '/r6/fhir/Questionnaire/$populate', headers=tenant_headers,
        json={'resourceType': 'Parameters', 'parameter': [
            {'name': 'questionnaire', 'resource': intake_questionnaire()},
            {'name': 'subject', 'valueReference': {
                'reference': 'Patient/test-patient-1'}}]})
    qr = r.get_json()['parameter'][0]['resource']
    [row] = [row for group in qr['item'] for row in group['item']
             if row['linkId'] in ('medications.item',
                                  'medications-paused.item')]
    said = [ext['valueString'] for ext in row['extension']
            if ext['url'] == MEDICINE_STATUS_UNCLEAR_URL]
    assert said == ([MEDICINE_STATUS_UNCLEAR] if marked else [])


@pytest.mark.parametrize('ref', [5, 'Patient/test-patient-1', ['x'],
                                 {'reference': ['Patient/test-patient-1']}])
def test_a_record_with_an_unreadable_patient_is_not_guessed_onto_this_one(
        page, ref):
    """MUTATION: treat an unreadable reference as a match -> red."""
    html = page(MED_A, dict(ALLERGY_A, patient=ref))
    assert 'name="med-0"' in html and 'name="allergy-0"' not in html
    assert UNREADABLE_LINE in html and ABSENCE_LINE not in html
    qr, _ = populate_questionnaire(intake_questionnaire(), PATIENT, [
        dict(ALLERGY_A, patient=ref)])
    [group] = [g for g in qr['item'] if g['linkId'] == 'allergies']
    assert [i['linkId'] for i in group['item']] == [
        'allergies.no-known-allergies']


A1C = {'system': 'http://loinc.org', 'code': '4548-4'}
READING = {'resourceType': 'Observation', 'id': 'obs-a', 'status': 'final',
           'code': {'coding': [A1C]}, 'effectiveDateTime': '2026-01-15',
           'subject': {'reference': 'Patient/test-patient-1'},
           'valueQuantity': {'value': 7, 'unit': '%'}}


@pytest.mark.parametrize('record,field', [
    (MED_A, 'subject'), (MED_A, 'medicationCodeableConcept'),
    (ALLERGY_A, 'patient'), (ALLERGY_A, 'code'), (CONDITION_A, 'subject'),
    (CONDITION_A, 'code'), (READING, 'subject'), (READING, 'code'),
    (READING, 'effectiveDateTime')],
    ids=lambda v: v if isinstance(v, str) else v['resourceType'])
def test_no_stored_shape_stops_populate(
        app, client, tenant_id, tenant_headers, record, field):
    """$populate reads the same records from the store, and matches readings
    by code when a questionnaire asks for one. All the odd shapes are stored
    at once, beside one good record of each kind.
    MUTATION: read the stored patient reference as it is -> red.
    MUTATION: read a reading's code or date as it is -> red."""
    odd = [dict(record, id='odd-%d' % i, **{field: shape})
           for i, shape in enumerate(ODD)
           # Dates sort as text, so 'x' is the newest reading; not a crash.
           if (field, shape) != ('effectiveDateTime', 'x')]
    _seed(app, tenant_id, [PATIENT, MED_B, ALLERGY_A, CONDITION_A, READING,
                           *odd])
    form = intake_questionnaire()
    form['item'].append({'linkId': 'a1c', 'type': 'quantity', 'code': [A1C]})
    r = client.post(
        '/r6/fhir/Questionnaire/$populate', headers=tenant_headers,
        json={'resourceType': 'Parameters', 'parameter': [
            {'name': 'questionnaire', 'resource': form},
            {'name': 'subject', 'valueReference': {
                'reference': 'Patient/test-patient-1'}}]})
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    for good in ('MedicationRequest/med-b', 'AllergyIntolerance/allergy-a',
                 'Condition/cond-a', 'Observation/obs-a'):
        assert good in body, good


@pytest.mark.parametrize('value', [
    {'valueCodeableConcept': 5}, {'valueCodeableConcept': 'x'},
    {'valueCodeableConcept': None}, {'valueCodeableConcept': {'text': 5}},
    {'valueString': 5}, {'valueString': ['x']}, {'valueQuantity': 'x'},
    {'valueQuantity': {'value': '7'}}, {'valueQuantity': {'unit': '%'}},
    {'valueQuantity': {'value': True}},
    {'valueQuantity': {'value': 7, 'comparator': ['<']}},
    {'valueQuantity': {'value': 7, 'unit': 5}}], ids=str)
def test_a_reading_whose_value_cannot_be_read_gives_no_answer(value):
    """MUTATION: read valueCodeableConcept as it is -> red.
    MUTATION: read valueString as it is -> red.
    MUTATION: read valueQuantity as it is, or its number, or its unit and
    comparator -> red."""
    reading = {k: v for k, v in READING.items() if k != 'valueQuantity'}
    form = {'resourceType': 'Questionnaire', 'item': [
        {'linkId': 'a1c', 'type': 'string', 'code': [A1C]}]}
    qr, issues = populate_questionnaire(
        form, PATIENT, [dict(reading, **value)])
    assert 'answer' not in qr['item'][0] and issues == [{'linkId': 'a1c'}]


def test_a_code_the_store_holds_as_a_list_matches_nothing():
    """A caller's own `content` is not redacted first.
    MUTATION: keep the wanted codes in a set -> red."""
    form = {'resourceType': 'Questionnaire', 'item': [
        {'linkId': 'a1c', 'type': 'quantity', 'code': [A1C]}]}
    odd = dict(READING, id='odd', code={'coding': [dict(A1C, code=['x'])]})
    qr, _ = populate_questionnaire(form, PATIENT, [odd, READING])
    assert qr['item'][0]['answer'][0]['valueQuantity']['value'] == 7
