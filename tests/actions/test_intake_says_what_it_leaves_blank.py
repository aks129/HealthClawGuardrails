"""What the clinic's form says of a medicine it cannot name or give the dose
of, and of an empty list (#1393). A bare dash reads as "none on record".
Synthetic data only.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

import pytest

from models import db
from r6.actions.confirmations import ACTION_APPROVAL_AUDIENCE
from r6.actions.models import ProposedAction
from r6.models import R6Resource
from r6.sdc.pdf import (
    DOSE_NOT_SHOWN,
    MEDICINES_LEFT_OFF,
    NAME_NOT_SHOWN,
    NONE_MARKED_CURRENT,
    _format_answer,
    render_questionnaire_response_pdf,
)
from r6.stepup import generate_step_up_token
from tests.actions.test_intake_left_off_medicines import DO_NOT, _order
from tests.actions.test_review_flow import (
    MED_A,
    MED_B,
    PATIENT,
    RXNORM,
    _get,
    _person,
    _post,
    _seed,
    _staged_form_fill,
)
from tests.approval_helpers import bound_operation
from tests.test_redaction_probes_multistep import pdf_text

PLANTED = 'Planted Upstream Person'
PAGE_SAYS = 'Dose not shown. The form asks the clinic to check it.'
#: A code we have no name for, and words of the source's that must not show.
UNNAMED = dict(
    MED_B, dosageInstruction=[{'text': PLANTED, 'doseAndRate': [
        {'doseQuantity': {'value': 77, 'unit': PLANTED}}]}],
    medicationCodeableConcept={'text': PLANTED, 'coding': [
        {'system': RXNORM, 'code': '0', 'display': PLANTED}]})


@pytest.fixture
def deliver(app, client, tenant_id, tenant_headers, auth_headers, monkeypatch):
    """Answer for each medicine; return the page, the stored medicine group
    and the text of the PDF's medicine section."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')

    def _deliver(meds, *answers):
        _seed(app, tenant_id, [PATIENT, *meds])
        action_id = _staged_form_fill(client, tenant_headers, auth_headers)
        html = _get(client, auth_headers, action_id).get_data(as_text=True)
        r = _post(client, _person(client, auth_headers, action_id), action_id,
                  {**{'med-%d' % i: a for i, a in enumerate(answers)},
                   'nka': 'true'})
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
        text = ' '.join(pdf_text(pdf.data).split())
        for shown in (html, json.dumps(stored), text):
            assert PLANTED not in shown
        [group] = [g for g in stored['item'] if g['linkId'] == 'medications']
        return html, group, re.search(
            'Current medications(.*)Allergies', text).group(1).strip()
    return _deliver


def test_a_dose_we_do_not_show_is_said_in_words(deliver):
    """The page, the stored answers and the PDF agree: there is a medicine,
    and no dose is claimed. MUTATION: print a dash -> red.
    MUTATION: say nothing on the page -> red."""
    html, group, section = deliver([MED_A], 'yes')
    assert ' '.join(html.split()).count(PAGE_SAYS) == 1
    [row] = group['item']
    assert [leaf['linkId'] for leaf in row['item'] if 'answer' in leaf] == [
        'medications.item.name']
    assert section == ('Medication Medication name: Metformin 500 mg '
                       'Dose: ' + DOSE_NOT_SHOWN)


def test_a_medicine_we_cannot_name_is_said_in_words(deliver):
    """MUTATION: print a dash for the name -> red."""
    html, group, section = deliver([UNNAMED], 'yes')
    assert "we can't show its name" in html.replace('&#39;', "'")
    assert 'answer' not in json.dumps(group)
    assert section == ('Medication Medication name: %s Dose: %s' % (
        NAME_NOT_SHOWN, DOSE_NOT_SHOWN))


@pytest.mark.parametrize('meds,answers', [
    ([MED_A, MED_B], ('remove', 'remove')), ([], ())], ids=['removed', 'none'])
def test_an_empty_list_does_not_say_the_patient_takes_none(
        deliver, meds, answers):
    """MUTATION: print the heading alone -> red."""
    _, group, section = deliver(meds, *answers)
    assert group['item'] == [] and section == NONE_MARKED_CURRENT


def test_an_empty_list_with_orders_left_off_says_both(deliver):
    """That it is not a list of none, then why some orders are not in it
    (#1386). MUTATION: print one in place of the other -> red."""
    _, group, section = deliver([_order(**DO_NOT)])
    assert group['item'] == []
    assert section == NONE_MARKED_CURRENT + ' ' + MEDICINES_LEFT_OFF


def test_a_list_with_a_medicine_in_it_does_not_say_it_is_empty(deliver):
    """MUTATION: say it under every list -> red."""
    _, _, section = deliver([MED_A, MED_B], 'yes', 'remove')
    assert 'etformin' in section and NONE_MARKED_CURRENT not in section


def test_a_dose_that_is_there_is_printed():
    """MUTATION: print the words whatever the answer -> red."""
    text = ' '.join(pdf_text(render_questionnaire_response_pdf({'item': [
        {'linkId': 'medications', 'item': [
            {'linkId': 'medications.item', 'item': [
                {'linkId': 'medications.item.name',
                 'answer': [{'valueString': 'Metformin'}]},
                {'linkId': 'medications.item.dose',
                 'answer': [{'valueString': '500 mg'}]}]}]},
        {'linkId': 'conditions', 'item': []}]})).split())
    assert 'Metformin' in text and '500 mg' in text
    for words in (DOSE_NOT_SHOWN, NAME_NOT_SHOWN, NONE_MARKED_CURRENT):
        assert words not in text


@pytest.mark.parametrize('link_id,words', [
    ('medications.item.name', NAME_NOT_SHOWN),
    ('medications.item.dose', DOSE_NOT_SHOWN),
    ('medications-other.item.name', NAME_NOT_SHOWN),
    ('medications-no-longer-taken.item.name', NAME_NOT_SHOWN),
    ('conditions.item.name', '\u2014'),
    ('allergies.no-known-allergies', '\u2014')])
@pytest.mark.parametrize('answer', [{}, {'answer': []},
                                    {'answer': [{'valueQuantity': {}}]}],
                         ids=['none', 'empty', 'no-value'])
def test_only_a_medicine_gets_the_words(link_id, words, answer):
    """MUTATION: match the first medicine section alone -> red.
    MUTATION: give every blank the words -> red."""
    assert _format_answer(dict(answer, linkId=link_id)) == words


def test_the_words_claim_nothing_about_the_patient():
    """They say what the form shows, and send the clinic to the patient.
    MUTATION: leave out whom to ask -> red."""
    for words in (DOSE_NOT_SHOWN, NAME_NOT_SHOWN, NONE_MARKED_CURRENT):
        assert words.lower().endswith('ask the patient.')
