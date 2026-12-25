"""The visit brief's allergies, immunizations and reported medicines.

An empty allergy list is the dangerous case: read by a person or a model it
becomes "no known allergies", which only an explicit human attestation may
say. So the section is never empty when the records were read: it says none
are listed here and to tell the clinic about any.
"""

import json

import pytest

from r6.brief.engine import (
    ALLERGIES_NONE_LISTED,
    DOSE_NOT_LISTED,
    MEDICINE_UNNAMED,
    UNKNOWN,
    UNLABELLED,
    build_allergies,
    build_immunizations,
    build_medication_statements,
    build_medications,
    generate_brief,
)
from r6.models import AuditEventRecord, R6Resource, db

pytestmark = pytest.mark.extension

_URL = "/r6/fhir/AppointmentBrief"
_PREFIX = "https://healthclaw.io/fhir/StructureDefinition/brief-section-"
_SNOMED = "http://snomed.info/sct"
_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
_CVX = "http://hl7.org/fhir/sid/cvx"
_CANARY = "Zqcanary Patientname"


def _allergy(aid, code="91936005", system=_SNOMED, clinical="active",
             verification="confirmed"):
    out = {"resourceType": "AllergyIntolerance", "id": aid,
           "patient": {"reference": "Patient/p1"},
           "code": {"text": _CANARY, "coding": [
               {"system": system, "code": code, "display": _CANARY}]}}
    if clinical:
        out["clinicalStatus"] = {"coding": [{"code": clinical}]}
    if verification:
        out["verificationStatus"] = {"coding": [{"code": verification}]}
    return out


def _shot(sid, code="140", when="2025-10-06", status="completed"):
    out = {"resourceType": "Immunization", "id": sid, "status": status,
           "patient": {"reference": "Patient/p1"},
           "vaccineCode": {"text": _CANARY, "coding": [
               {"system": _CVX, "code": code, "display": _CANARY}]}}
    if when:
        out["occurrenceDateTime"] = when
    return out


def _statement(mid, status="active", code="7980", **extra):
    return {"resourceType": "MedicationStatement", "id": mid,
            "status": status, "subject": {"reference": "Patient/p1"},
            "medicationCodeableConcept": {"text": _CANARY, "coding": [
                {"system": _RXNORM, "code": code, "display": _CANARY}]},
            "dosage": [{"text": _CANARY}], **extra}


# --- allergies ----------------------------------------------------------------

def _only_the_none_listed_line(fields):
    assert [(f.value, f.source_id) for f in fields] == [
        (ALLERGIES_NONE_LISTED, "")]


def test_no_allergy_records_says_none_here_and_to_tell_the_clinic():
    _only_the_none_listed_line(build_allergies([]))
    said = ALLERGIES_NONE_LISTED.lower()
    assert "in these records" in said and "tell the clinic" in said
    assert "no known" not in said


@pytest.mark.parametrize("code", ["716186003", "409137002", "1631000175102"])
def test_a_no_known_allergy_code_never_reads_as_a_fact(code):
    _only_the_none_listed_line(build_allergies([_allergy("a1", code)]))


def test_an_absence_beside_a_real_allergy_leaves_only_the_allergy():
    [field] = build_allergies([_allergy("a1", "716186003"), _allergy("a2")])
    assert (field.label, field.value, field.source_id) == (
        "Allergy to penicillin", "Active", "a2")


@pytest.mark.parametrize("verification", ["refuted", "entered-in-error"])
def test_a_refuted_or_mistaken_allergy_is_left_out(verification):
    _only_the_none_listed_line(build_allergies(
        [_allergy("a1", verification=verification)]))


def test_an_allergy_is_never_hidden_for_its_status_or_its_code():
    """Hiding an allergy is the unsafe mistake: a past one, one with no
    status and one we cannot name are all listed, current ones first. A code
    we hold but cannot name stays apart from no code at all."""
    fields = build_allergies([
        _allergy("past", clinical="resolved"),
        _allergy("bare", clinical=None),
        _allergy("odd", code="999999999999"),
        {"resourceType": "AllergyIntolerance", "id": "nocode"},
        {"resourceType": "AllergyIntolerance", "id": "junk",
         "code": "x", "clinicalStatus": {"coding": []},
         "verificationStatus": ["x"]},
    ])
    assert [(f.source_id, f.label, f.value) for f in fields] == [
        ("odd", UNLABELLED, "Active"),
        ("bare", "Allergy to penicillin", "Status not listed"),
        ("nocode", UNKNOWN, "Status not listed"),
        ("junk", UNKNOWN, "Status not listed"),
        ("past", "Allergy to penicillin", "Resolved"),
    ]


def test_a_caller_that_did_not_read_allergies_claims_nothing():
    assert generate_brief([], [], [], [], {}).allergies == []
    assert generate_brief([], [], [], [], {}, allergies=[]).allergies


# --- immunizations ------------------------------------------------------------

def test_shots_are_named_by_code_newest_first():
    fields = build_immunizations([
        _shot("old", when="2019"), _shot("new"),
        _shot("undated", when=None), _shot("odd", code="99999"),
        {"resourceType": "Immunization", "id": "nocode",
         "status": "completed"}])
    assert [(f.source_id, f.value) for f in fields] == [
        ("new", "Given Oct 6, 2025"), ("odd", "Given Oct 6, 2025"),
        ("old", "Given 2019"), ("undated", "Date not listed"),
        ("nocode", "Date not listed")]
    assert "vaccine" in fields[0].label.lower()
    assert fields[1].label == UNLABELLED
    assert fields[-1].label == UNKNOWN


