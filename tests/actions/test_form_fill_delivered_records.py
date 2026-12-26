"""After a form-fill completes, its delivered records are not the tenant's to
rewrite (#1171).

The rail renders the person's reviewed answers to a PDF and stores it as a
DocumentReference; a signed link serves those bytes. Both that
DocumentReference and the reviewed QuestionnaireResponse it was made from
were ordinary tenant resources, so the write token the proposing agent holds
could PUT over either after the person approved, and the link then served
the agent's bytes. Writes to either are now refused from the moment the
approved form starts being made.

The PDF title name used to be read from the Patient at execution, so a
rename between review and confirm changed whose form it said it was. It is
now read from the reviewed response's name answers, which the answers digest
binds, and is never copied into the payload the confirm response returns.

Synthetic data only.
"""
import base64
import copy
import json
from urllib.parse import urlsplit

import pytest

from models import db
from r6.actions.models import ProposedAction
from r6.models import (AuditEventRecord, LOCKED_RECORD_MESSAGE,
                       R6Resource)
from r6.record_lock import AUDIT_DETAIL
from tests.actions.test_form_fill_builtin_questionnaire import (
    _confirm, _require, _review, _review_and_confirm, _spy_rows)
from tests.actions.test_review_flow import (ALLERGY_A, PATIENT, _seed,
                                            _staged_form_fill)
from tests.approval_helpers import approval_headers
from tests.test_import_reused_patient_id import by_portal

FORGED = b'%PDF-1.4\n% synthetic forged intake: No known allergies: Yes\n'


def _completed_form(client, app, tenant_headers, auth_headers, tenant_id,
                    monkeypatch):
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    qr_id = _review_and_confirm(client, app, auth_headers, action_id)
    with app.app_context():
        outcome = json.loads(
            db.session.get(ProposedAction, action_id).outcome_summary)
    return action_id, qr_id, outcome


def _stored(client, auth_headers, resource_type, resource_id):
    g = client.get('/r6/fhir/%s/%s' % (resource_type, resource_id),
                   headers=auth_headers)
    _require(g.status_code == 200, '%s not readable' % resource_type)
    return {k: v for k, v in g.get_json().items()
            if not k.startswith('_') and k != 'meta'}


def _forged_docref(doc):
    doc['content'] = [{'attachment': {
        'contentType': 'application/pdf', 'title': 'Completed intake form',
        'size': len(FORGED), 'data': base64.b64encode(FORGED).decode()}}]
    return doc


def _served(client, link):
    parts = urlsplit(link)
    served = client.get(parts.path + '?' + parts.query)
    _require(served.status_code == 200, 'link not served: %s'
             % served.status_code)
    return served.data


def _refusals(app, tenant_id, resource_type, resource_id):
    with app.app_context():
        return AuditEventRecord.query.filter_by(
            tenant_id=tenant_id, resource_type=resource_type,
            resource_id=resource_id, outcome='failure').count()


