"""#893: NQF 0018 matches subjects the way care gaps and labs do, keeps a
patient whose birthDate is a year only, and ignores refuted Conditions.

Every request passes an explicit measurement period, so nothing here depends
on today's date (#1084).
"""

import json

from r6.models import R6Resource, db
from r6.quality.measures import evaluate_nqf0018
import pytest

pytestmark = pytest.mark.extension

URL = "/r6/fhir/Measure/nqf0018-controlling-high-bp/$evaluate-measure"
PERIOD = [{"name": "periodStart", "valueDate": "2026-01-01"},
          {"name": "periodEnd", "valueDate": "2026-12-31"}]


def _store(app, resource, tenant_id):
    with app.app_context():
        db.session.add(R6Resource(
            resource_type=resource["resourceType"],
            resource_json=json.dumps(resource),
            resource_id=resource.get("id"),
            tenant_id=tenant_id))
        db.session.commit()


def _seed(app, tenant_id, subject_ref, pid="p1"):
    """A controlled hypertensive patient whose Condition and Observation name
    the patient with `subject_ref`."""
    _store(app, {"resourceType": "Patient", "id": pid,
                 "birthDate": "1970-06-01"}, tenant_id)
    _store(app, {"resourceType": "Condition", "id": f"c-{pid}",
                 "clinicalStatus": {"coding": [{"code": "active"}]},
                 "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm",
                                      "code": "I10"}]},
                 "subject": {"reference": subject_ref}}, tenant_id)
    _store(app, {"resourceType": "Observation", "id": f"o-{pid}",
                 "status": "final",
                 "code": {"coding": [{"system": "http://loinc.org",
                                      "code": "85354-9"}]},
                 "subject": {"reference": subject_ref},
                 "effectiveDateTime": "2026-09-01",
                 "component": [
                     {"code": {"coding": [{"system": "http://loinc.org",
                                           "code": "8480-6"}]},
                      "valueQuantity": {"value": 132}},
                     {"code": {"coding": [{"system": "http://loinc.org",
                                           "code": "8462-4"}]},
                      "valueQuantity": {"value": 82}}]}, tenant_id)


def _pop(report, code):
    for g in report["group"]:
        for p in g["population"]:
            if p["code"]["coding"][0]["code"] == code:
                return p["count"]
    return None


def _individual(client, headers, subject="Patient/p1"):
    resp = client.post(URL, headers=headers, json={
        "resourceType": "Parameters", "parameter": PERIOD + [
            {"name": "subject", "valueReference": {"reference": subject}}]})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _summary(client, headers):
    resp = client.post(URL, headers=headers, json={
        "resourceType": "Parameters", "parameter": PERIOD})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


@pytest.mark.parametrize("ref", [
    "https://ehr.example.org/fhir/Patient/p1",
    "urn:uuid:p1",
])
def test_individual_matches_absolute_and_urn_uuid_subjects(
        client, app, tenant_id, tenant_headers, ref):
    _seed(app, tenant_id, ref)
    rep = _individual(client, tenant_headers)
    assert _pop(rep, "denominator") == 1
    assert _pop(rep, "numerator") == 1


@pytest.mark.parametrize("ref", [
    "https://ehr.example.org/fhir/Patient/p1",
    "urn:uuid:p1",
])
def test_summary_matches_absolute_and_urn_uuid_subjects(
        client, app, tenant_id, tenant_headers, ref):
    _seed(app, tenant_id, ref)
    rep = _summary(client, tenant_headers)
    assert _pop(rep, "denominator") == 1
    assert _pop(rep, "numerator") == 1


def test_subject_parameter_may_be_an_absolute_reference(
        client, app, tenant_id, tenant_headers):
    _seed(app, tenant_id, "Patient/p1")
    rep = _individual(client, tenant_headers,
                      subject="https://ehr.example.org/fhir/Patient/p1")
    assert _pop(rep, "numerator") == 1


@pytest.mark.parametrize("subject", [
    "https://ehr.example.org/fhir/Patient/p1",
    "urn:uuid:p1",
    "p1",
])
def test_report_subject_names_the_tenants_patient_not_the_ref_as_sent(
        client, app, tenant_id, tenant_headers, subject):
    """The individual MeasureReport names the Patient the measure ran on,
    Patient/<id> in this tenant, as it did before absolute subjects matched.
    An echoed absolute or urn:uuid reference would point at another server.

    MUTATION: pass the request's subject to build_individual_report -> red."""
    _seed(app, tenant_id, "Patient/p1")
    rep = _individual(client, tenant_headers, subject=subject)
    assert _pop(rep, "initial-population") == 1
    assert rep["subject"] == {"reference": "Patient/p1"}


def test_another_patients_absolute_reference_does_not_match(
        client, app, tenant_id, tenant_headers):
    _seed(app, tenant_id, "https://ehr.example.org/fhir/Patient/p2")
    rep = _individual(client, tenant_headers)
    assert _pop(rep, "denominator") == 0


def test_a_record_naming_no_patient_is_nobodys(
        client, app, tenant_id, tenant_headers):
    _seed(app, tenant_id, "Patient/p1")
    _store(app, {"resourceType": "Observation", "id": "o-anon",
                 "status": "final",
                 "code": {"coding": [{"system": "http://loinc.org",
                                      "code": "85354-9"}]},
                 "effectiveDateTime": "2026-11-01",
                 "component": [
                     {"code": {"coding": [{"system": "http://loinc.org",
                                           "code": "8480-6"}]},
                      "valueQuantity": {"value": 170}},
                     {"code": {"coding": [{"system": "http://loinc.org",
                                           "code": "8462-4"}]},
                      "valueQuantity": {"value": 110}}]}, tenant_id)
    rep = _individual(client, tenant_headers)
    # The later 170/110 has no subject, so the 132/82 still decides.
    assert _pop(rep, "numerator") == 1


