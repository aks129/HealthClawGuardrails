"""A medicine order that names its medicine by reference, through the check-in
and ktc exports.

Some portal feeds send MedicationRequest with a `medicationReference` to a
stored Medication and no inline code. The export dropped the reference as
dangling, so every such order stayed home. It now carries the Medication's
codes. Synthetic data only.
"""

import json

import pytest

from models import db
from r6.models import R6Resource
from tests import checkin_fixtures as f
from tests.test_ehr_sandbox_pull import (epic_medication,
                                         epic_medication_request)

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


#: One order, looked at and kept home: not skipped, and not sent uncoded.
KEPT_HOME = {'MedicationRequest': {'no-standard-code': 1}}


@pytest.mark.parametrize('claimed', [False, True])
def test_the_order_goes_with_the_medications_codes_and_our_label(
        app, client, claimed):
    """MUTATION: drop the `if medicine:` swap in collect -> red."""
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
    """MUTATION: drop the `if medicine:` swap in collect -> red."""
    f.seed(app, f.patient(), _order(), _medication())
    tok = client.post('/r6/fhir/internal/step-up-token', json={
        'tenant_id': f.TENANT, 'purpose': 'ktc', 'resource_types': TYPES},
        headers={'X-Tenant-Id': f.TENANT,
                 'X-Internal-Secret': f.MINT_SECRET}).get_json()['token']
    resp = f.export(client, tok, TYPES, profile='ktc')
    [order] = f.resources(resp, 'MedicationRequest')
    assert order['medicationCodeableConcept']['coding'][0]['code'] == '314076'
    assert 'medicationReference' not in order
    assert f.CANARY_DISPLAY not in resp.get_data(as_text=True)


@pytest.mark.parametrize('medication, reason', [
    (None, 'no-standard-code'),
    (_medication(status='entered-in-error'), 'entered-in-error'),
    (_medication(modifierExtension=[{'url': 'https://ehr.example/not'}]),
     'unknown-modifier'),
    (_medication(status=5), 'malformed-status'),
    (_medication(code={'text': f.CANARY_DISPLAY}), 'no-standard-code'),
    (_medication(code='a string'), 'no-standard-code'),
    (_medication(code={'coding': [{'system': 'urn:oid:1.2.3',
                                   'code': 'LOCAL-1'}]}), 'no-standard-code'),
])
def test_an_order_whose_medicine_cannot_be_read_stays_home(
        app, client, medication, reason):
    """MUTATION: drop `or withdrawn` in collect -> red."""
    f.seed(app, f.patient(), _order(), *([medication] if medication else []))
    resp = _export(client)
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == {'MedicationRequest': {reason: 1}}
    assert f.CANARY_DISPLAY not in resp.get_data(as_text=True)


def test_a_modifier_on_the_reference_still_holds_the_order(app, client):
    """MUTATION: swap the medicine in before status_hold reads the order ->
    red."""
    order = _order()
    order['medicationReference']['modifierExtension'] = [
        {'url': 'https://ehr.example/not'}]
    f.seed(app, f.patient(), order, _medication())
    resp = _export(client)
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == {'MedicationRequest': {'unknown-modifier': 1}}


def test_a_stray_reference_on_another_type_pulls_no_medicine(app, client):
    """MUTATION: drop the resourceType check in _medication_id -> red."""
    f.seed(app, f.patient(), _medication(), dict(
        f.condition(), medicationReference={'reference': 'Medication/med-1'}))
    types = ['Condition', 'Patient']
    resp = f.export(client, f.token(client, types), types)
    [condition] = f.resources(resp, 'Condition')
    assert 'medicationCodeableConcept' not in condition
    assert '314076' not in resp.get_data(as_text=True)


@pytest.mark.parametrize('broken, held', [
    ({'medicationReference': 'Medication/med-1'}, KEPT_HOME),
    ({'subject': f'Patient/{f.PT}'}, {}),
])
def test_a_misshapen_order_does_not_stop_the_others(
        app, client, broken, held):
    """MUTATION: drop the isinstance check on the reference, or on the
    subject -> red."""
    f.seed(app, f.patient(), _medication(), _order(),
           {**_order(), 'id': 'rx-broken', **broken})
    resp = _export(client)
    [order] = f.resources(resp, 'MedicationRequest')
    assert order['id'] != 'rx-broken'
    assert _held(resp) == held


def test_a_claimed_order_goes_with_a_code_outside_rxnorm(app, client):
    """MUTATION: no swap -> red."""
    f.seed(app, f.patient(),
           _order(meta=f.claim('us-core-medicationrequest')),
           _medication(code={'coding': [{'system': 'urn:oid:1.2.3',
                                         'code': 'M-1'}]}))
    [order] = f.resources(_export(client), 'MedicationRequest')
    [coding] = order['medicationCodeableConcept']['coding']
    assert (coding['system'], coding['code']) == ('urn:oid:1.2.3', 'M-1')


def test_an_epic_shaped_pair_goes(app, client):
    """Dotted ids, a requester outside the bundle, words beside the code.

    MUTATION: no swap -> red."""
    f.seed(app, f.patient(), epic_medication_request(f.PT), epic_medication())
    resp = _export(client)
    [order] = f.resources(resp, 'MedicationRequest')
    assert order['medicationCodeableConcept']['coding'] == [
        {'system': RXNORM, 'code': '197361'}]
    assert 'CANARY' not in resp.get_data(as_text=True)


def test_another_tenants_medication_is_never_read(app, client):
    """MUTATION: drop the tenant filter in _medicine_codes -> red."""
    f.seed(app, f.patient(), _order())
    f.seed(app, _medication(), tenant=f.OTHER_TENANT)
    resp = _export(client)
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == KEPT_HOME


def test_a_deleted_medication_is_never_read(app, client):
    """MUTATION: drop the is_deleted filter in _medicine_codes -> red."""
    f.seed(app, f.patient(), _order(), _medication())
    with app.app_context():
        R6Resource.query.filter_by(resource_type='Medication').update(
            {'is_deleted': True})
        db.session.commit()
    resp = _export(client)
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == KEPT_HOME


def test_a_sentence_in_the_code_never_leaves(app, client):
    """On an order that claims its profile, so the RxNorm check is not what
    stops it. MUTATION: `medication.get('code')` whole, not _codes_only ->
    red."""
    f.seed(app, f.patient(),
           _order(meta=f.claim('us-core-medicationrequest')),
           _medication(code={'coding': [{
               'system': RXNORM, 'code': 'Given to Petronella by her sister'}]}))
    resp = _export(client)
    assert 'Petronella' not in resp.get_data(as_text=True)
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == KEPT_HOME


@pytest.mark.parametrize('ref', ['Medication/', 'Medication/med-1/x',
                                 'Organization/med-1', '#med-1', 7, None])
def test_a_reference_that_is_not_plainly_a_medication_stays_home(
        app, client, ref):
    """MUTATION: drop the type check in _medication_id -> red."""
    f.seed(app, f.patient(), _order(ref=ref), _medication())
    resp = _export(client)
    assert resp.status_code == 200
    assert f.resources(resp, 'MedicationRequest') == []
    assert _held(resp) == KEPT_HOME


def test_an_inline_code_is_not_replaced_by_the_reference(app, client):
    """MUTATION: drop the medicationCodeableConcept check in _medication_id
    -> red."""
    f.seed(app, f.patient(), _medication(), _order(medicationCodeableConcept={
        'coding': [{'system': RXNORM, 'code': '7980'}]}))
    [order] = f.resources(_export(client), 'MedicationRequest')
    assert order['medicationCodeableConcept']['coding'][0]['code'] == '7980'
