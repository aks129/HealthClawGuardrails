"""The intake form and orders that are not current medicines (#1300, #1379).

The rule is r6/medication_standing.py. Here: the page, the submitted answers,
the clinic's PDF and $populate. Synthetic data only; `text` and `display`
carry a planted marker that must not reach any of them.
"""

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from models import db
from r6 import medication_standing
from r6.actions.models import ProposedAction
from r6.medication_standing import (
    LISTED,
    MAY_HAVE_ENDED,
    ON_HOLD,
    PAST,
    PAST_STATUSES,
    PAUSED,
    WORDS,
)
from r6.models import R6Resource
from r6.sdc.intake import intake_questionnaire
from r6.sdc.pdf import MEDICINES_LEFT_OFF, render_questionnaire_response_pdf
from r6.sdc.populate import MEDICINES_LEFT_OFF_URL, populate_questionnaire
from tests.actions.test_review_flow import (
    MED_A,
    PATIENT,
    RXNORM,
    _get,
    _person,
    _post,
    _seed,
    _staged_form_fill,
)
from tests.test_redaction_probes_multistep import pdf_text

PLANTED = 'Planted Upstream Person'
NONE_FOUND = 'No medications found in your records.'
DO_NOT = {'doNotPerform': True}
PROPOSAL = {'intent': 'proposal'}
PLAN = {'intent': 'plan'}
ALSO_LISTED = (' If this medicine is also listed on this page as one to take, '
               "your records don't agree. Ask a pharmacist or doctor before "
               'you take it or stop it.')
#: fields of the order -> (data-left-off, heading, a phrase of its sentence)
LEFT_OFF = [
    (DO_NOT, 'not-to-use', 'Order not to use', 'not to use this.' + ALSO_LISTED),
    (dict(PLAN, reportedBoolean=True, **DO_NOT), 'not-to-use',
     'Order not to use', 'not to use this.' + ALSO_LISTED),
    ({'doNotPerform': 'yes'}, 'unreadable', "We can't tell",
     "We couldn't read whether this is an order to use the medicine"),
    (PROPOSAL, 'only-planned', 'Only planned', 'suggested, not prescribed'),
    ({'intent': 'option'}, 'only-planned', 'Only planned',
     'suggested, not prescribed'),
    (PLAN, 'not-confirmed', 'Planned or reported',
     'not a prescription we can confirm. Tell the clinic if you take it.'),
]


def _order(code='314076', rid='odd', **fields):
    """Lisinopril 10 mg unless told otherwise."""
    return {
        'resourceType': 'MedicationRequest', 'id': rid, 'intent': 'order',
        'status': 'active', 'subject': {'reference': 'Patient/test-patient-1'},
        'medicationCodeableConcept': {'text': PLANTED, 'coding': [
            {'system': RXNORM, 'code': code, 'display': PLANTED}]}, **fields}


@pytest.fixture
def page(app, client, tenant_id, tenant_headers, auth_headers):
    def _page(*records):
        _seed(app, tenant_id, [PATIENT, *records])
        action_id = _staged_form_fill(client, tenant_headers, auth_headers)
        r = _get(client, auth_headers, action_id)
        assert r.status_code == 200, r.get_data(as_text=True)[:300]
        html = r.get_data(as_text=True).replace('&#39;', "'")
        assert PLANTED not in html
        return action_id, html
    return _page


def _asked(html):
    """The medicines the page asks "Still taking?" about."""
    return re.findall(r'aria-label="Still taking (.*?)\?"', html)


def _notes(html):
    """{data-left-off: its text} for each note on the page."""
    return {m[0]: ' '.join(re.sub(r'<.*?>', ' ', m[1]).split())
            for m in re.findall(
                r'data-left-off="([\w-]+)">(.*?)</div>\s*(?=</div>|<div)',
                html, re.S)}


@pytest.mark.parametrize('fields,why,heading,says', LEFT_OFF, ids=repr)
def test_it_is_not_asked_about_and_the_page_names_it_apart(
        page, fields, why, heading, says):
    """MUTATION: list it -> red. MUTATION: drop its note -> red."""
    _, html = page(MED_A, _order(**fields))
    assert len(_asked(html)) == 1 and 'etformin' in _asked(html)[0]
    [(key, note)] = _notes(html).items()
    assert key == why and note.startswith(heading) and says in note
    assert 'isinopril' in note