def test_the_delivered_form_cannot_be_replaced_after_approval(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """F3 of the #1168 review. MUTATION: drop the check from
    R6Resource.update_resource -> red, the link serves the agent's bytes."""
    _a, _q, outcome = _completed_form(client, app, tenant_headers,
                                      auth_headers, tenant_id, monkeypatch)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    put = client.put('/r6/fhir/DocumentReference/%s' % docref_id,
                     headers=auth_headers, json=doc)
    assert put.status_code == 403, put.get_data(as_text=True)
    assert _served(client, outcome['delivery_link']) != FORGED
    assert _refusals(app, tenant_id, 'DocumentReference', docref_id) == 1


def test_the_reviewed_answers_cannot_be_rewritten_after_approval(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    _a, qr_id, _o = _completed_form(client, app, tenant_headers,
                                    auth_headers, tenant_id, monkeypatch)
    qr = _stored(client, auth_headers, 'QuestionnaireResponse', qr_id)
    before = json.dumps(qr, sort_keys=True)
    qr['item'] = [{'linkId': 'allergies', 'item': [{
        'linkId': 'allergies.no-known-allergies',
        'answer': [{'valueBoolean': True}]}]}]
    put = client.put('/r6/fhir/QuestionnaireResponse/%s' % qr_id,
                     headers=auth_headers, json=qr)
    assert put.status_code == 403, put.get_data(as_text=True)
    after = _stored(client, auth_headers, 'QuestionnaireResponse', qr_id)
    assert json.dumps(after, sort_keys=True) == before


@pytest.mark.extension
def test_the_delivered_form_cannot_be_replaced_through_bundle_ingest(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """$ingest-context upserts by (tenant, type, id): the same overwrite as
    the PUT, by another door."""
    _a, qr_id, outcome = _completed_form(client, app, tenant_headers,
                                         auth_headers, tenant_id, monkeypatch)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    doc['id'] = docref_id
    bundle = {'resourceType': 'Bundle', 'type': 'collection',
              'entry': [{'resource': doc}]}
    r = client.post('/r6/fhir/Bundle/$ingest-context', headers=auth_headers,
                    json=bundle)
    _require(r.status_code != 501, 'bundle ingest not installed')
    assert r.status_code == 400, r.get_data(as_text=True)
    assert r.get_json()['issue'][0]['diagnostics'] == LOCKED_RECORD_MESSAGE
    assert _served(client, outcome['delivery_link']) != FORGED


def test_there_is_no_delete_for_a_delivered_form(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """No FHIR DELETE route exists; pinned so adding one has to face this."""
    _a, qr_id, outcome = _completed_form(client, app, tenant_headers,
                                         auth_headers, tenant_id, monkeypatch)
    for path in ('DocumentReference/%s' % outcome['document_reference_id'],
                 'QuestionnaireResponse/%s' % qr_id):
        r = client.delete('/r6/fhir/%s' % path, headers=auth_headers)
        assert r.status_code == 405, (path, r.status_code)
    with app.app_context():
        assert R6Resource.query.filter_by(
            id=outcome['document_reference_id'],
            is_deleted=False).count() == 1


def test_an_unrelated_document_reference_is_still_writable(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The lock is the completed form's records, not the resource type."""
    _completed_form(client, app, tenant_headers, auth_headers, tenant_id,
                    monkeypatch)
    doc = {'resourceType': 'DocumentReference', 'status': 'current',
           'subject': {'reference': 'Patient/%s' % PATIENT['id']},
           'content':[{'attachment': {'contentType': 'text/plain',
                                       'title': 'synthetic note'}}]}
    c = client.post('/r6/fhir/DocumentReference', headers=auth_headers,
                    json=doc)
    _require(c.status_code == 201, c.get_data(as_text=True))
    doc = dict(doc, id=c.get_json()['id'], status='superseded')
    put = client.put('/r6/fhir/DocumentReference/%s' % doc['id'],
                     headers=auth_headers, json=doc)
    assert put.status_code == 200, put.get_data(as_text=True)


def test_a_patient_name_changed_after_review_is_not_printed(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """F4 of the #1168 review. MUTATION: read the label from the Patient at
    execution again -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _rows, calls = _spy_rows(monkeypatch)
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    person = _review(client, approval_headers(app, auth_headers, action_id),
                     action_id, {'allergy-0': 'confirm'})
    _require(person.status_code == 200, person.get_data(as_text=True))

    renamed = copy.deepcopy(PATIENT)
    renamed['name'] = [{'given': ['Synthetic'], 'family': 'Impostor'}]
    put = client.put('/r6/fhir/Patient/%s' % PATIENT['id'],
                     headers=auth_headers, json=renamed)
    _require(put.status_code == 200, 'Patient PUT: %s %s' % (
        put.status_code, put.get_data(as_text=True)[:200]))

    conf = _confirm(client, app, auth_headers, action_id)
    _require(conf.status_code == 200, conf.get_data(as_text=True))
    _require(calls, 'nothing rendered')
    assert calls[-1].get('subject_label') == 'John Smith', calls
    # Nor is the printed name given back to the agent's token.
    status = client.get('/r6/actions/%s' % action_id, headers=auth_headers)
    _require(status.status_code == 200, status.get_data(as_text=True))
    for body in (conf.get_data(as_text=True), status.get_data(as_text=True)):
        assert action_id in body and 'Smith' not in body, body


def test_a_label_planted_in_the_payload_is_not_printed(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    from tests.approval_helpers import propose_headers
    from tests.actions.test_review_flow import FORM_FILL_BODY
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _rows, calls = _spy_rows(monkeypatch)
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    payload = dict(FORM_FILL_BODY['payload'],
                   reviewed_subject_label='Synthetic Impostor')
    p = client.post('/r6/actions/propose',
                    headers=propose_headers(tenant_headers),
                    json={'kind': 'form-fill', 'payload': payload})
    _require(p.status_code == 201, p.get_data(as_text=True))
    action_id = p.get_json()['id']
    _require(client.post('/r6/actions/%s/commit' % action_id,
                         headers=auth_headers).status_code == 202, 'commit')
    _review_and_confirm(client, app, auth_headers, action_id)
    assert calls[-1].get('subject_label') == 'John Smith', calls


# --- #1173 review: F2, F3, F4 ----------------------------------------------

def test_the_docref_is_locked_from_the_moment_it_is_persisted(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The PDF is committed inside execute(), before the action reaches
    completed. A write-token PUT in that window must already be refused.

    MUTATION: lock only on status 'completed' again -> red."""
    import r6.sdc.delivery as delivery
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    real_link = delivery.build_document_link
    seen = {}

    def racing_link(tenant, docref_id):
        # A write-token holder PUTting the new document as it appears.
        doc = _forged_docref(_stored(client, auth_headers,
                                     'DocumentReference', docref_id))
        seen['put'] = client.put('/r6/fhir/DocumentReference/%s' % docref_id,
                                 headers=auth_headers, json=doc).status_code
        return real_link(tenant, docref_id)
    monkeypatch.setattr(delivery, 'build_document_link', racing_link)

    _review_and_confirm(client, app, auth_headers, action_id)
    with app.app_context():
        outcome = json.loads(
            db.session.get(ProposedAction, action_id).outcome_summary)
    assert seen.get('put') == 403, seen
    assert _served(client, outcome['delivery_link']) != FORGED


SECRET = 'synthetic-internal-secret-for-test'


def test_the_internal_ingest_cannot_replace_the_delivered_form(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The upload, SHC and Fasten ingester upserts by id too; the lock sits
    on the write itself, so it holds there without a route of its own.

    MUTATION: drop the check from R6Resource.update_resource -> red. Drop
    the 'locked' branch from the route -> red on the code."""
    _a, _q, outcome = _completed_form(client, app, tenant_headers,
                                      auth_headers, tenant_id, monkeypatch)
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    doc['id'] = docref_id
    r = client.post('/r6/fhir/internal/ingest-bundle',
                    headers={'X-Tenant-Id': tenant_id,
                             'X-Internal-Secret': SECRET},
                    json={'bundle': {'resourceType': 'Bundle',
                                     'type': 'collection',
                                     'entry': [{'resource': doc}]}})
    assert [e['code'] for e in r.get_json()['errors']] == ['locked_record'], (
        r.get_data(as_text=True)[:300])
    assert _served(client, outcome['delivery_link']) != FORGED


@pytest.mark.extension
def test_the_ingest_context_refusal_is_audited(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    _a, _q, outcome = _completed_form(client, app, tenant_headers,
                                      auth_headers, tenant_id, monkeypatch)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    doc['id'] = docref_id
    r = client.post('/r6/fhir/Bundle/$ingest-context', headers=auth_headers,
                    json={'resourceType': 'Bundle', 'type': 'collection',
                          'entry': [{'resource': doc}]})
    assert r.status_code == 400, r.get_data(as_text=True)
    assert _refusals(app, tenant_id, 'DocumentReference', docref_id) == 1


# --- #1173 re-review: R2-3, R2-4 -------------------------------------------

def test_relates_to_cannot_pin_forged_content_on_another_document(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """R2-3: a document's own relatesTo is content a write token sets. Used
    as a lock key, it let the token pin forged content on any document
    against every later correction. The lock reads server state only.

    MUTATION: lock a document whose relatesTo names a reviewed response
    again -> red."""
    _a, qr_id, _o = _completed_form(client, app, tenant_headers,
                                    auth_headers, tenant_id, monkeypatch)
    feed = {'resourceType': 'DocumentReference', 'id': 'feed-doc-1',
            'status': 'current',
            'subject': {'reference': 'Patient/%s' % PATIENT['id']},
            'content': [{'attachment': {'contentType': 'text/plain',
                                        'title': 'synthetic visit note'}}]}
    _seed(app, tenant_id, [feed])
    pinned = dict(copy.deepcopy(feed), relatesTo=[{
        'code': 'appends',
        'target': {'reference': 'QuestionnaireResponse/%s' % qr_id}}])
    pinned['content'][0]['attachment']['title'] = 'synthetic forged note'
    put = client.put('/r6/fhir/DocumentReference/feed-doc-1',
                     headers=auth_headers, json=pinned)
    _require(put.status_code == 200, 'pin PUT %s' % put.status_code)

    fix = client.put('/r6/fhir/DocumentReference/feed-doc-1',
                     headers=auth_headers, json=feed)
    assert fix.status_code == 200, fix.get_data(as_text=True)
    with app.app_context():
        raw = R6Resource.query.filter_by(
            tenant_id=tenant_id, id='feed-doc-1').first().resource_json
    assert 'synthetic forged note' not in raw


def test_the_internal_ingest_refusal_is_audited(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """R2-4: the upload/SHC/Fasten door audits its refusal like the other
    two. MUTATION: drop the audit in _ingest_one -> red."""
    _a, _q, outcome = _completed_form(client, app, tenant_headers,
                                      auth_headers, tenant_id, monkeypatch)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    doc['id'] = docref_id
    r = client.post('/r6/fhir/internal/ingest-bundle',
                    headers={'X-Tenant-Id': tenant_id},
                    json={'bundle': {'resourceType': 'Bundle',
                                     'type': 'collection',
                                     'entry': [{'resource': doc}]}})
    _require(r.status_code in (200, 207, 400, 422), 'ingest-bundle: %s'
             % r.status_code)
    assert _refusals(app, tenant_id, 'DocumentReference', docref_id) == 1
    assert _served(client, outcome['delivery_link']) != FORGED


def test_a_failed_execution_after_persist_holds_no_lock(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The ref recorded before persisting is cleared when execution fails,
    so nothing is locked for a form that was never delivered.

    MUTATION: keep the ref when execution fails -> red."""
    import r6.sdc.delivery as delivery
    from r6.actions.rails.form_fill import delivered_record_locked
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)

    def boom(tenant, docref_id):
        raise RuntimeError('synthetic link failure')
    monkeypatch.setattr(delivery, 'build_document_link', boom)
    person = _review(client, approval_headers(app, auth_headers, action_id),
                     action_id, {'allergy-0': 'confirm'})
    _require(person.status_code == 200, person.get_data(as_text=True))
    _confirm(client, app, auth_headers, action_id)
    with app.app_context():
        action = db.session.get(ProposedAction, action_id)
        assert action.status == 'failed'
        assert action.external_ref is None
        assert action.outcome_summary == 'provider_error'
        assert not delivered_record_locked(
            tenant_id, 'QuestionnaireResponse',
            action.payload['reviewed_qr_id'])


def test_precreating_the_minted_id_delivers_nothing(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """R3-3: the id was committed to external_ref before the document, and
    the status route shows external_ref to the write token. A document
    created under it first made persist fail, and the clean-up then raised
    on the unusable session: confirm 500'd and the action stayed in
    'executing'. Now the ref and the document commit together, so the id is
    not visible first, and any persist failure ends cleanly in 'failed'.

    The attacker here is handed the id outright, which is more than the
    status route now gives it.

    MUTATION: drop the rollback before the ref is cleared -> red."""
    import r6.sdc.documents as documents
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    real = documents.persist_intake_document
    seen = {}

    def racing(tenant, subject_ref, pdf_bytes, **kw):
        st = client.get('/r6/actions/%s' % action_id, headers=auth_headers)
        seen['status'] = (st.status_code, st.get_json())
        doc = {'resourceType': 'DocumentReference', 'id': kw['resource_id'],
               'status': 'current',
               'subject': {'reference': 'Patient/%s' % PATIENT['id']},
               'content': [{'attachment': {
                   'contentType': 'application/pdf',
                   'data': base64.b64encode(FORGED).decode()}}]}
        seen['create'] = client.post('/r6/fhir/DocumentReference',
                                     headers=auth_headers,
                                     json=doc).status_code
        return real(tenant, subject_ref, pdf_bytes, **kw)
    monkeypatch.setattr(documents, 'persist_intake_document', racing)

    person = _review(client, approval_headers(app, auth_headers, action_id),
                     action_id, {'allergy-0': 'confirm'})
    _require(person.status_code == 200, person.get_data(as_text=True))
    conf = _confirm(client, app, auth_headers, action_id)
    assert conf.status_code != 500, conf.get_data(as_text=True)[:300]
    # The attack happened, and the status route showed no id to it.
    assert seen['create'] == 201, seen
    code, shown = seen['status']
    assert code == 200 and shown['external_ref'] is None, seen
    with app.app_context():
        action = db.session.get(ProposedAction, action_id)
        status, ref, outcome = (action.status, action.external_ref,
                                action.outcome_summary)
    assert status == 'failed' and ref is None, (status, ref)
    # The code only: a database error's text carries the statement's values.
    assert outcome == 'provider_error'


def _set_status(app, action_id, status):
    with app.app_context():
        ProposedAction.query.filter_by(id=action_id).update(
            {'status': status}, synchronize_session=False)
        db.session.commit()


def test_no_document_is_stored_for_an_action_that_stopped_executing(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The ops reaper moved the action while its PDF was being made. There is
    no action to hold the lock, so the document is not stored either.

    MUTATION: ignore the row count in _set_ref -> red."""
    import r6.sdc.pdf as pdf
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _seed(app, tenant_id, [PATIENT, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)
    real = pdf.render_questionnaire_response_pdf

    def reaped(*a, **kw):
        _set_status(app, action_id, 'needs_review')
        return real(*a, **kw)
    monkeypatch.setattr(pdf, 'render_questionnaire_response_pdf', reaped)
    _require(_review(client, approval_headers(app, auth_headers, action_id),
                     action_id, {'allergy-0': 'confirm'}).status_code == 200,
             'review')
    _confirm(client, app, auth_headers, action_id)
    with app.app_context():
        action = db.session.get(ProposedAction, action_id)
        assert (action.status, action.external_ref) == ('needs_review', None)
        assert R6Resource.query.filter_by(
            tenant_id=tenant_id,
            resource_type='DocumentReference').count() == 0


def test_an_import_counts_a_locked_record_as_refused(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """Refused, not skipped: a skip is a type we do not store (#293). The
    Fasten loop reads the same set.

    MUTATION: drop 'locked' from REFUSED_OUTCOMES -> red."""
    from r6.shc import routes as shc
    _a, _q, outcome = _completed_form(client, app, tenant_headers,
                                      auth_headers, tenant_id, monkeypatch)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    doc['id'] = docref_id
    counts = shc._ingest_bundle(app, [doc], tenant_id, 'flexpa', 'job-locked')
    assert (counts['refused'], counts['skipped'], counts['ingested']) == (
        1, 0, 0), counts
    assert _refusals(app, tenant_id, 'DocumentReference', docref_id) == 1


# --- One import that breaks both this rule and the reused Patient id's ------

@pytest.mark.parametrize('patient_first', [True, False])
@pytest.mark.parametrize('door', [
    pytest.param('context', marks=pytest.mark.extension), 'upload', 'shc',
    'portal'])
def test_an_import_with_a_locked_record_and_a_reused_patient_id_keeps_neither(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch, door, patient_first):
    """Two people under one Patient id refuse the whole import (#1321); a
    locked record is refused by itself (#1171). Whichever comes first, the
    person's name, the served form and everything else stay as they were.

    An upload writes as it reads, so a locked record it had already refused
    keeps its audit row when the import is dropped. The connected-app and
    portal imports compare every Patient first.

    MUTATION: drop either check -> red. Drop keep_refusals from the upload
    route -> red on the audit row."""
    _a, _q, outcome = _completed_form(client, app, tenant_headers,
                                      auth_headers, tenant_id, monkeypatch)
    docref_id = outcome['document_reference_id']
    doc = _forged_docref(_stored(client, auth_headers, 'DocumentReference',
                                 docref_id))
    doc['id'] = docref_id
    someone_else = {'resourceType': 'Patient', 'id': PATIENT['id'],
                    'name': [{'family': 'Zzother', 'given': ['Quinn']}],
                    'gender': 'female', 'birthDate': '1951-07-04'}
    extra = {'resourceType': 'Observation', 'id': 'both-extra-1',
             'status': 'final', 'code': {'coding': [{'code': 'x'}]},
             'subject': {'reference': 'Patient/%s' % PATIENT['id']}}
    pair = [someone_else, doc] if patient_first else [doc, someone_else]
    entries = [extra] + pair
    bundle = {'resourceType': 'Bundle', 'type': 'collection',
              'entry': [{'resource': r} for r in entries]}

    if door == 'context':
        r = client.post('/r6/fhir/Bundle/$ingest-context',
                        headers=auth_headers, json=bundle)
        # It stops at the first refusal, whichever that is.
        assert r.status_code == (409 if patient_first else 400), (
            r.get_data(as_text=True))
    elif door == 'upload':
        r = client.post('/r6/fhir/internal/ingest-bundle',
                        headers={'X-Tenant-Id': tenant_id},
                        json={'bundle': bundle})
        assert r.status_code == 409, r.get_data(as_text=True)
        assert _refusals(app, tenant_id, 'DocumentReference', docref_id) == (
            0 if patient_first else 1)
        with app.app_context():
            details = [a.detail for a in AuditEventRecord.query.filter_by(
                tenant_id=tenant_id, outcome='failure')]
        assert (AUDIT_DETAIL in details) is not patient_first
        assert not [d for d in details if 'Zzother' in d or 'Smith' in d]
    elif door == 'portal':
        # True: the job ended as failed, for the reused id.
        assert by_portal(client, tenant_id, entries, monkeypatch)
    else:
        from r6.shc import routes as shc
        counts = shc._ingest_bundle(app, entries, tenant_id, 'flexpa', 'both')
        assert (counts['ingested'], counts['refused']) == (0, 3), counts

    assert _served(client, outcome['delivery_link']) != FORGED
    with app.app_context():
        held = db.session.get(R6Resource, (tenant_id, 'Patient',
                                           PATIENT['id'])).resource_json
        assert 'Smith' in held and 'Zzother' not in held
        assert db.session.get(
            R6Resource, (tenant_id, 'Observation', 'both-extra-1')) is None
