"""The intake form holds one live patient's own records, or nothing.

Two rules meet here. When it is not clear whose form it is, nothing is
drafted (#1309). A record belongs to a patient only when it names them and
nobody else, the rule the share bundle uses (`patient_named`, #1312). A
record that cannot be tied to anyone stays off the form, and the page then
says it could not read the record: the "no allergies found" line sits above
the box where the person says they have none.

Each test follows the form to the end: the page, the stored answers and
the printed rows. Synthetic records only.
"""
import copy
import json

import pytest

from models import db
from r6.actions.models import ProposedAction
from r6.models import R6Resource
from tests.actions.test_form_fill_builtin_questionnaire import (
    _confirm, _require, _spy_rows, _status)
from tests.actions.test_review_flow import (ALLERGY_A, MED_A, PATIENT, _get,
                                            _person, _post, _seed,
                                            _staged_form_fill)

OTHER = dict(copy.deepcopy(PATIENT), id='other-patient',
             name=[{'family': 'Zzother', 'given': ['Quinn']}])
ME = 'Patient/%s' % PATIENT['id']
UNREAD = 'We could not read your records'
NONE_FOUND = 'No allergies found in your records'
#: What the page prints for ALLERGY_A and MED_A.
PENICILLIN, METFORMIN = 'enicillin', 'Metformin'


def _med(**refs):
    med = {k: v for k, v in copy.deepcopy(MED_A).items() if k != 'subject'}
    med.update({f: {'reference': r} for f, r in refs.items()})
    return med


def _allergy(ref):
    allergy = {k: v for k, v in copy.deepcopy(ALLERGY_A).items()
               if k != 'patient'}
    return dict(allergy, patient={'reference': ref}) if ref else allergy


@pytest.fixture
def form(client, app, tenant_headers, auth_headers, action_registry,
         monkeypatch):
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')

    def stage(*records, subject_ref=None):
        _seed(app, tenant_headers['X-Tenant-Id'], records)
        return _staged_form_fill(client, tenant_headers, auth_headers,
                                 subject_ref=subject_ref)
    return stage


def _page(client, auth_headers, action_id):
    resp = _get(client, auth_headers, action_id)
    _require(resp.status_code == 200, resp.get_data(as_text=True)[:300])
    return resp.get_data(as_text=True)


def _finish(client, app, auth_headers, action_id, decisions):
    """Submit and approve as the person; the stored answers as text."""
    done = _post(client, _person(client, auth_headers, action_id), action_id,
                 decisions)
    _require(done.status_code == 200, done.get_data(as_text=True))
    conf = _confirm(client, app, auth_headers, action_id)
    _require(conf.status_code == 200, conf.get_data(as_text=True))
    assert _status(app, action_id) == 'completed'
    with app.app_context():
        return R6Resource.query.filter_by(
            resource_type='QuestionnaireResponse',
            id=done.get_json()['reviewed_qr_id']).first().resource_json


def test_a_filled_form_holds_only_the_named_patients_records(
        client, app, auth_headers, form, monkeypatch):
    """MUTATION: match on the one subject field again -> red, the medicine
    that names both people is on the form."""
    rows, _calls = _spy_rows(monkeypatch)
    mine = _allergy(ME)
    both = _med(subject=ME, patient='Patient/other-patient')
    action_id = form(PATIENT, OTHER, mine, both, subject_ref=ME)

    html = _page(client, auth_headers, action_id)
    assert 'Smith' in html and PENICILLIN in html
    assert METFORMIN not in html and 'Zzother' not in html
    assert UNREAD in html

    stored = _finish(client, app, auth_headers, action_id,
                     {'allergy-0': 'confirm'})
    printed = ' | '.join(rows)
    for text in (stored, printed):
        assert 'Smith' in text and PENICILLIN in text, text
        assert METFORMIN not in text and 'Zzother' not in text, text


def test_two_people_and_no_name_fill_no_form_from_the_built_in_intake(
        client, app, auth_headers, form, monkeypatch):
    """#1309 holds with the built-in intake: nothing is drafted, stored or
    printed. MUTATION: take the first Patient row again -> red."""
    rows, _calls = _spy_rows(monkeypatch)
    action_id = form(PATIENT, OTHER, _allergy(ME))
    html = _page(client, auth_headers, action_id)
    assert 'Smith' not in html and 'Zzother' not in html
    refused = _post(client, _person(client, auth_headers, action_id),
                    action_id, {'nka': 'true'})
    assert refused.status_code == 422, refused.get_data(as_text=True)
    with app.app_context():
        assert R6Resource.query.filter_by(
            resource_type='QuestionnaireResponse').count() == 0
        payload = db.session.get(ProposedAction, action_id).payload_json
    assert 'reviewed_qr_id' not in json.loads(payload)
    assert not rows, rows