def test_a_plan_with_no_mark_is_not_called_only_planned(page):
    """It can be a medicine the person takes (US Core).
    MUTATION: give it the proposal's words -> red."""
    _, html = page(_order(**PLAN))
    assert 'Only planned' not in html and list(_notes(html)) == [
        'not-confirmed']


@pytest.mark.parametrize('status,note', [
    ('on-hold', ON_HOLD), (None, MAY_HAVE_ENDED),
    (['stopped'], MAY_HAVE_ENDED)], ids=repr)
def test_a_note_says_when_the_order_may_not_apply_now(page, status, note):
    """MUTATION: leave the status out of the note -> red."""
    _, html = page(_order(rid='a', **DO_NOT),
                   _order(rid='b', status=status, **DO_NOT))
    said = _notes(html)['not-to-use']
    assert said.count(note) == 1 and said.count('isinopril') == 2


@pytest.mark.parametrize('fields', [
    dict(PLAN, reportedBoolean=True), {'status': None}, {'status': 'unknown'},
    {'status': ['active']}, {'status': 'on-hold'}, {'intent': None}, {'intent': 'nonsense'}],
    ids=repr)
def test_one_that_may_be_current_is_asked_about(page, fields):
    """An order with no status was left off in silence (#1300).
    MUTATION: leave off a status we do not recognise -> red.
    MUTATION: leave off an order on hold -> red."""
    _, html = page(_order(**fields))
    assert len(_asked(html)) == 1
    assert _notes(html) == {} and 'id="meds-left-off"' not in html


@pytest.mark.parametrize('extra', [{}, dict(PLAN, reportedBoolean=True)],
                         ids=repr)
@pytest.mark.parametrize('status', ['stopped', 'completed', 'cancelled',
                                    'entered-in-error', 'draft', 'ended'])
def test_a_past_order_is_not_listed_and_the_page_says_so(page, status, extra):
    """MUTATION: drop the sentence about past orders -> red."""
    _, html = page(_order(status=status, **extra))
    assert _asked(html) == [] and NONE_FOUND not in html
    [(why, note)] = _notes(html).items()
    assert why == 'past' and 'Tell the clinic if you still take one' in note
    assert 'isinopril' not in html


@pytest.mark.parametrize('status', ['active', 'on-hold', None])
def test_a_medicine_listed_and_not_to_be_used_shows_in_both_places(
        page, status):
    """Which of the two is right is not ours to say.
    MUTATION: leave either one out -> red.
    MUTATION: drop the sentence on records that don't agree -> red."""
    _, html = page(_order(rid='a', status=status), _order(rid='b', **DO_NOT))
    [asked] = _asked(html)
    note = _notes(html)['not-to-use']
    assert 'isinopril' in asked and 'isinopril' in note
    assert ALSO_LISTED in note and html.count("records don't agree") == 1


def test_none_found_is_said_when_there_are_no_orders(page):
    _, html = page()
    assert NONE_FOUND in html and 'id="meds-left-off"' not in html


def test_none_found_is_not_said_beside_an_order_not_to_use(page):
    """MUTATION: say it beside a left-off order -> red."""
    _, html = page(_order(**DO_NOT))
    assert NONE_FOUND not in html and 'not-to-use' in _notes(html)


def test_an_unknown_code_is_not_named_from_the_source(page):
    """Two such orders are one line that says how many.
    MUTATION: drop the count -> red."""
    _, html = page(_order(code='999999999', rid='a', **DO_NOT),
                   _order(code='999999999', rid='b', **DO_NOT))
    assert "A medicine we can't name (2 records)" in \
        _notes(html)['not-to-use']


