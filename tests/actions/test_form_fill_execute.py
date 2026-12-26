"""form-fill execute() end-to-end (Task 8).

execute() is now the real orchestration: reviewed QuestionnaireResponse ->
rendered PDF -> FHIR DocumentReference -> signed download link. These tests
pin the safety contract branch-by-branch (fail loud, never fabricate a
completed form) plus one full propose -> review -> confirm -> download
integration path on synthetic data with the allergy attestation satisfied.
"""
import hashlib
import hmac
import json

from models import db
from r6.actions.models import ProposedAction
from r6.actions.rails.form_fill import FormFillExecutor
from r6.actions import errors
from r6.models import R6Resource
from r6.sdc.documents import get_document_pdf_bytes

# Reuse the review-flow fixtures/helpers/constants verbatim.
from tests.actions.test_review_flow import (
    PATIENT, MED_A, ALLERGY_A, _seed, _staged_form_fill,
)
from tests import approval_helpers

BASE_URL = 'https://example.test'


def _reviewed_qr(subject_id='test-patient-1', nka=True):
    """A completed QuestionnaireResponse of the shape the review page persists:
    a subject, one medication, and the explicit NKA attestation boolean."""
    qr = {
        'resourceType': 'QuestionnaireResponse',
        'status': 'completed',
        'questionnaire': 'healthclaw-intake',
        'authored': '2026-07-11T12:00:00Z',
        'subject': {'reference': 'Patient/%s' % subject_id},
        'item': [
            {'linkId': 'medications', 'item': [
                {'linkId': 'medications.item', 'item': [
                    {'linkId': 'medications.item.name',
                     'answer': [{'valueString': 'Metformin 500 mg tablet'}]},
                ]},
            ]},
            {'linkId': 'allergies', 'item': [
                {'linkId': 'allergies.no-known-allergies',
                 'answer': [{'valueBoolean': nka}]},
            ]},
        ],
    }
    return qr


def _persist_qr(tenant, qr):
    row = R6Resource(resource_type='QuestionnaireResponse',
                     resource_json=json.dumps(qr), tenant_id=tenant)
    db.session.add(row)
    db.session.commit()
    return row.id


def _action(tenant, payload, action_id='act-form-fill-unit'):
    return ProposedAction(tenant_id=tenant, kind='form-fill', payload=payload,
                          id=action_id)


def _reviewed_action(tenant, qr_id, action_id='act-form-fill-unit'):
    """An action carrying the reviewed response the way the review route
    leaves it: the id AND the keyed digest of the row as stored (#1163).
    Stored and executing, as confirm leaves it before it calls execute():
    the rail records the document's id on that row (#1171)."""
    from r6.actions.confirmations import reviewed_answers_digest
    row = db.session.get(R6Resource, (tenant, 'QuestionnaireResponse', qr_id))
    action = _action(tenant, {
        'questionnaire': 'healthclaw-intake', 'body': 'x',
        'reviewed_qr_id': qr_id,
        'reviewed_qr_digest': reviewed_answers_digest(action_id,
                                                      row.resource_json)},
        action_id=action_id)
    action.status = 'executing'
    db.session.add(action)
    db.session.commit()
    return action


# ---------------------------------------------------------------------------
# Unit-level: the four safety branches of execute()
# ---------------------------------------------------------------------------

def test_execute_without_public_base_url_fails_loud(app, tenant_id, monkeypatch):
    monkeypatch.delenv('PUBLIC_BASE_URL', raising=False)
    with app.app_context():
        action = _action(tenant_id, {'questionnaire': 'healthclaw-intake',
                                     'body': 'x', 'reviewed_qr_id': 'whatever'})
        result = FormFillExecutor().execute(action)
    assert result.status == 'failed'
    assert result.error == errors.PROVIDER_NOT_CONFIGURED


def test_execute_without_reviewed_qr_is_needs_review(app, tenant_id, monkeypatch):
    """No reviewed QR -> the form was never human-reviewed. Never 'completed'."""
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        action = _action(tenant_id, {'questionnaire': 'healthclaw-intake',
                                     'body': 'x'})
        result = FormFillExecutor().execute(action)
    assert result.status == 'needs_review'
    assert result.status != 'completed'


def test_execute_missing_qr_row_is_stale_source_data(app, tenant_id, monkeypatch):
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        action = _action(tenant_id, {'questionnaire': 'healthclaw-intake',
                                     'body': 'x',
                                     'reviewed_qr_id': 'does-not-exist'})
        result = FormFillExecutor().execute(action)
    assert result.status == 'failed'
    assert result.error == errors.STALE_SOURCE_DATA