def test_cohort_patient_with_no_id_collects_no_subjectless_records(
        client, app, tenant_id, tenant_headers, monkeypatch):
    # A Patient read back with no id must not match records that name no
    # patient: both sides of the comparison would be None. Every stored row
    # gets an id today, so the read is patched to drop it.
    _store(app, {"resourceType": "Patient", "birthDate": "1970-06-01"},
           tenant_id)
    _store(app, {"resourceType": "Condition",
                 "clinicalStatus": {"coding": [{"code": "active"}]},
                 "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm",
                                      "code": "I10"}]}}, tenant_id)
    _store(app, {"resourceType": "Observation", "status": "final",
                 "code": {"coding": [{"system": "http://loinc.org",
                                      "code": "85354-9"}]},
                 "effectiveDateTime": "2026-09-01",
                 "component": [
                     {"code": {"coding": [{"system": "http://loinc.org",
                                           "code": "8480-6"}]},
                      "valueQuantity": {"value": 132}},
                     {"code": {"coding": [{"system": "http://loinc.org",
                                           "code": "8462-4"}]},
                      "valueQuantity": {"value": 82}}]}, tenant_id)
    original = R6Resource.to_fhir_json

    def _no_patient_id(self):
        res = original(self)
        if res.get("resourceType") == "Patient":
            res.pop("id", None)
        return res

    monkeypatch.setattr(R6Resource, "to_fhir_json", _no_patient_id)
    rep = _summary(client, tenant_headers)
    assert _pop(rep, "initial-population") == 1
    assert _pop(rep, "denominator") == 0
    assert _pop(rep, "numerator") == 0


# --- birthDate precision -------------------------------------------------

def _htn(status="active", verification=None):
    c = {"resourceType": "Condition",
         "clinicalStatus": {"coding": [{"code": status}]},
         "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm",
                              "code": "I10"}]}}
    if verification:
        c["verificationStatus"] = {"coding": [{"code": verification}]}
    return c


def _patient(birth_date):
    return {"resourceType": "Patient", "id": "p1", "birthDate": birth_date}


@pytest.mark.parametrize("birth_date,age,in_ip", [
    ("1970", 56, True),
    ("1970-06", 56, True),
    ("2008", 18, True),     # turns 18 in the period: in
    ("1940", 86, False),    # turns 86 in the period: out
])
def test_partial_birth_date_keeps_the_patient(birth_date, age, in_ip):
    r = evaluate_nqf0018(_patient(birth_date), [_htn()], [],
                         "2026-01-01", "2026-12-31")
    assert r["age"] == age
    assert r["in_initial_population"] is in_ip


def test_year_only_birth_date_reads_as_january_first():
    # The rule for a missing month and day: the first of the year (or month).
    # A mid-year period end then counts the birthday as already passed.
    r = evaluate_nqf0018(_patient("2008"), [_htn()], [],
                         "2026-01-01", "2026-06-30")
    assert r["age"] == 18
    r = evaluate_nqf0018(_patient("2008-07"), [_htn()], [],
                         "2026-01-01", "2026-06-30")
    assert r["age"] == 17


def test_unreadable_birth_date_still_drops_the_patient():
    r = evaluate_nqf0018(_patient("19x0"), [_htn()], [],
                         "2026-01-01", "2026-12-31")
    assert r["age"] is None
    assert r["in_initial_population"] is False


@pytest.mark.parametrize("birth_date", [
    "1970-", "1970-0", "1970-06-", "1970-06-1",   # a truncated month or day
    "1970-13", "1970-02-30",                      # no such month or day
    "19700",
])
def test_malformed_birth_date_is_unreadable_not_year_only(birth_date):
    """A truncated or impossible birthDate is malformed, not a partial date:
    it drops the patient as any unreadable birthDate does.

    MUTATION: test only the length, as before -> red."""
    r = evaluate_nqf0018(_patient(birth_date), [_htn()], [],
                         "2026-01-01", "2026-12-31")
    assert r["age"] is None
    assert r["in_initial_population"] is False


def test_full_birth_date_with_a_time_still_reads():
    r = evaluate_nqf0018(_patient("1970-06-01T00:00:00"), [_htn()], [],
                         "2026-01-01", "2026-12-31")
    assert r["age"] == 56


# --- verificationStatus -------------------------------------------------

def test_refuted_hypertension_is_not_a_diagnosis():
    r = evaluate_nqf0018(_patient("1970-06-01"),
                         [_htn(verification="refuted")], [],
                         "2026-01-01", "2026-12-31")
    assert r["has_hypertension"] is False
    assert r["in_denominator"] is False


def test_refuted_pregnancy_does_not_exclude():
    pregnancy = {"resourceType": "Condition",
                 "clinicalStatus": {"coding": [{"code": "active"}]},
                 "verificationStatus": {"coding": [{"code": "refuted"}]},
                 "code": {"coding": [{"system": "http://snomed.info/sct",
                                      "code": "77386006"}]}}
    r = evaluate_nqf0018(_patient("1970-06-01"), [_htn(), pregnancy], [],
                         "2026-01-01", "2026-12-31")
    assert r["denominator_exclusion"] is False
    assert r["in_denominator"] is True


def test_confirmed_hypertension_still_counts():
    r = evaluate_nqf0018(_patient("1970-06-01"),
                         [_htn(verification="confirmed")], [],
                         "2026-01-01", "2026-12-31")
    assert r["has_hypertension"] is True