def test_the_sample_notes_ask_nothing_of_the_reader(
        app, client, tenant_id, tenant_headers, auth_headers, monkeypatch):
    """MUTATION: drop the sample wording -> red."""
    monkeypatch.setattr('r6.actions.review.internal_secret_presented',
                        lambda: True)
    _seed(app, tenant_id, [PATIENT, _order(rid='a', **DO_NOT),
                           _order(rid='b', **PLAN),
                           _order(rid='c', **PROPOSAL),
                           _order(rid='e', status=None, doNotPerform='yes'),
                           _order(rid='d', status='stopped')])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    html = client.get('/r6/actions/%s/review?voice=sample' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    notes = _notes(html.replace('&#39;', "'"))
    assert set(notes) == {'not-to-use', 'not-confirmed', 'only-planned',
                          'past', 'unreadable'}
    assert not [n for n in notes.values()
                if {'you', 'your', 'check', 'ask', 'tell'} & set(
                    re.findall(r"[a-z']+", n.lower().replace(
                        "we can't tell", '')))]


def _pdf(app, client, tenant_id, auth_headers, action_id, answers):
    """Submit, approve, and read the PDF behind the delivery link."""
    from r6.actions.confirmations import ACTION_APPROVAL_AUDIENCE
    from r6.stepup import generate_step_up_token
    from tests.approval_helpers import bound_operation
    r = _post(client, _person(client, auth_headers, action_id), action_id,
              answers)
    assert r.status_code == 200, r.get_data(as_text=True)
    with app.app_context():
        stored = R6Resource.query.filter_by(
            id=r.get_json()['reviewed_qr_id'], tenant_id=tenant_id,
        ).one().resource_json
    r = client.post('/r6/actions/%s/confirm' % action_id, json={}, headers={
        **auth_headers, 'X-Step-Up-Token': generate_step_up_token(
            tenant_id, audience=ACTION_APPROVAL_AUDIENCE,
            operation=bound_operation(client.application, action_id))})
    assert r.get_json()['status'] == 'completed', r.get_data(as_text=True)
    with app.app_context():
        link = urlparse(json.loads(db.session.get(
            ProposedAction, action_id).outcome_summary)['delivery_link'])
    pdf = client.get(link.path, query_string={
        k: v[0] for k, v in parse_qs(link.query).items()})
    assert pdf.status_code == 200
    return stored, ' '.join(pdf_text(pdf.data).split())


@pytest.mark.parametrize('fields', [f for f, *_ in LEFT_OFF], ids=repr)
def test_the_clinics_form_leaves_it_out_and_says_so(
        app, client, tenant_id, auth_headers, page, monkeypatch, fields):
    """MUTATION: do not carry the mark into the reviewed answers -> red.
    MUTATION: do not print the sentence -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    action_id, _ = page(MED_A, _order(**fields))
    stored, text = _pdf(app, client, tenant_id, auth_headers, action_id,
                        {'med-0': 'yes', 'nka': 'true'})
    assert 'etformin' in text and MEDICINES_LEFT_OFF in text
    for said in (stored, text):
        assert 'isinopril' not in said and PLANTED not in said


@pytest.mark.parametrize('fields', [{}, {'status': 'stopped'}], ids=repr)
def test_the_clinics_form_says_nothing_when_no_order_is_in_doubt(
        app, client, tenant_id, auth_headers, page, monkeypatch, fields):
    """A past order is not a hole in a list of current medicines.
    MUTATION: mark the list for a past order -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    action_id, html = page(MED_A, _order(**fields))
    answers = {'med-%d' % i: 'yes' for i in range(len(_asked(html)))}
    stored, text = _pdf(app, client, tenant_id, auth_headers, action_id,
                        {**answers, 'nka': 'true'})
    assert 'etformin' in text and MEDICINES_LEFT_OFF not in text
    assert MEDICINES_LEFT_OFF_URL not in stored


def test_populate_marks_the_list_only_for_this_patient(
        app, client, tenant_id, tenant_headers):
    """$populate answers with the same list, so it carries the same mark. An
    order about someone else, in the caller's own content, sets no mark.
    MUTATION: drop the subject check -> red."""
    _seed(app, tenant_id, [PATIENT, MED_A])

    def group(order):
        r = client.post(
            '/r6/fhir/Questionnaire/$populate', headers=tenant_headers,
            json={'resourceType': 'Parameters', 'parameter': [
                {'name': 'questionnaire', 'resource': intake_questionnaire()},
                {'name': 'subject', 'valueReference': {
                    'reference': 'Patient/test-patient-1'}},
                {'name': 'content', 'resource': {
                    'resourceType': 'Bundle', 'type': 'collection',
                    'entry': [{'resource': order}]}}]})
        assert r.status_code == 200
        qr = next(p['resource'] for p in r.get_json()['parameter']
                  if p['name'] == 'response')
        # MUTATION: mark any group -> red.
        assert {g['linkId'] for g in qr['item'] if 'extension' in g} <= {
            'medications'}
        return next(g for g in qr['item'] if g['linkId'] == 'medications')

    mine = group(_order(**DO_NOT))
    assert [e['url'] for e in mine['extension']] == [MEDICINES_LEFT_OFF_URL]
    assert [i['linkId'] for i in mine['item']].count('medications.item') == 1
    theirs = group(_order(subject={'reference': 'Patient/x'}, **DO_NOT))
    assert 'extension' not in theirs


@pytest.mark.parametrize('rows', [{}, {'item': []}], ids=repr)
@pytest.mark.parametrize('url,printed', [
    ('http://example.test/other', False), (MEDICINES_LEFT_OFF_URL, True)])
def test_the_sentence_is_only_under_the_list_that_carries_the_mark(
        rows, url, printed):
    """MUTATION: print it for any extension -> red.
    MUTATION: drop it when no row is left -> red."""
    qr = {'item': [{'linkId': 'medications', 'extension': [{'url': url}],
                    **rows}]}
    text = ' '.join(pdf_text(render_questionnaire_response_pdf(
        qr, intake_questionnaire())).split())
    assert 'Current medications' in text
    assert (MEDICINES_LEFT_OFF in text) is printed


def test_every_kind_of_order_is_listed_or_put_into_words():
    """The page shows the kinds that have WORDS, and says past orders are not
    listed. An order of any other kind would be left off without a word.
    MUTATION: name a new kind and give it no words -> red.
    MUTATION: return a kind that has no name -> red."""
    named = {value for name, value in vars(medication_standing).items()
             if name.isupper() and isinstance(value, str)
             and re.fullmatch(r'[a-z-]+', value)}
    assert named == set(WORDS) | {LISTED, PAUSED, PAST}
    returned = {medication_standing.standing(
        {'status': status, 'intent': intent, 'doNotPerform': flag,
         'reportedBoolean': reported})
        for status in ('active', 'on-hold', None, 'x', *PAST_STATUSES)
        for intent in ('order', 'plan', 'proposal', 'option', None, 'x')
        for flag in (None, False, True, 'x') for reported in (None, True)}
    assert returned == named


def test_the_fixed_sentences_name_every_kind_there_is():
    """A new standing or past status must be put into words too.
    MUTATION: add one of either and leave the sentence -> red."""
    pdf = {'not-to-use': 'an order not to use the medicine',
           'only-planned': 'a suggestion',
           'not-confirmed': 'a plan or report we cannot confirm',
           'unreadable': 'an order we could not read'}
    assert set(pdf) == set(WORDS)
    assert all(words in MEDICINES_LEFT_OFF for words in pdf.values())
    page = {'ended': 'finished', 'completed': 'finished', 'stopped': 'stopped',
            'cancelled': 'cancelled', 'draft': 'a draft',
            'entered-in-error': 'entered in error'}
    assert set(page) == PAST_STATUSES
    [sentence] = re.findall(
        r'Orders marked as [^.]*\.',
        (Path(__file__).parents[2] / 'templates/action_review.html')
        .read_text(encoding='utf-8'))
    assert all(words in sentence for words in page.values())


def test_a_list_with_nothing_left_in_it_still_carries_the_mark():
    """A questionnaire whose medicine group holds the list alone.
    MUTATION: drop a group with no rows -> red."""
    form = intake_questionnaire()
    [group] = [g for g in form['item'] if g['linkId'] == 'medications']
    group['item'] = [i for i in group['item'] if i.get('repeats')]
    qr, _ = populate_questionnaire(form, PATIENT, [_order(**DO_NOT)])
    [marked] = [g for g in qr['item'] if g['linkId'] == 'medications']
    assert 'item' not in marked
    assert marked['extension'][0]['url'] == MEDICINES_LEFT_OFF_URL
    qr, _ = populate_questionnaire(form, PATIENT, [_order(status='stopped')])
    assert not [g for g in qr['item'] if g['linkId'] == 'medications']
