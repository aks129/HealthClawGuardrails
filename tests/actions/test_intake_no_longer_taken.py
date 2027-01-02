"""A medicine the person answers "Not anymore" about is not a current one
(#1382). The page, the stored answers and the clinic's PDF say the same.
Synthetic data only.
"""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from models import db
from r6.actions.confirmations import ACTION_APPROVAL_AUDIENCE
from r6.actions.models import ProposedAction
from r6.models import R6Resource
from r6.sdc.extract import extract_resources
from r6.sdc.intake import intake_questionnaire
from r6.sdc.pdf import (
    MEDICINES_LEFT_OFF,
    NONE_MARKED_CURRENT,
    STOPPED_NO_DATE,
)
from r6.sdc.populate import POPULATED_ROW_SOURCE_URL, populate_questionnaire
from r6.stepup import generate_step_up_token
from tests.actions.test_intake_left_off_medicines import DO_NOT, _order
from tests.actions.test_review_flow import (
    MED_A,
    MED_B,
    PATIENT,
    _get,
    _person,
    _post,
    _seed,
    _staged_form_fill,
)
from tests.approval_helpers import bound_operation
from tests.test_redaction_probes_multistep import pdf_text

CURRENT = 'Current medications'
# As the PDF writes brackets.
STOPPED = (r'Medications the patient says they no longer take '
           r'\(please verify\)')
NEXT = 'Allergies'
PAGE_SAYS = ('"Not anymore" goes on the form as a medication no longer taken. '
             '"Remove" leaves it off the form.')


@pytest.fixture
def review(app, client, tenant_id, tenant_headers, auth_headers, monkeypatch):
    """Answer for metformin (0) and lisinopril (1); return the page, the
    stored answers by section, and the text of the PDF by section."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')

    def _review(first, second, *more):
        _seed(app, tenant_id, [PATIENT, MED_A, MED_B, *more])
        action_id = _staged_form_fill(client, tenant_headers, auth_headers)
        html = _get(client, auth_headers, action_id).get_data(as_text=True)
        r = _post(client, _person(client, auth_headers, action_id), action_id,
                  {'med-0': first, 'med-1': second, 'nka': 'true'})
        assert r.status_code == 200, r.get_data(as_text=True)
        r = client.post(
            '/r6/actions/%s/confirm' % action_id, json={}, headers={
                **auth_headers, 'X-Step-Up-Token': generate_step_up_token(
                    tenant_id, audience=ACTION_APPROVAL_AUDIENCE,
                    operation=bound_operation(client.application, action_id))})
        assert r.get_json()['status'] == 'completed', r.get_data(as_text=True)
        with app.app_context():
            action = db.session.get(ProposedAction, action_id)
            stored = json.loads(R6Resource.query.filter_by(
                id=action.payload['reviewed_qr_id']).one().resource_json)
            url = urlparse(json.loads(action.outcome_summary)['delivery_link'])
        pdf = client.get(url.path, query_string={
            k: v[0] for k, v in parse_qs(url.query).items()})
        assert pdf.status_code == 200
        return (html, {g['linkId']: g for g in stored['item']},
                ' '.join(pdf_text(pdf.data).split()))
    return _review


def _between(text, start, end):
    assert text.count(start) == 1, (start, text)
    return text.split(start)[1].split(end)[0]


def test_not_anymore_is_listed_apart_and_not_as_current(review):
    """MUTATION: keep it with the current ones -> red.
    MUTATION: leave it off the form -> red.
    MUTATION: print its blank dose -> red."""
    _, stored, pdf = review('yes', 'no')
    current = json.dumps(stored['medications'])
    assert 'etformin' in current and 'isinopril' not in current
    [row] = stored['medications-no-longer-taken']['item']
    assert row['linkId'] == 'medications-no-longer-taken.item'
    [name] = row['item']
    assert name['linkId'] == 'medications-no-longer-taken.item.name'
    assert 'isinopril' in name['answer'][0]['valueString']
    # Which record it came from, as a current row says.
    assert [e['valueReference']['reference'] for e in row['extension']
            if e['url'] == POPULATED_ROW_SOURCE_URL] == [
        'MedicationRequest/%s' % MED_B['id']]

    taking = _between(pdf, CURRENT, STOPPED)
    assert 'etformin' in taking and 'isinopril' not in taking
    stopped = _between(pdf, STOPPED, NEXT)
    assert 'isinopril' in stopped and 'etformin' not in stopped
    assert 'Dose' not in stopped
    assert stopped.strip().endswith(STOPPED_NO_DATE)


def test_one_the_person_stopped_is_not_called_an_order_not_to_use(review):
    """The sentence under the current list says what kind each missing order
    is. A medicine answered "Not anymore" is missing too, is none of those
    kinds, and is printed next (#1386).
    MUTATION: say only that some medicines are not in the list -> red."""
    _, _, pdf = review('yes', 'no', _order(**DO_NOT))
    assert MEDICINES_LEFT_OFF in _between(pdf, CURRENT, STOPPED)
    assert 'the patient was not asked about them' in MEDICINES_LEFT_OFF
    assert 'isinopril' in _between(pdf, STOPPED, NEXT)


def test_when_none_is_still_taken_the_current_list_names_none(review):
    """And nobody is said to take no medicines: that is its own answer.
    MUTATION: print nothing under the empty current list -> red."""
    _, stored, pdf = review('no', 'no')
    assert stored['medications']['item'] == []
    assert len(stored['medications-no-longer-taken']['item']) == 2
    stopped = _between(pdf, STOPPED, NEXT)
    assert 'etformin' in stopped and 'isinopril' in stopped
    assert NONE_MARKED_CURRENT in _between(pdf, CURRENT, STOPPED)
    assert 'no current medications' not in pdf


@pytest.mark.parametrize('second', ['yes', 'remove'])
def test_the_other_answers_put_nothing_there(review, second):
    """MUTATION: read "Remove" as "Not anymore" -> red."""
    _, stored, pdf = review('yes', second)
    assert 'etformin' in pdf
    assert 'medications-no-longer-taken' not in stored and STOPPED not in pdf
    assert ('isinopril' in pdf) is (second == 'yes')
    assert ('isinopril' in json.dumps(stored)) is (second == 'yes')


def test_nothing_is_extracted_from_it(review):
    """MUTATION: give the name a `definition` the engine reads -> red."""
    _, stored, _ = review('yes', 'no')
    section = stored['medications-no-longer-taken']
    assert 'isinopril' in json.dumps(section)
    # No subject: with one, the engine makes no entry at all (#572).
    bundle = extract_resources(
        {'resourceType': 'QuestionnaireResponse', 'status': 'completed',
         'item': [stored['demographics'], section]}, intake_questionnaire())
    assert [e['resource']['resourceType'] for e in bundle['entry']] == [
        'Patient']
    assert 'isinopril' not in json.dumps(bundle)


def test_the_page_says_what_each_answer_does(review):
    """MUTATION: drop the sentence -> red."""
    html, _, _ = review('yes', 'no')
    assert PAGE_SAYS in ' '.join(html.split()).replace('&#34;', '"')


def test_only_the_person_can_say_it():
    """$populate asks nobody, so its answer has no such section, not even a
    blank row that reads as one more medicine.
    MUTATION: let $populate walk the section -> red."""
    qr, _ = populate_questionnaire(intake_questionnaire(), PATIENT,
                                   [MED_A, MED_B])
    assert 'etformin' in json.dumps(qr)
    assert 'medications-no-longer-taken' not in json.dumps(qr)