def test_a_soft_deleted_reviewed_qr_fails_loud_like_a_missing_one(
        app, tenant_id, monkeypatch):
    """#509. The comment above this query names deletion as the case it
    handles; the query did not filter `is_deleted`, so a tombstoned
    QuestionnaireResponse was loaded and RENDERED into a form submitted on a
    patient's behalf.

    Asserted against a live control in the same test, because "it failed" is
    only meaningful next to "and the identical live one succeeds". Without
    that half this passes if execute() is broken for everyone.

    MUTATION: drop `is_deleted=False` from the reviewed-QR query -> red, and
    the deleted answers are rendered as a completed form.
    """
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    _seed(app, tenant_id, [PATIENT, MED_A, ALLERGY_A])
    with app.app_context():
        live_id = _persist_qr(tenant_id, _reviewed_qr())
        live = FormFillExecutor().execute(_reviewed_action(tenant_id,
                                                           live_id))
        assert live.status == 'completed', (
            f'the live control did not complete ({live.error}); this test '
            'would pass for the wrong reason')

        gone_id = _persist_qr(tenant_id, _reviewed_qr())
        row = db.session.get(
            R6Resource, (tenant_id, 'QuestionnaireResponse', gone_id))
        row.is_deleted = True
        db.session.commit()

        result = FormFillExecutor().execute(_reviewed_action(
            tenant_id, gone_id, action_id='act-form-fill-gone'))

    assert result.status == 'failed', (
        'a deleted QuestionnaireResponse was rendered into a form')
    assert result.error == errors.STALE_SOURCE_DATA


def test_execute_happy_path_renders_persists_and_links(app, tenant_id,
                                                       monkeypatch):
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        qr_id = _persist_qr(tenant_id, _reviewed_qr())
        action = _reviewed_action(tenant_id, qr_id)
        result = FormFillExecutor().execute(action)

        assert result.status == 'completed', result.outcome
        docref_id = result.provider_ref
        assert docref_id
        assert result.outcome['document_reference_id'] == docref_id
        assert result.outcome['questionnaire_response_id'] == qr_id
        link = result.outcome['delivery_link']
        assert '/r6/sdc/documents/%s' % docref_id in link
        assert link.startswith(BASE_URL)

        # The DocumentReference exists for the tenant and carries real PDF bytes.
        pdf = get_document_pdf_bytes(tenant_id, docref_id)
        assert pdf and pdf.startswith(b'%PDF')


# ---------------------------------------------------------------------------
# The answers rendered are the answers reviewed (#1163)
# ---------------------------------------------------------------------------

#: The two reasons. No digest shows only that none was recorded; only a
#: mismatch shows the answers are not the reviewed ones.
NO_RECORD = 'there is no record of which answers were reviewed'
NOT_THE_REVIEWED = 'the answers on file are not the ones that were reviewed'


def _not_rendered(result, reason=NOT_THE_REVIEWED):
    assert result.status == 'needs_review', (result.status, result.outcome)
    assert result.provider_ref is None
    assert result.outcome['reason'].startswith(reason), result.outcome


def test_a_response_rewritten_after_review_is_not_rendered(
        app, tenant_id, monkeypatch):
    """MUTATION: skip the digest compare in execute() -> red, and the
    rewritten answers ("no known allergies") are rendered."""
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        qr_id = _persist_qr(tenant_id, _reviewed_qr(nka=False))
        action = _reviewed_action(tenant_id, qr_id)
        # Positive control: as reviewed, it renders.
        assert FormFillExecutor().execute(action).status == 'completed'

        row = db.session.get(
            R6Resource, (tenant_id, 'QuestionnaireResponse', qr_id))
        row.resource_json = json.dumps(_reviewed_qr(nka=True))
        db.session.commit()
        _not_rendered(FormFillExecutor().execute(action))


