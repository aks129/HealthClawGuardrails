"""The intake form and medicine orders that are not plainly current (#1300).

An order NOT to use a medicine was listed as a current one, and one order
whose `status` was not a string stopped the whole form. Synthetic data only;
`text` and `display` carry a planted marker that must never reach the page.
"""
import json
import re

import pytest

from r6.models import R6Resource
from r6.sdc.intake import intake_questionnaire
from r6.sdc.populate import medications_left_off, populate_questionnaire
from tests.actions.test_review_flow import (
    ALLERGY_A,
    CONDITION_A,
    MED_A,
    PATIENT,
    RXNORM,
    _get,
    _person,
    _post,
    _seed,
    _staged_form_fill,
)

PLANTED = 'Planted Upstream Person'
NOT_TO_USE = 'there is an order on record not to use it.'
UNREADABLE = ("we couldn't read all of this record, so we can't tell if it "
              "is a current medicine.")
NONE_FOUND = 'No medications found in your records.'
ABSENT = 'absent'

UNREADABLE_STATUSES = [ABSENT, None, '', 'Active', 'nonsense',
                       ['active'], {'code': 'active'}, 1, True]
PAST_STATUSES = ['ended', 'stopped', 'completed', 'cancelled',
                 'entered-in-error', 'draft']
UNREADABLE_FLAGS = ['true', 'false', 0, 1, [], [True], {}]


def _order(status='active', flag=ABSENT, code='314076', rid='odd'):
    """Lisinopril 10 mg unless told otherwise."""
    order = {
        'resourceType': 'MedicationRequest', 'id': rid, 'intent': 'order',
        'medicationCodeableConcept': {
            'coding': [{'system': RXNORM, 'code': code,
                        'display': PLANTED}],
            'text': PLANTED},
        'subject': {'reference': 'Patient/test-patient-1'},
    }
    if status is not ABSENT:
        order['status'] = status
    if flag is not ABSENT:
        order['doNotPerform'] = flag
    return order


def _page(app, client, tenant_id, tenant_headers, auth_headers, resources):
    _seed(app, tenant_id, [PATIENT, *resources])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    r = _get(client, auth_headers, action_id)
    assert r.status_code == 200, r.get_data(as_text=True)[:300]
    html = r.get_data(as_text=True).replace('&#39;', "'")
    assert PLANTED not in html
    return action_id, html


def _rows(html):
    """The medicines the page asks "Still taking?" about."""
    return re.findall(r'aria-label="Still taking (.*?)\?"', html)


def _note(html):
    m = re.search(r'<div id="meds-left-off".*?</div>', html, re.S)
    return ' '.join(m.group(0).split()) if m else None


@pytest.fixture
def page(app, client, tenant_id, tenant_headers, auth_headers):
    return lambda *resources: _page(app, client, tenant_id, tenant_headers,
                                    auth_headers, resources)


@pytest.mark.parametrize('status', ['active', 'on-hold', ABSENT, 'unknown',
                                    ['active']], ids=repr)
def test_an_order_not_to_use_is_never_a_current_medicine(page, status):
    _, html = page(MED_A, _order(status=status, flag=True))
    assert [n for n in _rows(html) if 'isinopril' in n] == []
    assert len(_rows(html)) == 1
    note = _note(html)
    assert 'isinopril' in note and NOT_TO_USE in note
    assert UNREADABLE not in note


@pytest.mark.parametrize('status', UNREADABLE_STATUSES, ids=repr)
def test_an_unreadable_status_is_left_off_and_said(page, status):
    _, html = page(MED_A, _order(status=status), CONDITION_A)
    assert len(_rows(html)) == 1 and 'etformin' in _rows(html)[0]
    note = _note(html)
    assert 'isinopril' in note and UNREADABLE in note
    assert 'add it to the form by hand or tell the clinic' in note
    assert 'condition-0' in html        # the rest of the form still fills


def test_an_unknown_status_says_the_record_does_not_say(page):
    _, html = page(_order(status='unknown'))
    assert _rows(html) == []
    note = _note(html)
    assert "this record doesn't say if it is a current medicine." in note
    assert UNREADABLE not in note


@pytest.mark.parametrize('flag', UNREADABLE_FLAGS, ids=repr)
def test_an_unreadable_flag_is_left_off_and_said(page, flag):
    _, html = page(_order(flag=flag))
    assert _rows(html) == []
    assert UNREADABLE in _note(html)


