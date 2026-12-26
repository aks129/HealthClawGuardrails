"""A medicine order that names its medicine by reference, through the check-in
and ktc exports.

Real portal feeds send MedicationRequest with a `medicationReference` to a
stored Medication and no inline code. The export dropped the reference as
dangling, so every such order stayed home. It now carries the Medication's
codes. Synthetic data only.
"""

import json

import pytest

from tests import checkin_fixtures as f

TYPES = ['MedicationRequest', 'Patient']
RXNORM = 'http://www.nlm.nih.gov/research/umls/rxnorm'


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', f.MINT_SECRET)
    monkeypatch.setenv('KTC_EXPORT_ENABLED', 'true')


def _order(rid='rx-1', ref='Medication/med-1', **over):
    return {'resourceType': 'MedicationRequest', 'id': rid,
            'status': 'active', 'intent': 'order',
            'medicationReference': {'reference': ref,
                                    'display': f.CANARY_DISPLAY},
            'subject': {'reference': f'Patient/{f.PT}'}, **over}


def _medication(**over):
    return {'resourceType': 'Medication', 'id': 'med-1', 'code': {
        'text': f.CANARY_DISPLAY,
        'coding': [{'system': RXNORM, 'code': '314076',
                    'display': f.CANARY_DISPLAY}]}, **over}


def _export(client):
    return f.export(client, f.token(client, TYPES), TYPES)


def _held(resp):
    return json.loads(resp.headers.get('X-Records-Held', '{}'))


@pytest.mark.parametrize('claimed', [False, True])
def test_the_order_goes_with_the_medications_codes_and_our_label(
        app, client, claimed):
    over = {'meta': f.claim('us-core-medicationrequest')} if claimed else {}
    f.seed(app, f.patient(), _order(**over), _medication())
    resp = _export(client)
    assert resp.status_code == 200
    [order] = f.resources(resp, 'MedicationRequest')
    assert order['medicationCodeableConcept'] == {
        'coding': [{'system': RXNORM, 'code': '314076'}],
        'text': 'Lisinopril 10 mg'}
    assert 'medicationReference' not in order
    # The Medication itself was not asked for, and no upstream word leaves.
    assert f.resources(resp, 'Medication') == []
    assert f.CANARY_DISPLAY not in resp.get_data(as_text=True)
    assert _held(resp) == {}


def test_ktc_carries_it_too(app, client):
    f.seed(app, f.patient(), _order(), _medication())
    tok = client.post('/r6/fhir/internal/step-up-token', json={
        'tenant_id': f.TENANT, 'purpose': 'ktc', 'resource_types': TYPES},
        headers={'X-Tenant-Id': f.TENANT,
                 'X-Internal-Secret': f.MINT_SECRET}).get_json()['token']
    resp = f.export(client, tok, TYPES, profile='ktc')
    [order] = f.resources(resp, 'MedicationRequest')
    assert order['medicationCodeableConcept']['coding'][0]['code'] == '314076'


@pytest.mark.parametrize('medication', [
    None,
    _medication(status='entered-in-error'),
    _medication(modifierExtension=[{'url': 'https://ehr.example/not'}]),
    _medication(code={'text': f.CANARY_DISPLAY}),
    _medication(code='a string'),
    _medication(code={'coding': [{'system': 'urn:oid:1.2.3',
                                  'code': 'LOCAL-1'}]}),
])
def test_an_order_whose_medicine_cannot_be_read_stays_home(
        app, client, medication):
    f.seed(app, f.patient(), _order(), *([medication] if medication else []))
    resp = _export(client)
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == {'MedicationRequest': {'no-standard-code': 1}}
    assert f.CANARY_DISPLAY not in resp.get_data(as_text=True)


def test_another_tenants_medication_is_never_read(app, client):
    f.seed(app, f.patient(), _order())
    f.seed(app, _medication(), tenant=f.OTHER_TENANT)
    assert f.resources(_export(client), 'MedicationRequest') == []


@pytest.mark.parametrize('ref', ['Medication/', 'Medication/med-1/x',
                                 'Organization/med-1', '#med-1', 7, None])
def test_a_reference_that_is_not_plainly_a_medication_stays_home(
        app, client, ref):
    f.seed(app, f.patient(), _order(ref=ref), _medication())
    resp = _export(client)
    assert resp.status_code == 200
    assert f.resources(resp, 'MedicationRequest') == []


def test_an_inline_code_is_not_replaced_by_the_reference(app, client):
    f.seed(app, f.patient(), _medication(), _order(medicationCodeableConcept={
        'coding': [{'system': RXNORM, 'code': '7980'}]}))
    [order] = f.resources(_export(client), 'MedicationRequest')
    assert order['medicationCodeableConcept']['coding'][0]['code'] == '7980'