@pytest.mark.parametrize('ref', [
    ME, 'https://example.test/fhir/%s' % ME, '%s/_history/2' % ME,
    'urn:uuid:%s' % PATIENT['id']])
def test_an_allergy_is_listed_however_it_names_the_patient(
        client, app, auth_headers, form, monkeypatch, ref):
    """MUTATION: read only Patient/<id> and urn:uuid:<id> again -> red on
    the absolute and the versioned form, "no allergies found" on the page."""
    rows, _calls = _spy_rows(monkeypatch)
    action_id = form(PATIENT, _allergy(ref))
    html = _page(client, auth_headers, action_id)
    assert PENICILLIN in html
    assert NONE_FOUND not in html and UNREAD not in html
    _finish(client, app, auth_headers, action_id, {'allergy-0': 'confirm'})
    assert PENICILLIN in ' | '.join(rows), rows


@pytest.mark.parametrize('ref', [None, 'Group/g1', ' %s' % ME, '#p1',
                                 'Patient/never-stored',
                                 'urn:uuid:never-stored'])
def test_an_allergy_tied_to_no_live_patient_is_never_reported_as_none_found(
        client, auth_headers, form, ref):
    """It is not shown to be this person's, so it is not listed; and the
    page must not say none were found, because one is on file.
    MUTATION: treat an unmatched record as somebody else's -> red."""
    html = _page(client, auth_headers, form(PATIENT, _allergy(ref)))
    assert 'Smith' in html and PENICILLIN not in html
    assert UNREAD in html and NONE_FOUND not in html
    assert 'part of the record could not be matched to this patient' in html


def test_another_persons_allergy_does_not_make_the_record_unread(
        client, auth_headers, form):
    """It names somebody else plainly, so it says nothing about this one.
    MUTATION: treat every record left out as unread -> red."""
    html = _page(client, auth_headers, form(
        PATIENT, OTHER, _allergy('Patient/other-patient'), subject_ref=ME))
    assert PENICILLIN not in html and UNREAD not in html
    assert NONE_FOUND in html


@pytest.mark.parametrize('whose', ['deleted', 'another account'])
def test_a_patient_who_is_not_live_here_does_not_explain_an_allergy(
        client, app, auth_headers, form, other_tenant_headers, tenant_id,
        whose):
    """MUTATION: count deleted patients, or every account's, as live -> red,
    one case each."""
    gone = R6Resource(
        resource_type='Patient', resource_json=json.dumps(OTHER),
        resource_id=OTHER['id'], tenant_id=(
            tenant_id if whose == 'deleted'
            else other_tenant_headers['X-Tenant-Id']))
    gone.is_deleted = whose == 'deleted'
    with app.app_context():
        db.session.add(gone)
        db.session.commit()
    html = _page(client, auth_headers, form(
        PATIENT, _allergy('Patient/other-patient')))
    assert 'Smith' in html and PENICILLIN not in html
    assert UNREAD in html and NONE_FOUND not in html


@pytest.mark.parametrize('ref', [
    'Patient/%(tenant)s-self', 'Device/d1', 'urn:uuid:never-stored', None])
def test_a_reading_tied_to_no_one_does_not_make_the_form_unread(
        client, auth_headers, form, tenant_id, ref):
    """The form lists no readings, so one it cannot tie to a patient hides
    nothing. A wearable connected before a patient is chosen files every
    reading under Patient/<account>-self, which is never stored (the default
    in r6/wearables/poller.py).
    MUTATION: let an Observation mark the record unread -> red."""
    reading = {'resourceType': 'Observation', 'id': 'reading-1',
               'status': 'final', 'code': {'coding': [
                   {'system': 'http://loinc.org', 'code': '8867-4'}]},
               'valueQuantity': {'value': 61, 'unit': '/min'}}
    if ref:
        reading['subject'] = {'reference': ref % {'tenant': tenant_id}
                              if '%' in ref else ref}
    html = _page(client, auth_headers, form(PATIENT, reading))
    assert 'Smith' in html and NONE_FOUND in html
    assert UNREAD not in html
