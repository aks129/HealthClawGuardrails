"""The finished intake PDF: a form made from sample records says so.

A phone tester approved the intake form on the sample records and got a PDF
that looked like a real patient's: a full name, date of birth and medicines,
under our internal form name, with a machine timestamp in the footer. These
tests hold the label (never missed on a sample, never on a real person's
form), the title a clinic reads, and the date. Synthetic data only.
"""

import copy
import json
import re

import pytest
from flask import render_template

from models import db
from r6 import voice as voices
from r6.actions.rails.form_fill import FormFillExecutor
from r6.models import (
    RECORD_SOURCE_SYSTEM, AuditEventRecord, R6Resource)
from r6.sample_records import SAMPLE_PATIENT_ID, is_sample_patient
from r6.sdc.documents import get_document_pdf_bytes
from r6.sdc.intake import intake_questionnaire
from r6.sdc.pdf import SAMPLE_LABEL, render_questionnaire_response_pdf
from r6.seed import _built_in_resources, seed_demo_data
from tests.actions.test_form_fill_execute import (
    BASE_URL, _persist_qr, _reviewed_action, _reviewed_qr)
from tests.test_redaction_probes_multistep import pdf_text

#: Not in PUBLIC_TENANTS (tests/conftest.py), as a person's own account is.
PRIVATE = 'private-tenant-sample-label'


def _text(pdf):
    return ' '.join(pdf_text(pdf).split())


def _pages(pdf):
    return len(re.findall(rb'/Type\s*/Page\b', pdf))


def _finished_form(app, monkeypatch, patient_id, tenant=PRIVATE):
    """The text of the PDF the rail stores for this person's reviewed form."""
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        qr_id = _persist_qr(tenant, _reviewed_qr(subject_id=patient_id))
        result = FormFillExecutor().execute(_reviewed_action(tenant, qr_id))
        assert result.status == 'completed', result.outcome
        return _text(get_document_pdf_bytes(tenant, result.provider_ref))


def _store_patient(app, patient_id, source, tenant=PRIVATE, **extra):
    with app.app_context():
        db.session.add(R6Resource(
            'Patient', json.dumps({
                'resourceType': 'Patient', 'id': patient_id,
                'name': [{'family': 'Rivera', 'given': ['Maria']}],
                **extra}),
            resource_id=patient_id, tenant_id=tenant, source=source))
        db.session.commit()


# --- which forms carry the label ---------------------------------------------

def test_a_form_from_the_seeded_sample_is_labelled(app, monkeypatch):
    """MUTATION: do not pass `made_up` from the rail -> red."""
    with app.app_context():
        seed_demo_data(PRIVATE)
    text = _finished_form(app, monkeypatch, SAMPLE_PATIENT_ID)
    assert SAMPLE_LABEL in text


@pytest.mark.parametrize('source', ['fasten', 'upload', 'connected-app', None])
def test_a_real_persons_form_is_never_labelled(app, monkeypatch, source):
    """The sample person's own name does not make a record a sample.
    MUTATION: label every form, or go by the name -> red."""
    _store_patient(app, 'person-1', source)
    text = _finished_form(app, monkeypatch, 'person-1')
    assert 'New patient intake form' in text
    assert SAMPLE_LABEL not in text


def test_a_real_person_beside_the_sample_is_not_labelled(app, monkeypatch):
    """The form's own person decides, not the account. MUTATION: ask whether
    the tenant holds any sample record -> red."""
    with app.app_context():
        seed_demo_data(PRIVATE)
    _store_patient(app, 'person-1', 'upload')
    text = _finished_form(app, monkeypatch, 'person-1')
    assert 'New patient intake form' in text
    assert SAMPLE_LABEL not in text
    with app.app_context():
        assert is_sample_patient(PRIVATE, SAMPLE_PATIENT_ID)


def test_an_edited_sample_patient_is_still_a_sample(app, monkeypatch):
    """A rewrite clears the stored channel, and a sample seeded before the
    channel was recorded has none. MUTATION: read the channel alone -> red."""
    with app.app_context():
        seed_demo_data(PRIVATE)
        row = db.session.get(R6Resource,
                             (PRIVATE, 'Patient', SAMPLE_PATIENT_ID))
        row.update_resource(row.resource_json)
        db.session.commit()
        assert row.source is None
    assert SAMPLE_LABEL in _finished_form(app, monkeypatch, SAMPLE_PATIENT_ID)


@pytest.mark.parametrize('patient_id,source,sample', [
    (SAMPLE_PATIENT_ID, 'sample', True),
    # A sample person under another id: only the deleted row says so.
    ('persona-2', 'sample', True),
    # An import under the sample's id: only the deleted row says it is not.
    (SAMPLE_PATIENT_ID, 'upload', False)])
def test_a_deleted_patients_channel_still_decides(
        app, patient_id, source, sample):
    """A delete between the review and the PDF changes nothing.
    MUTATION: add is_deleted=False to the query -> red."""
    _store_patient(app, patient_id, source)
    with app.app_context():
        db.session.get(R6Resource, (PRIVATE, 'Patient', patient_id)
                       ).is_deleted = True
        db.session.commit()
        assert is_sample_patient(PRIVATE, patient_id) is sample


