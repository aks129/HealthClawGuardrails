"""A medicine that is named only by reference (#1364).

A real portal sends MedicationRequest with `medicationReference` and no code
of its own; the RxNorm code is on a stored Medication. The visit brief and
the intake review never followed the reference, so every medicine read "we
can't show its name", and the intake asked the person whether they still
take each one.

The name comes from that Medication's code, through r6/terminology.py, and
only from a live Medication in the same tenant.
"""

import json

import pytest

from models import db
from r6.actions.vocabulary import MEDICINE_UNNAMED
from r6.medication_names import with_medication_names
from r6.models import R6Resource
from r6.redaction import apply_redaction
from r6.safe_read import referenced_id, referenced_patient_id
from tests.approval_helpers import propose_headers

_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
_CANARY = "Zqcanary Patientname"
_PATIENT = {"resourceType": "Patient", "id": "p1", "birthDate": "1970-01-01"}


def _order(ref="Medication/m1", **extra):
    return {"resourceType": "MedicationRequest", "id": "r1",
            "status": "active", "subject": {"reference": "Patient/p1"},
            "medicationReference": {"reference": ref, "display": _CANARY},
            **extra}


def _medication(code="314076", **extra):
    return {"resourceType": "Medication", "id": "m1",
            "code": {"text": _CANARY, "coding": [
                {"system": _RXNORM, "code": code, "display": _CANARY}]},
            **extra}


def _store(app, tenant, *resources, deleted=False):
    with app.app_context():
        for resource in resources:
            row = R6Resource(
                resource_type=resource["resourceType"],
                resource_json=json.dumps(resource),
                resource_id=resource["id"], tenant_id=tenant)
            row.is_deleted = deleted
            db.session.add(row)
        db.session.commit()


def _name(app, tenant, order):
    with app.app_context():
        [out] = with_medication_names([apply_redaction(order)], tenant)
    assert out["id"] == order["id"]
    assert _CANARY not in json.dumps(out)
    return (out.get("medicationCodeableConcept") or {}).get("text")


@pytest.mark.parametrize("ref", [
    "Medication/m1", "Medication/m1/_history/2",
    "https://portal.example/fhir/R4/Medication/m1", "urn:uuid:m1"])
def test_the_name_comes_from_the_referenced_medications_code(
        app, tenant_id, ref):
    _store(app, tenant_id, _medication())
    assert _name(app, tenant_id, _order(ref)) == "Lisinopril 10 mg"


@pytest.mark.parametrize("ref", [
    "Medication/other", "Patient/m1", "m1", "#m1", "", None,
    ["Medication/m1"], {"a": 1}, "Medication/../Medication/m1"])
def test_a_reference_we_cannot_follow_names_nothing(app, tenant_id, ref):
    _store(app, tenant_id, _medication())
    assert _name(app, tenant_id, _order(ref)) is None


@pytest.mark.parametrize("medication", [
    _medication(code="999999999"),
    _medication(status="entered-in-error"),
    {"resourceType": "Medication", "id": "m1", "code": {"text": _CANARY}},
    {"resourceType": "Medication", "id": "m1", "code": [_CANARY]},
    {"resourceType": "Medication", "id": "m1"}])
def test_a_medication_that_gives_no_name_never_lends_its_text(
        app, tenant_id, medication):
    _store(app, tenant_id, medication)
    assert _name(app, tenant_id, _order()) is None


@pytest.mark.parametrize("contained,name", [
    ([_medication()], "Lisinopril 10 mg"),
    ([None, "x", _medication(id="m2"), _medication()], "Lisinopril 10 mg"),
    ([_medication(status="entered-in-error")], None),
    ([dict(_medication(), resourceType="Substance")], None),
    ([_medication(id=None)], None), ({"a": 1}, None), (None, None)])
def test_a_medication_inside_the_record_names_it(
        app, tenant_id, contained, name):
    order = _order("#m1", contained=contained)
    assert _name(app, tenant_id, order) == name


def test_a_name_on_the_record_itself_wins(app, tenant_id):
    _store(app, tenant_id, _medication())
    order = _order(medicationCodeableConcept={
        "coding": [{"system": _RXNORM, "code": "6809"}]})
    assert _name(app, tenant_id, order) == "Metformin"