def test_a_planted_response_id_without_a_digest_is_not_rendered(
        app, tenant_id, monkeypatch):
    """MUTATION: treat an absent digest as a match in execute() -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        qr_id = _persist_qr(tenant_id, _reviewed_qr())
        _not_rendered(FormFillExecutor().execute(_action(
            tenant_id, {'questionnaire': 'healthclaw-intake', 'body': 'x',
                        'reviewed_qr_id': qr_id})), NO_RECORD)
        _not_rendered(FormFillExecutor().execute(_action(
            tenant_id, {'questionnaire': 'healthclaw-intake', 'body': 'x',
                        'reviewed_qr_id': qr_id,
                        'reviewed_qr_digest': 'f' * 64})))


def test_a_digest_made_without_the_key_is_not_rendered(
        app, tenant_id, monkeypatch):
    """Everything the digest covers is readable or guessable; the key is
    what a caller lacks.

    MUTATION: make reviewed_answers_digest a plain sha256 of its message
    -> red."""
    from r6.actions.confirmations import reviewed_answers_digest
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        qr_id = _persist_qr(tenant_id, _reviewed_qr())
        action = _reviewed_action(tenant_id, qr_id)
        stored = db.session.get(
            R6Resource, (tenant_id, 'QuestionnaireResponse', qr_id))
        message = ('reviewed-answers:' + action.id + ':' + json.dumps(
            json.loads(stored.resource_json), sort_keys=True,
            separators=(',', ':'), ensure_ascii=False)).encode('utf-8')
        # The message is the one the real digest is made over, so only the
        # key separates the forgeries below from it.
        from r6.actions import confirmations
        assert reviewed_answers_digest(
            action.id, stored.resource_json) == hmac.new(
                confirmations._digest_key(), message,
                hashlib.sha256).hexdigest()
        for forged in (hashlib.sha256(message).hexdigest(),
                       hmac.new(b'another-key', message,
                                hashlib.sha256).hexdigest()):
            _not_rendered(FormFillExecutor().execute(_action(
                tenant_id, dict(action.payload, reviewed_qr_digest=forged))))
        # Positive control: the real digest renders.
        assert FormFillExecutor().execute(action).status == 'completed'


def test_another_actions_digest_does_not_carry_over(
        app, tenant_id, monkeypatch):
    """The digest names the action, so a real review's id and digest copied
    into a second action's payload do not render there.

    MUTATION: drop the action id from the digest's message -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    with app.app_context():
        qr_id = _persist_qr(tenant_id, _reviewed_qr())
        reviewed = _reviewed_action(tenant_id, qr_id, action_id='act-a')
        assert FormFillExecutor().execute(reviewed).status == 'completed'
        copied = _action(tenant_id, dict(reviewed.payload), action_id='act-b')
        _not_rendered(FormFillExecutor().execute(copied))


# ---------------------------------------------------------------------------
# End-to-end: propose -> review (confirm the allergy) -> confirm -> download
# ---------------------------------------------------------------------------

def test_end_to_end_propose_review_confirm_download(client, app, tenant_headers,
                                                    auth_headers, action_registry,
                                                    monkeypatch):
    monkeypatch.setenv('PUBLIC_BASE_URL', BASE_URL)
    tenant = tenant_headers['X-Tenant-Id']
    # Real allergy (Penicillin) so the attestation is satisfied by CONFIRMING it
    # (not by NKA) — the human affirmatively confirms the allergy row.
    _seed(app, tenant, [PATIENT, MED_A, ALLERGY_A])
    action_id = _staged_form_fill(client, tenant_headers, auth_headers)

    # Review: act on the med and CONFIRM the real allergy (no NKA needed).
    review = client.post('/r6/actions/%s/review' % action_id,
                         headers=approval_helpers.approval_headers(
                             app, auth_headers, action_id),
                         json=approval_helpers.reviewed(
                             client, auth_headers, action_id,
                             {'med-0': 'yes', 'allergy-0': 'confirm'}))
    assert review.status_code == 200, review.get_data(as_text=True)
    assert review.get_json()['reviewed_qr_id']

    # Out-of-band confirm — mirrors tests/actions/test_confirm_is_commit.py::
    # _confirm (commit/review use the normal write token; confirm requires a
    # separately minted action-bound token).
    from r6.actions.confirmations import ACTION_APPROVAL_AUDIENCE
    from r6.stepup import generate_step_up_token
    from tests.approval_helpers import bound_operation
    approval_headers = dict(auth_headers)
    approval_headers['X-Step-Up-Token'] = generate_step_up_token(
        tenant, audience=ACTION_APPROVAL_AUDIENCE,
        operation=bound_operation(client.application, action_id))
    confirm = client.post('/r6/actions/%s/confirm' % action_id,
                          headers=approval_headers, json={})
    assert confirm.status_code == 200, confirm.get_data(as_text=True)
    assert confirm.get_json()['status'] == 'completed'

    # Pull the delivery link out of the persisted outcome.
    with app.app_context():
        row = db.session.get(ProposedAction, action_id)
        assert row.status == 'completed'
        outcome = json.loads(row.outcome_summary)
        link = outcome['delivery_link']
        docref_id = outcome['document_reference_id']
        assert row.external_ref == docref_id

    # GET the signed link (path + query) — the signature IS the credential, so
    # no tenant/step-up headers are supplied.
    from urllib.parse import urlparse, parse_qs
    parsed = urlparse(link)
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    resp = client.get(parsed.path, query_string=query)
    assert resp.status_code == 200
    assert resp.mimetype == 'application/pdf'
    assert resp.data.startswith(b'%PDF')
