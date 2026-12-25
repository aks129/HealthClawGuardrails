"""One malformed record must not stop the intake form, and no record that is
not plainly this person's may reach it (#1307). Synthetic data only."""
import json

import pytest
from reportlab.platypus import SimpleDocTemplate

from r6.models import R6Resource
from r6.sdc.intake import intake_questionnaire
from r6.sdc.pdf import MEDICINES_LEFT_OFF, render_questionnaire_response_pdf
from r6.sdc.populate import MEDICINES_LEFT_OFF_URL, populate_questionnaire
from tests.actions.test_intake_odd_medicines import (  # noqa: F401  (page)
    _order,
    _rows,
    page,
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
    _person,
    _post,
    _seed,
    _staged_form_fill,
)

LEFT_OFF = 'id="records-left-off"'
OTHER = {'resourceType': 'Patient', 'id': 'other-person',
         'name': [{'family': 'Elsewhere', 'given': ['Pat']}]}
#: Present, missing or unparseable: none names a patient we can read.
UNREADABLE_REFS = [5, 'Patient/test-patient-1', ['x'], None, {},
                   {'reference': 5}, {'reference': ['Patient/test-patient-1']},
                   {'reference': 'Group/test-patient-1'},
                   {'reference': 'https://ehr.example/Patient/x'},
                   {'display': 'John Smith'}]


@pytest.mark.parametrize('odd', [5, 'x', {}, [], [5], [None], [{'text': 5}],
                                 [{'text': ['x']}]], ids=repr)
def test_malformed_directions_or_reactions_keep_the_row(page, odd):  # noqa: F811
    _, html = page(dict(MED_A, dosageInstruction=odd),
                   dict(ALLERGY_A, reaction=odd), CONDITION_A)
    assert len(_rows(html)) == 1
    assert 'allergy-0' in html and 'condition-0' in html


@pytest.mark.parametrize('odd', [5, 'x', [5], [{'coding': 5}]], ids=repr)
def test_malformed_manifestations_keep_the_row(page, odd):  # noqa: F811
    _, html = page(dict(ALLERGY_A, reaction=[{'manifestation': odd}]))
    assert 'allergy-0' in html


@pytest.mark.parametrize('ref', UNREADABLE_REFS, ids=repr)
def test_a_record_whose_patient_we_cannot_read_is_left_off_and_said(
        page, ref):  # noqa: F811
    """Not guessed onto this person, and never "none found" above the box
    that says there are no allergies."""
    _, html = page(MED_A, dict(MED_B, subject=ref),
                   dict(ALLERGY_A, patient=ref),
                   dict(CONDITION_A, subject=ref))
    assert len(_rows(html)) == 1 and 'etformin' in _rows(html)[0]
    assert 'isinopril' not in html and 'enicillin' not in html
    assert 'condition-0' not in html
    assert UNREADABLE_LINE in html and ABSENCE_LINE not in html


def test_another_persons_records_never_reach_the_form_and_it_says_so(
        app, client, tenant_id, tenant_headers, auth_headers):
    ref = {'reference': 'Patient/other-person'}
    _seed(app, tenant_id, [
        PATIENT, OTHER, MED_A, dict(MED_B, subject=ref),
        dict(ALLERGY_A, patient=ref), dict(CONDITION_A, subject=ref)])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers,
                                  subject_ref='Patient/test-patient-1')
    html = _get(client, auth_headers, action_id).get_data(as_text=True)
    assert len(_rows(html)) == 1
    for word in ('isinopril', 'enicillin', 'diabetes', 'Elsewhere',
                 'condition-0'):
        assert word not in html
    assert LEFT_OFF in html
    assert 'they are not marked as yours' in ' '.join(html.split())


def test_nothing_is_said_when_nothing_was_left_off(page):  # noqa: F811
    _, html = page(MED_A, ALLERGY_A)
    assert LEFT_OFF not in html and UNREADABLE_LINE not in html