def test_a_code_we_cannot_name_gives_way_to_the_reference(app, tenant_id):
    _store(app, tenant_id, _medication())
    order = _order(medicationCodeableConcept={
        "coding": [{"system": _RXNORM, "code": "999999999"}]})
    assert _name(app, tenant_id, order) == "Lisinopril 10 mg"


def test_a_medication_inside_a_raw_record_is_still_redacted(app, tenant_id):
    """MUTATION: drop apply_redaction in _code -> red. It must not depend on
    each caller to redact first."""
    with app.app_context():
        [out] = with_medication_names(
            [_order("#m1", contained=[_medication()])], tenant_id)
    assert _CANARY not in json.dumps(out["medicationCodeableConcept"])


def test_an_absence_on_the_record_itself_is_not_replaced(app, tenant_id):
    """The record says something about its medicine, so it is left alone."""
    _store(app, tenant_id, _medication())
    order = _order(medicationCodeableConcept={"coding": [
        {"system": "http://snomed.info/sct", "code": "409137002"}]})
    assert _name(app, tenant_id, order).startswith("Recorded entry:")


def test_only_a_live_medication_in_the_same_tenant_is_read(app, tenant_id):
    """MUTATION: drop the tenant_id filter, or the is_deleted one -> red."""
    _store(app, "another-tenant", _medication())
    assert _name(app, tenant_id, _order()) is None
    _store(app, tenant_id, _medication(), deleted=True)
    assert _name(app, tenant_id, _order()) is None


def test_the_records_passed_in_are_not_changed(app, tenant_id):
    _store(app, tenant_id, _medication())
    orders = [apply_redaction(_order())]
    before = json.dumps(orders)
    with app.app_context():
        with_medication_names(orders, tenant_id)
    assert json.dumps(orders) == before


def test_a_reference_is_read_only_as_the_type_asked_for():
    """MUTATION: drop the type check in safe_read.referenced_id -> red. It is
    what keeps another record's id from being read as the patient's (#1312)."""
    assert referenced_id("Medication/m1", "Medication") == "m1"
    assert referenced_id("https://h/fhir/Medication/m1", "Patient") is None
    assert referenced_patient_id("Medication/m1") is None
    assert referenced_patient_id("Patient/p1") == "p1"


# --- the two pages ------------------------------------------------------------

@pytest.mark.extension
@pytest.mark.parametrize("stored,name", [
    (True, "Lisinopril 10 mg"), (False, MEDICINE_UNNAMED)])
def test_the_visit_brief_names_it(app, client, tenant_id, tenant_headers,
                                  stored, name):
    _store(app, tenant_id, _order(), *([_medication()] if stored else []))
    body = client.get("/r6/fhir/AppointmentBrief",
                      headers=tenant_headers).get_json()
    assert _CANARY not in json.dumps(body)
    [section] = [e for e in body["extension"]
                 if e["url"].endswith("/brief-section-medications")]
    [row] = [json.loads(f["valueString"]) for f in section["extension"]]
    assert (row["label"], row["sourceType"], row["sourceId"]) == (
        name, "MedicationRequest", "r1")


@pytest.mark.parametrize("stored", [True, False])
def test_the_intake_review_names_it(app, client, tenant_id, tenant_headers,
                                    auth_headers, stored):
    """MUTATION: drop the call in review._gather_content -> red."""
    _store(app, tenant_id, _PATIENT, _order(),
           *([_medication()] if stored else []))
    proposed = client.post("/r6/actions/propose", headers=propose_headers(
        tenant_headers), json={"kind": "form-fill", "payload": {
            "to": "Intake portal", "questionnaire": "healthclaw-intake",
            "body": "new patient intake form"}})
    action_id = proposed.get_json()["id"]
    assert client.post(f"/r6/actions/{action_id}/commit",
                       headers=auth_headers).status_code == 202
    page = client.get(f"/r6/actions/{action_id}/review",
                      headers=auth_headers).get_data(as_text=True)
    assert _CANARY not in page
    assert ("Lisinopril 10 mg" in page) is stored
    assert ("show its name" in page) is not stored
