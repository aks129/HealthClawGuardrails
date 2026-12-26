"""A diabetes entry that was ruled out, or filed by mistake, never starts the
A1c rule (#1308). Synthetic data only."""

import json

import pytest

from r6.caregaps.evaluate import evaluate_care_gaps
from tests.test_caregaps_routes import _resp_param, _seed_patient, _store

pytestmark = pytest.mark.extension

VERIFICATION = 'http://terminology.hl7.org/CodeSystem/condition-ver-status'
CODES = [('http://hl7.org/fhir/sid/icd-10-cm', 'E11.9'),
         ('http://snomed.info/sct', '44054006')]
NOT_FOUND = 'no diabetes diagnosis found in your connected records'


def _said(*codes):
    return {'coding': [{'system': VERIFICATION, 'code': c} for c in codes]}


def _diabetes(code, rid='dm', **fields):
    return {'resourceType': 'Condition', 'id': rid,
            'subject': {'reference': 'Patient/p1'},
            'code': {'coding': [{'system': code[0], 'code': code[1]}]},
            **fields}


def _a1c(*conditions):
    [row] = [r for r in evaluate_care_gaps(
        {'resourceType': 'Patient', 'gender': 'male',
         'birthDate': '1968-05-01'}, conditions=list(conditions),
        as_of='2026-07-01') if r['rule_id'] == 'diabetes-a1c']
    return row


@pytest.mark.parametrize('code', CODES, ids=lambda c: c[1])
@pytest.mark.parametrize('said', ['refuted', 'entered-in-error'])
def test_it_does_not_start_the_a1c_rule(code, said):
    """MUTATION: drop either status -> red."""
    row = _a1c(_diabetes(code, verificationStatus=_said(said)))
    assert row['status'] == 'not_applicable' and row['note'] == NOT_FOUND


@pytest.mark.parametrize('code', CODES, ids=lambda c: c[1])
@pytest.mark.parametrize('said', ['refuted', 'entered-in-error'])
@pytest.mark.parametrize('first', [0, 1])
def test_a_confirmed_one_beside_it_still_does(code, said, first):
    """In either order. MUTATION: stop at the ruled-out entry -> red."""
    both = [_diabetes(code, verificationStatus=_said(said)),
            _diabetes(code, 'dm2', verificationStatus=_said('confirmed'))]
    assert _a1c(both[first], both[1 - first])['status'] == 'due'


@pytest.mark.parametrize('code', CODES, ids=lambda c: c[1])
@pytest.mark.parametrize('fields', [{}] + [
    {'verificationStatus': v} for v in (
        None, 5, 'refuted', [], ['refuted'], {}, {'coding': None},
        {'coding': 'x'}, {'coding': [5]}, {'coding': [{'code': ['refuted']}]},
        _said('confirmed'), _said('unconfirmed'), _said('provisional'),
        _said('differential'))], ids=repr)
def test_no_status_or_one_we_cannot_read_still_counts(code, fields):
    """MUTATION: read the status without r6/safe_read.py -> red.
    MUTATION: need a confirmed one -> red."""
    assert _a1c(_diabetes(code, **fields))['status'] == 'due'


@pytest.mark.parametrize('said,told', [('refuted', False),
                                       ('entered-in-error', False),
                                       ('confirmed', True)])
def test_the_person_is_told_of_an_a1c_only_for_a_real_diagnosis(
        app, client, tenant_id, tenant_headers, said, told):
    """The stored record, read back through $care-gaps."""
    _seed_patient(app, tenant_id)
    _store(app, _diabetes(CODES[0], verificationStatus=_said(said)),
           tenant_id)
    r = client.get('/r6/fhir/Patient/$care-gaps?subject=Patient/p1',
                   headers=tenant_headers)
    assert r.status_code == 200
    lines = _resp_param(r.get_json(), 'consumerSummary')['valueString']
    assert ('a1c' in json.dumps(json.loads(lines)['lines']).lower()) is told


@pytest.mark.parametrize('said,listed', [
    ('refuted', False), ('entered-in-error', False), ('unconfirmed', True),
    ('provisional', True), ('differential', True), ('confirmed', True)])
def test_the_visit_briefs_two_sections_agree(
        app, client, tenant_id, tenant_headers, said, listed):
    """The problem list and the screenings are filtered by different code.
    MUTATION: drop or add a status in either one alone -> red."""
    _seed_patient(app, tenant_id)
    _store(app, _diabetes(
        CODES[0], verificationStatus=_said(said), clinicalStatus={
            'coding': [{'code': 'active'}]}), tenant_id)
    r = client.get('/r6/fhir/AppointmentBrief', headers=tenant_headers)
    assert r.status_code == 200
    shown = {ext['url'].rsplit('/', 1)[-1]: [
        json.loads(p['valueString']) for p in ext['extension']
        if p['url'] == 'field'] for ext in r.get_json()['extension']}
    assert len(shown['brief-section-problems']) == listed
    gaps = json.dumps(shown['brief-section-care-gaps']).lower()
    assert 'cholesterol' in gaps  # the rules did run
    assert ('a1c' in gaps) is listed
