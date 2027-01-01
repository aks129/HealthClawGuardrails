"""An intake form is drafted for a person we can name, or not at all (#1309).

The app's form request names no patient. With two Patient records in one
account the draft was built for whichever row the database returned first, so
one person could check and hand over a form about another. Synthetic records
only.
"""

import copy
import json

import pytest

from models import db
from r6.actions.confirmations import ActionConfirmation
from r6.models import AuditEventRecord, R6Resource
from tests.actions.test_review_flow import (
    ALLERGY_A,
    MED_A,
    PATIENT,
    _get,
    _person,
    _post,
    _seed,
    _staged_form_fill,
)

SENTENCE = ("More than one patient record is connected here, so we can&#39;t "
            "tell whose form this is.")
OTHER = dict(copy.deepcopy(PATIENT), id="other-patient",
             name=[{"family": "Zzother", "given": ["Quinn"]}])


@pytest.fixture
def form(client, app, tenant_headers, auth_headers):
    def stage(*records, subject_ref=None):
        _seed(app, tenant_headers["X-Tenant-Id"], records)
        return _staged_form_fill(client, tenant_headers, auth_headers,
                                 subject_ref=subject_ref)
    return stage


@pytest.mark.parametrize("records", [
    (PATIENT, OTHER, MED_A, ALLERGY_A), (OTHER, PATIENT, MED_A, ALLERGY_A)])
def test_two_patient_records_and_no_name_draft_nothing(
        client, tenant_id, auth_headers, form, records):
    """MUTATION: take the first row again -> red."""
    action_id = form(*records)
    resp = _get(client, auth_headers, action_id)
    # 200, so a surface that relays this page shows it, not its own message
    # for a request that is over.
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert SENTENCE in html
    assert "fill in the clinic&#39;s own form" in html
    # Nobody's name, medicines or allergies, and nothing to approve.
    for word in ("Smith", "Zzother", "Metformin", "penicillin", 'name="nka"',
                 'id="approve-btn"'):
        assert word not in html, word
    # It can still be declined, through the address the relay rewrites.
    assert 'id="decline-btn"' in html
    assert f'action="/r6/actions/{action_id}/review"' in html
    [row] = [r for r in AuditEventRecord.query.filter_by(
        resource_id=action_id, tenant_id=tenant_id).all()
        if "review page rendered" in (r.detail or "")]
    assert row.detail == ("review page rendered; form not drafted: more than "
                          "one patient record")


def test_the_submit_is_refused_as_well_and_records_nothing(
        client, tenant_id, auth_headers, form):
    """A second record can arrive while the page is open. 422, not 409: the
    page reads a 409 as "You have already approved this request".
    MUTATION: drop the submit's own refusal -> red."""
    action_id = form(PATIENT)
    _seed(client.application, tenant_id, [OTHER])
    resp = _post(client, _person(client, auth_headers, action_id), action_id,
                 {"nka": "true"})
    assert resp.status_code == 422
    assert resp.get_json()["error"].startswith(
        "More than one patient record is connected here, so we can't tell "
        "whose form this is.")
    assert ActionConfirmation.query.filter_by(action_id=action_id).all() == []
    assert R6Resource.query.filter_by(
        resource_type="QuestionnaireResponse", tenant_id=tenant_id).all() == []
    [row] = [r for r in AuditEventRecord.query.filter_by(
        resource_id=action_id, tenant_id=tenant_id).all()
        if "review submit refused" in (r.detail or "")]
    assert row.detail == ("review submit refused; form not drafted: more "
                          "than one patient record")


def test_a_form_approved_before_the_second_record_is_not_called_unmade(
        client, tenant_id, auth_headers, form):
    """The approval is recorded, the send fails, a second record arrives and
    the person reloads. A form was made and may still be sent, so the page
    says so, and Decline still works. MUTATION: drop the earlier-approval
    check, or fix the heading at "can't make" -> red."""
    action_id = form(PATIENT)
    assert _post(client, _person(client, auth_headers, action_id), action_id,
                 {"nka": "true"}).status_code == 200
    _seed(client.application, tenant_id, [OTHER])
    html = _get(client, auth_headers, action_id).get_data(as_text=True)
    assert "You have already approved this form." in html
    assert "it may still be sent" in html
    assert '<h2 class="mb-3">We can&#39;t show this form</h2>' in html
    for untrue in ("have not made a form", "form and nothing was sent",
                   "can&#39;t make this form"):
        assert untrue not in html, untrue
    for word in ("Smith", "Zzother", 'id="approve-btn"'):
        assert word not in html, word
    details = [r.detail for r in AuditEventRecord.query.filter_by(
        resource_id=action_id, tenant_id=tenant_id).all()]
    assert ("review page rendered; form already approved, not shown: more "
            "than one patient record") in details
    declined = client.post(
        f"/r6/actions/{action_id}/decline", json={},
        headers=_person(client, auth_headers, action_id))
    assert declined.status_code == 200, declined.get_json()


def test_a_request_that_names_the_patient_is_drafted_for_that_one(
        client, auth_headers, form):
    """MUTATION: refuse on two rows whatever the request names -> red."""
    action_id = form(PATIENT, OTHER, MED_A,
                     subject_ref="Patient/other-patient")
    html = _get(client, auth_headers, action_id).get_data(as_text=True)
    assert "Zzother" in html and 'id="approve-btn"' in html
    assert "Smith" not in html and "Metformin" not in html


def test_a_deleted_record_and_another_accounts_do_not_count(
        client, app, auth_headers, form, tenant_id, other_tenant_headers):
    """MUTATION: count deleted rows, or every account's -> red."""
    gone = R6Resource(resource_type="Patient", resource_json=json.dumps(OTHER),
                      resource_id="other-patient", tenant_id=tenant_id)
    gone.is_deleted = True
    db.session.add(gone)
    db.session.commit()
    _seed(app, other_tenant_headers["X-Tenant-Id"],
          [dict(OTHER, id="elsewhere")])
    html = _get(client, auth_headers, form(PATIENT, MED_A)).get_data(
        as_text=True)
    assert "Smith" in html and 'id="approve-btn"' in html