def test_an_import_under_the_samples_id_is_not_a_sample(app):
    """MUTATION: go by the id before the recorded channel -> red."""
    _store_patient(app, SAMPLE_PATIENT_ID, 'upload')
    with app.app_context():
        assert not is_sample_patient(PRIVATE, SAMPLE_PATIENT_ID)


@pytest.mark.parametrize('tag', [
    {'system': RECORD_SOURCE_SYSTEM, 'code': 'sample'},
    {'system': 'http://terminology.hl7.org/CodeSystem/v3-ActReason',
     'code': 'HTEST'}])
@pytest.mark.parametrize('source', ['upload', None])
def test_a_tag_inside_the_record_does_not_make_it_a_sample(app, tag, source):
    """An import or a write token can set one. MUTATION: read it -> red."""
    _store_patient(app, 'person-1', source, meta={'tag': [tag]})
    with app.app_context():
        assert not is_sample_patient(PRIVATE, 'person-1')


def test_a_public_demo_tenant_holds_samples_only(app, tenant_id):
    """PUBLIC_TENANTS is the list of made-up tenants, whatever the row says.
    MUTATION: drop the public-tenant check -> red."""
    _store_patient(app, 'persona-1', None, tenant=tenant_id)
    with app.app_context():
        assert is_sample_patient(tenant_id, 'persona-1')


def _patient_reads(tenant=PRIVATE):
    db.session.rollback()  # committed rows only
    return AuditEventRecord.query.filter_by(
        tenant_id=tenant, resource_type='Patient', event_type='read').all()


def test_the_patient_read_behind_the_label_is_audited(app, monkeypatch):
    """One row, committed with the form, naming no one.
    MUTATION: drop the audit call -> red."""
    _store_patient(app, 'person-1', 'upload')
    _finished_form(app, monkeypatch, 'person-1')
    with app.app_context():
        [row] = _patient_reads()
        assert (row.resource_id, row.outcome) == ('person-1', 'success')
        assert row.detail == 'intake pdf; sample check, record channel only'


def test_no_form_is_made_when_the_read_cannot_be_audited(app, monkeypatch):
    """MUTATION: swallow an audit failure -> red."""
    from r6 import sample_records

    def fail(**kwargs):
        raise RuntimeError('audit store down')
    monkeypatch.setattr(sample_records, 'audit', fail)
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    _store_patient(app, 'person-1', 'upload')
    with app.app_context():
        qr_id = _persist_qr(PRIVATE, _reviewed_qr(subject_id='person-1'))
        result = FormFillExecutor().execute(_reviewed_action(PRIVATE, qr_id))
        assert result.status == 'failed'
        assert R6Resource.query.filter_by(
            tenant_id=PRIVATE, resource_type='DocumentReference',
            is_deleted=False).count() == 0


def test_no_patient_is_not_called_a_sample(app):
    with app.app_context():
        assert not is_sample_patient(PRIVATE, None)
        assert not is_sample_patient(PRIVATE, 'nobody-here')


def test_the_samples_id_is_the_seeds_own():
    """The seed owns the id; r6/sample_records.py repeats it."""
    assert [r['id'] for r in _built_in_resources()
            if r['resourceType'] == 'Patient'] == [SAMPLE_PATIENT_ID]


# --- the label on the page ---------------------------------------------------

def _long_qr():
    qr = copy.deepcopy(_reviewed_qr())
    group = qr['item'][0]
    group['item'] = [copy.deepcopy(group['item'][0]) for _ in range(60)]
    return qr


def test_the_label_is_on_every_page():
    """MUTATION: draw it on the first page only -> red."""
    pdf = render_questionnaire_response_pdf(
        _long_qr(), intake_questionnaire(), made_up=True)
    assert _pages(pdf) >= 3
    assert _text(pdf).count(SAMPLE_LABEL) == _pages(pdf)


def test_no_label_unless_the_caller_says_so():
    text = _text(render_questionnaire_response_pdf(
        _long_qr(), intake_questionnaire()))
    assert 'New patient intake form' in text
    assert SAMPLE_LABEL not in text


# --- the words after approval ------------------------------------------------

@pytest.mark.parametrize('voice,to_a_doctor', [
    (voices.SAMPLE, False), (voices.PATIENT, True), (None, True)])
def test_the_finished_message_does_not_send_a_sample_to_a_doctor(
        app, voice, to_a_doctor):
    """MUTATION: drop the sample branch in _review_handlers.html -> red."""
    context = {} if voice is None else {
        'voice': voice, 'sample_banner': voices.SAMPLE_BANNER}
    with app.test_request_context():
        html = render_template(
            'action_review.html', action_id='act-1', demographics=[], meds=[],
            allergies=[], conditions=[], record_readable=True,
            record_reason='', **context)
    assert ('send it to your new doctor' in html) is to_a_doctor
    assert ('do not give it to a clinic' in html) is not to_a_doctor
