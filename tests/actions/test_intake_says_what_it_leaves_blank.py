"""What the clinic's form says of a medicine it cannot name or give the dose
of, of an empty list (#1393), and of an allergy it cannot name (#1403) or whose
reaction is blank (#1408). A bare dash reads as "none on record".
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
    ALLERGY_NAME_NOT_SHOWN,
    ANSWER_NOT_SHOWN,
    DOSE_LEFT_OUT,
    MEDICINES_LEFT_OFF,
    NAME_NOT_SHOWN,
    NONE_MARKED_CURRENT,
    _format_answer,
    render_questionnaire_response_pdf,
)
from r6.stepup import generate_step_up_token
from r6.terminology import SNOMED, absence_text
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
UNNAMED_ALLERGY = {
    'resourceType': 'AllergyIntolerance', 'id': 'allergy-unnamed',
    'patient': {'reference': 'Patient/%s' % PATIENT['id']},
    'code': {'text': PLANTED, 'coding': [
        {'system': SNOMED, 'code': '987654321', 'display': PLANTED}]}}


@pytest.fixture
def deliver(app, client, tenant_id, tenant_headers, auth_headers, monkeypatch):
    """Answer for each medicine; return the page, the stored medicine group
    and the text of the PDF's medicine section, or those of the allergies
    when answers for those are given."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')

    def _deliver(records, *answers, allergies=()):
        _seed(app, tenant_id, [PATIENT, *records])
        action_id = _staged_form_fill(client, tenant_headers, auth_headers)
        html = _get(client, auth_headers, action_id).get_data(as_text=True)
        r = _post(client, _person(client, auth_headers, action_id), action_id,
                  {**{'med-%d' % i: a for i, a in enumerate(answers)},
                   **({'allergy-%d' % i: a for i, a in enumerate(allergies)}
                     or {'nka': 'true'})})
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
        section, between = (
            ('allergies', 'Allergies (.*) Populated from') if allergies
            else ('medications', 'Current medications(.*)Allergies'))
        [group] = [g for g in stored['item'] if g['linkId'] == section]
        return html, group, re.search(between, text).group(1).strip()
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
                       'Dose: ' + DOSE_LEFT_OUT)


def test_a_medicine_we_cannot_name_is_said_in_words(deliver):
    """MUTATION: print a dash for the name -> red."""
    html, group, section = deliver([UNNAMED], 'yes')
    assert "we can't show its name" in html.replace('&#39;', "'")
    assert 'answer' not in json.dumps(group)
    assert section == ('Medication Medication name: %s Dose: %s' % (
        NAME_NOT_SHOWN, DOSE_LEFT_OUT))


@pytest.mark.parametrize('reaction', [
    {'reaction': [{'severity': 'severe', 'manifestation': [
        {'text': PLANTED, 'coding': [{'system': SNOMED, 'code': '123456789',
                                      'display': PLANTED}]}]}]},
    {}], ids=['a reaction we cannot name', 'none on record'])
def test_an_allergy_we_cannot_name_is_said_in_words(deliver, reaction):
    """It stays an allergy: the answer to "no known allergies" is "No". The
    form cannot tell the two reactions apart, so it says the same for both.
    MUTATION: print a dash for the name -> red.
    MUTATION: print a dash for the reaction -> red."""
    html, group, section = deliver([{**UNNAMED_ALLERGY, **reaction}],
                                   allergies=['confirm'])
    assert 'Allergy (name not recognised)' in html
    nka, row = group['item']
    assert nka['answer'] == [{'valueBoolean': False}]
    assert 'answer' not in json.dumps(row)
    # As the PDF writes brackets.
    assert section == (
        r'No known allergies \(patient confirmed\): No Allergy '
        r'Allergen: %s Reaction: %s' % (
            ALLERGY_NAME_NOT_SHOWN, ANSWER_NOT_SHOWN))