@pytest.mark.parametrize('status', ['active', 'on-hold'])
@pytest.mark.parametrize('flag', [ABSENT, None, False], ids=repr)
def test_an_ordinary_order_is_listed_with_no_note(page, flag, status):
    _, html = page(_order(status=status, flag=flag))
    assert len(_rows(html)) == 1
    assert _note(html) is None


@pytest.mark.parametrize('flag', [ABSENT, True, 'true'], ids=repr)
@pytest.mark.parametrize('status', PAST_STATUSES)
def test_a_past_order_is_left_off_with_no_note(page, status, flag):
    _, html = page(_order(status=status, flag=flag))
    assert _rows(html) == []
    assert _note(html) is None
    assert NONE_FOUND in html


def test_none_found_is_not_said_when_something_was_left_off(page):
    _, html = page(_order(flag=True))
    assert NONE_FOUND not in html
    assert _note(html)


def test_an_unrecognised_code_is_not_named_from_upstream_text(page):
    _, html = page(_order(status=['active'], code='999999999'))
    assert "A medicine we can't name: " + UNREADABLE in _note(html)


def test_another_patients_order_is_not_mentioned(page):
    other = _order(flag=True)
    other['subject'] = {'reference': 'Patient/someone-else'}
    _, html = page(other)
    assert _note(html) is None


def test_the_sample_page_does_not_speak_to_the_reader(
        app, client, tenant_id, tenant_headers, auth_headers, monkeypatch):
    monkeypatch.setattr('r6.actions.review.internal_secret_presented',
                        lambda: True)
    _seed(app, tenant_id, [PATIENT, _order(flag=True)])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    html = client.get('/r6/actions/%s/review?voice=sample' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    note = _note(html)
    assert NOT_TO_USE in note
    assert 'If you' not in note and 'your form' not in note


def test_the_review_gate_and_stored_answers_ignore_what_was_left_off(
        app, client, tenant_id, auth_headers, page):
    action_id, _ = page(MED_A, ALLERGY_A, _order(flag=True),
                        _order(status=['active'], rid='odd-2'))
    r = _post(client, _person(client, auth_headers, action_id), action_id,
              {'med-0': 'yes', 'allergy-0': 'confirm'})
    assert r.status_code == 200, r.get_data(as_text=True)
    with app.app_context():
        row = R6Resource.query.filter_by(
            resource_type='QuestionnaireResponse', tenant_id=tenant_id).one()
        stored = json.loads(row.resource_json)
    meds = next(g for g in stored['item'] if g['linkId'] == 'medications')
    assert len(meds['item']) == 1
    assert 'isinopril' not in row.resource_json


@pytest.mark.parametrize('bad', ['refuted', ['refuted'], {'coding': 'x'},
                                 {'coding': [None, 'x', {'code': ['x']}]}, 3],
                         ids=repr)
def test_a_malformed_allergy_or_condition_status_keeps_the_row(page, bad):
    """Unreadable reads as missing does today: listed for the person to
    confirm, never dropped."""
    _, html = page(dict(ALLERGY_A, verificationStatus=bad),
                   dict(CONDITION_A, clinicalStatus=bad,
                        verificationStatus=bad))
    assert 'allergy-0' in html and 'condition-0' in html


@pytest.mark.parametrize('odd', [5, 'x', [5], {'coding': 5},
                                 {'coding': 'x'}, {'coding': [5]}], ids=repr)
def test_a_malformed_code_keeps_the_row_without_a_name(page, odd):
    """The name of a left-off medicine is read too, so a malformed code
    must not stop the form there or on any listed row."""
    _, html = page(dict(MED_A, medicationCodeableConcept=odd),
                   dict(_order(status=ABSENT), medicationCodeableConcept=odd),
                   dict(ALLERGY_A, code=odd), dict(CONDITION_A, code=odd))
    assert len(_rows(html)) == 1
    assert "A medicine we can't name: " + UNREADABLE in _note(html)
    assert 'allergy-0' in html and 'condition-0' in html


def test_populate_leaves_the_same_orders_off():
    content = [MED_A, _order(flag=True), _order(status=['active'], rid='o2')]
    qr, _ = populate_questionnaire(intake_questionnaire(), PATIENT, content)
    meds = next(g for g in qr['item'] if g['linkId'] == 'medications')
    assert [i['linkId'] for i in meds['item']].count('medications.item') == 1
    assert [reason for _, reason in medications_left_off(content)] == [
        'not-to-use', 'unreadable']