@pytest.mark.parametrize("status", ["not-done", "entered-in-error", "", None])
def test_a_shot_that_was_not_given_is_not_listed(status):
    assert build_immunizations([_shot("s1", status=status)]) == []


# --- medicines ----------------------------------------------------------------

@pytest.mark.parametrize("status", [
    "stopped", "completed", "on-hold", "not-taken", "entered-in-error", ""])
def test_stopped_medicines_are_left_out(status):
    assert build_medication_statements(
        [_statement("m1", status)], "2026-06-01") == []
    order = dict(_statement("m2", status), resourceType="MedicationRequest")
    assert build_medications([order]) == []


@pytest.mark.parametrize("end,listed", [
    ("2025-01-01", False), ("2026-05-31T10:00:00Z", False), ("2025", False),
    ("2026-06-01", True), ("2026", True), ("2027-01-01", True),
    (None, True), (["x"], True)])
def test_a_reported_medicine_that_has_ended_is_left_out(end, listed):
    fields = build_medication_statements(
        [_statement("m1", effectivePeriod={"start": "2020", "end": end})],
        "2026-06-01")
    assert bool(fields) is listed


def test_a_reported_medicine_is_named_by_code_and_says_it_was_reported():
    fields = build_medication_statements(
        [_statement("m1"), _statement("m2", "unknown", code="0")],
        "2026-06-01")
    assert [(f.label, f.value, f.source_type, f.source_id)
            for f in fields] == [
        ("Penicillin", f"Listed as taken. {DOSE_NOT_LISTED}",
         "MedicationStatement", "m1"),
        (MEDICINE_UNNAMED, DOSE_NOT_LISTED, "MedicationStatement", "m2")]


def _r5(adherence=None, status="recorded", **extra):
    """The R5/R6 shape, as tests/test_medication_statement.py stores it."""
    out = {"resourceType": "MedicationStatement", "id": "m5",
           "status": status, "medication": {"concept": {
               "text": _CANARY, "coding": [{
                   "system": _RXNORM, "code": "7980",
                   "display": _CANARY}]}}, **extra}
    if adherence:
        out["adherence"] = {"code": {"coding": [{"code": adherence}]}}
    return out


@pytest.mark.parametrize("adherence,value", [
    ("taking", f"Listed as taken. {DOSE_NOT_LISTED}"),
    ("taking-not-as-directed", f"Listed as taken. {DOSE_NOT_LISTED}"),
    (None, DOSE_NOT_LISTED), ("unknown", DOSE_NOT_LISTED)])
def test_a_recorded_r5_statement_is_listed_by_its_code(adherence, value):
    [field] = build_medication_statements([_r5(adherence)], "2026-06-01")
    assert (field.label, field.value) == ("Penicillin", value)


@pytest.mark.parametrize("statement", [
    _r5("stopped"), _r5("stopped-as-directed"), _r5("not-taking"),
    _r5("on-hold"), _r5(status="draft"), _r5(status="entered-in-error"),
    _r5("taking", effectivePeriod={"end": "2025-01-01"})])
def test_a_stopped_r5_statement_is_left_out(statement):
    assert build_medication_statements([statement], "2026-06-01") == []


def test_ended_medicines_are_left_out_when_no_date_is_given():
    ended = _statement("m1", effectivePeriod={"end": "2001-01-01"})
    assert generate_brief([], [], [], [], {}, medication_statements=[
        ended]).medication_statements == []


# --- the route ----------------------------------------------------------------

def _get(client, headers):
    r = client.get(_URL, headers=headers)
    assert r.status_code == 200
    return r, {
        e["url"][len(_PREFIX):]: [json.loads(f["valueString"])
                                  for f in e["extension"]
                                  if f["url"] == "field"]
        for e in r.get_json()["extension"]}


def test_the_route_serves_them_by_code_with_no_upstream_words(
        app, client, tenant_id, tenant_headers):
    with app.app_context():
        for res in (_allergy("a1"), _shot("s1"), _statement("m1"),
                    _statement("m2", "stopped")):
            db.session.add(R6Resource(
                resource_type=res["resourceType"], resource_id=res["id"],
                resource_json=json.dumps(res), tenant_id=tenant_id))
        # Another tenant's, which must not appear.
        db.session.add(R6Resource(
            resource_type="AllergyIntolerance", resource_id="other",
            resource_json=json.dumps(_allergy("other")),
            tenant_id="some-other-tenant"))
        db.session.commit()
        before = AuditEventRecord.query.filter_by(
            tenant_id=tenant_id, resource_type="AppointmentBrief").count()
    r, sections = _get(client, tenant_headers)
    assert _CANARY not in r.get_data(as_text=True)
    assert [f["sourceId"] for f in sections["allergies"]] == ["a1"]
    assert sections["allergies"][0]["label"] == "Allergy to penicillin"
    assert [f["sourceId"] for f in sections["immunizations"]] == ["s1"]
    # Reported medicines keep their own section: never merged into orders.
    assert [f["sourceId"] for f in sections["medication-statements"]] == ["m1"]
    assert sections["medications"] == []
    with app.app_context():
        assert AuditEventRecord.query.filter_by(
            tenant_id=tenant_id,
            resource_type="AppointmentBrief").count() == before + 1


def test_the_route_with_no_records_never_sends_an_empty_allergy_list(
        client, tenant_headers):
    _, sections = _get(client, tenant_headers)
    assert [f["value"] for f in sections["allergies"]] == [
        ALLERGIES_NONE_LISTED]
    assert sections["immunizations"] == []
    assert sections["medication-statements"] == []