def test_a_recorded_no_known_allergy_has_no_reaction_we_could_not_show(deliver):
    """That row is an entry in the records, not an allergy, so nothing says
    it has a reaction. The real allergy beside it keeps the words.
    MUTATION: print the reaction words on the entry too -> red.
    MUTATION: print a dash for the reaction -> red."""
    entry = {**UNNAMED_ALLERGY, 'id': 'allergy-entry', 'code': {'coding': [
        {'system': SNOMED, 'code': '716186003', 'display': PLANTED}]}}
    _, group, section = deliver([UNNAMED_ALLERGY, entry],
                                allergies=['confirm', 'confirm'])
    assert group['item'][0]['answer'] == [{'valueBoolean': False}]
    # As the PDF writes brackets and the dash; it adds spaces at quotes.
    nka, *rows = re.split(r' Allergy \d ', section)
    assert nka == r'No known allergies \(patient confirmed\): No'
    assert sorted(r.replace(' ', '') for r in rows) == sorted(
        r.replace(' ', '') for r in [
            'Allergen: %s Reaction: %s' % (
                ALLERGY_NAME_NOT_SHOWN, ANSWER_NOT_SHOWN),
            r'Allergen: %s Reaction: \227' % absence_text(SNOMED, '716186003')])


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


def test_an_answer_that_is_there_is_printed():
    """MUTATION: print the words whatever the answer -> red.
    MUTATION: print the reaction words whatever the answer -> red."""
    text = ' '.join(pdf_text(render_questionnaire_response_pdf({'item': [
        {'linkId': 'medications', 'item': [
            {'linkId': 'medications.item', 'item': [
                {'linkId': 'medications.item.name',
                 'answer': [{'valueString': 'Metformin'}]},
                {'linkId': 'medications.item.dose',
                 'answer': [{'valueString': '500 mg'}]}]}]},
        {'linkId': 'allergies', 'item': [
            {'linkId': 'allergies.item', 'item': [
                {'linkId': 'allergies.item.allergen',
                 'answer': [{'valueString': 'Peanut'}]},
                {'linkId': 'allergies.item.reaction',
                 'answer': [{'valueString': 'Eruption'}]}]}]},
        {'linkId': 'conditions', 'item': []}]})).split())
    for answer in ('Metformin', '500 mg', 'Peanut', 'Eruption'):
        assert answer in text
    for words in (ANSWER_NOT_SHOWN, NAME_NOT_SHOWN, NONE_MARKED_CURRENT,
                  ALLERGY_NAME_NOT_SHOWN, DOSE_LEFT_OUT):
        assert words not in text


@pytest.mark.parametrize('link_id,words', [
    ('medications.item.name', NAME_NOT_SHOWN),
    ('medications.item.dose', DOSE_LEFT_OUT),
    ('medications-other.item.name', NAME_NOT_SHOWN),
    ('medications-no-longer-taken.item.name', NAME_NOT_SHOWN),
    ('allergies.item.allergen', ALLERGY_NAME_NOT_SHOWN),
    ('allergies.item.reaction', ANSWER_NOT_SHOWN),
    ('conditions.item.name', '\u2014'),
    ('allergies.no-known-allergies', '\u2014')])
@pytest.mark.parametrize('answer', [{}, {'answer': []},
                                    {'answer': [{'valueQuantity': {}}]}],
                         ids=['none', 'empty', 'no-value'])
def test_only_these_get_the_words(link_id, words, answer):
    """MUTATION: match the first medicine section alone -> red.
    MUTATION: give every blank under allergies the words -> red.
    MUTATION: give every blank the words -> red."""
    assert _format_answer(dict(answer, linkId=link_id)) == words


def test_the_words_claim_nothing_about_the_patient():
    """They say what the form shows, and send the clinic to the patient.
    MUTATION: leave out whom to ask -> red."""
    for words in (ANSWER_NOT_SHOWN, NAME_NOT_SHOWN, NONE_MARKED_CURRENT,
                  ALLERGY_NAME_NOT_SHOWN):
        assert words.lower().endswith('ask the patient.')


def test_a_recorded_entry_keeps_a_reaction_we_can_name():
    """Only a blank reaction on a recorded "no known allergy" entry becomes a
    dash. MUTATION: dash every reaction on a recorded entry -> red."""
    text = ' '.join(pdf_text(render_questionnaire_response_pdf({'item': [
        {'linkId': 'allergies', 'item': [
            {'linkId': 'allergies.item', 'item': [
                {'linkId': 'allergies.item.allergen', 'answer': [
                    {'valueString': absence_text(SNOMED, '716186003')}]},
                {'linkId': 'allergies.item.reaction', 'answer': [
                    {'valueString': 'Eruption'}]}]}]}]})).split())
    assert 'Eruption' in text