@pytest.mark.parametrize('ref', [5, None, {'reference': 'x'}], ids=repr)
def test_an_observation_with_no_patient_does_not_call_the_record_unread(
        page, ref):  # noqa: F811
    _, html = page(MED_A, {
        'resourceType': 'Observation', 'id': 'obs', 'status': 'final',
        'subject': ref})
    assert LEFT_OFF in html and UNREADABLE_LINE not in html


def _stored(app, client, auth_headers, tenant_id, action_id):
    r = _post(client, _person(client, auth_headers, action_id), action_id,
              {'med-0': 'yes', 'nka': 'true'})
    assert r.status_code == 200, r.get_data(as_text=True)
    with app.app_context():
        return json.loads(R6Resource.query.filter_by(
            resource_type='QuestionnaireResponse',
            tenant_id=tenant_id).one().resource_json)


def _printed(response, monkeypatch):
    """Every line the PDF writer lays out, in order."""
    lines = []
    build = SimpleDocTemplate.build

    def spy(self, elems, *args, **kwargs):
        lines.extend(e.getPlainText() for e in elems
                     if hasattr(e, 'getPlainText'))
        return build(self, elems, *args, **kwargs)
    monkeypatch.setattr(SimpleDocTemplate, 'build', spy)
    assert render_questionnaire_response_pdf(
        response, questionnaire=intake_questionnaire()).startswith(b'%PDF')
    return '\n'.join(lines)


@pytest.mark.parametrize('odd', [
    _order(flag=True), _order(status=['active']), _order(status='unknown'),
    dict(_order(), subject=5)],
    ids=['not-to-use', 'unreadable', 'unknown', 'no-patient'])
def test_the_finished_form_asks_the_clinic_to_check_and_names_nothing(
        app, client, tenant_id, auth_headers, page, odd,  # noqa: F811
        monkeypatch):
    action_id, _ = page(MED_A, odd)
    stored = _stored(app, client, auth_headers, tenant_id, action_id)
    assert stored['extension'] == [
        {'url': MEDICINES_LEFT_OFF_URL, 'valueBoolean': True}]
    text = _printed(stored, monkeypatch)
    assert text.count(MEDICINES_LEFT_OFF) == 1
    assert 'isinopril' not in text and 'etformin' in text


@pytest.mark.parametrize('other', [
    _order(status='stopped'),
    dict(_order(), subject={'reference': 'Patient/other-person'})],
    ids=['stopped', 'another-person'])
def test_the_finished_form_says_nothing_when_no_medicine_of_theirs_was_left_off(
        app, client, tenant_id, auth_headers, page, other,  # noqa: F811
        monkeypatch):
    action_id, _ = page(MED_A, other)
    stored = _stored(app, client, auth_headers, tenant_id, action_id)
    assert 'extension' not in stored
    assert MEDICINES_LEFT_OFF not in _printed(stored, monkeypatch)


@pytest.mark.parametrize('ref', UNREADABLE_REFS, ids=repr)
def test_populate_answers_and_leaves_the_record_off(
        app, client, tenant_id, auth_headers, page, ref):  # noqa: F811
    page(MED_A, dict(MED_B, subject=ref))
    r = client.post(
        '/r6/fhir/Questionnaire/$populate',
        headers=auth_headers, json={
            'resourceType': 'Parameters', 'parameter': [
                {'name': 'questionnaire', 'resource': intake_questionnaire()},
                {'name': 'subject', 'valueReference': {
                    'reference': 'Patient/test-patient-1'}}]})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_data(as_text=True)
    assert 'etformin' in body and 'isinopril' not in body


@pytest.mark.parametrize('odd', [5, ['x'], {'a': 'b'}], ids=repr)
def test_populate_never_fills_an_answer_with_something_that_is_not_text(odd):
    """A caller's own `content` is not redacted first, so an odd `text`
    reaches the reader."""
    qr, _ = populate_questionnaire(intake_questionnaire(), PATIENT, [
        dict(MED_A, medicationCodeableConcept={'text': odd},
             dosageInstruction=[{'text': odd}])])
    [meds] = [g for g in qr['item'] if g['linkId'] == 'medications']
    [row] = [i for i in meds['item'] if i['linkId'] == 'medications.item']
    assert [leaf.get('answer') for leaf in row['item']] == [None, None]
