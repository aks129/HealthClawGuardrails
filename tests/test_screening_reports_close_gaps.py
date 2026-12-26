"""A mammogram or Pap filed as a report or a result counts as done, and its
absence is never "may be due".

Both rules read CPT-coded Procedures alone. Portals file these tests as a
DiagnosticReport or an Observation under a LOINC code, so a woman with last
year's mammogram report in her chart was told she may be due for one.

Synthetic data only.
"""

import json

import pytest

from r6.caregaps.evaluate import CARE_GAP_RULES, evaluate_care_gaps
from r6.caregaps.report import build_consumer_summary

pytestmark = pytest.mark.extension

LOINC = "http://loinc.org"
CPT = "http://www.ama-assn.org/go/cpt"
WOMAN = {"resourceType": "Patient", "gender": "female",
         "birthDate": "1975-05-01"}
RULES = ("mammography", "cervical-screening")
#: One code each: MG Breast Screening, and the cervical cytology report.
CODE = {"mammography": "24606-6", "cervical-screening": "47527-7"}


def _doc(rtype, code, date="2025-09-01", status="final", system=LOINC, **extra):
    doc = {"resourceType": rtype, "id": "r1", "status": status,
           "code": {"coding": [{"system": system, "code": code}]}, **extra}
    if date:
        doc["effectiveDateTime"] = date
    return doc


def _evaluate(rule_id, *docs, as_of="2026-01-01"):
    by_type = {"DiagnosticReport": [], "Observation": [], "Procedure": []}
    for doc in docs:
        by_type[doc["resourceType"]].append(doc)
    results = evaluate_care_gaps(
        WOMAN, observations=by_type["Observation"],
        procedures=by_type["Procedure"],
        reports=by_type["DiagnosticReport"], as_of=as_of)
    return next(r for r in results if r["rule_id"] == rule_id)


@pytest.mark.parametrize("rtype", ["DiagnosticReport", "Observation"])
@pytest.mark.parametrize("rule_id", RULES)
def test_a_coded_report_or_result_counts_as_done(rule_id, rtype):
    """MUTATION: drop either type from `also_in` -> red."""
    got = _evaluate(rule_id, _doc(rtype, CODE[rule_id]))
    assert (got["status"], got["last_done"]) == ("up_to_date", "2025-09-01")


def test_a_report_under_the_procedure_code_counts_too():
    """MUTATION: take the CPT codes out of the mammography rule -> red."""
    got = _evaluate("mammography", _doc("DiagnosticReport", "77067", system=CPT))
    assert got["status"] == "up_to_date"


@pytest.mark.parametrize("rule_id", RULES)
def test_nothing_found_is_ask_and_never_due(rule_id):
    """MUTATION: drop `unread_evidence` from either rule -> red."""
    got = _evaluate(rule_id)
    assert got["status"] == "indeterminate" and got["applicable"] is True
    [line] = [ln for ln in build_consumer_summary([got])["lines"]]
    assert line["status_label"] == "could not check"
    assert "Ask your doctor" in line["message"]
    assert "may be due" not in line["message"]


@pytest.mark.parametrize("rule_id", RULES)
def test_an_old_one_is_ask_too(rule_id):
    """One from 2015 does not show there was none since.
    MUTATION: drop the cadence comparison in `_most_recent` -> red."""
    got = _evaluate(rule_id, _doc("DiagnosticReport", CODE[rule_id], "2015-01-01"))
    assert got["status"] == "indeterminate" and got["last_done"] is None


@pytest.mark.parametrize("fields", [
    {"status": "registered"}, {"status": "cancelled"},
    {"status": "entered-in-error"}, {"status": "preliminary"},
    {"status": None}, {"status": ["final"]},
    {"date": None}, {"date": "2027-01-01"},
    {"dataAbsentReason": {"coding": [{"code": "not-performed"}]}},
])
@pytest.mark.parametrize("rtype", ["DiagnosticReport", "Observation"])
def test_a_report_that_does_not_show_it_was_done_closes_nothing(rtype, fields):
    """MUTATION, each run: drop the status check, or the `dataAbsentReason`
    check, in `_reports_done` -> red."""
    got = _evaluate("mammography", _doc(rtype, "24606-6", **fields))
    assert got["status"] == "indeterminate"


def test_a_partial_view_closes_nothing():
    """A spot view after a call-back is not the screening.
    MUTATION: add `37551-9` to the codes -> red."""
    got = _evaluate("mammography", _doc("Observation", "37551-9"))
    assert got["status"] == "indeterminate"


@pytest.mark.parametrize("rule, code", [("mammography", "24606-6"),
                                        ("cervical-screening", "19762-4")])
def test_text_is_never_read_as_a_code(rule, code):
    """The very code that closes the gap, written in `text` alone.
    MUTATION: have `_codes_of` return `text` too -> red."""
    coded = _doc("DiagnosticReport", code)
    assert _evaluate(rule, coded)["status"] == "up_to_date"
    named = {**coded, "code": {"text": code}}
    assert _evaluate(rule, named)["status"] == "indeterminate"


@pytest.mark.parametrize("rtype, finding", [
    ("DiagnosticReport", {"conclusion": "CANARY-FINDING",
                          "conclusionCode": [{"text": "CANARY-CODE"}]}),
    ("Observation", {"valueString": "CANARY-FINDING",
                     "interpretation": [{"text": "CANARY-CODE"}]}),
])
def test_the_finding_is_never_repeated(rtype, finding):
    """A report or result proves the test was done, never what it found.
    MUTATION: put `conclusion`, or `valueString`, in the note -> red."""
    got = _evaluate("mammography", _doc(rtype, "24606-6", **finding))
    summary = build_consumer_summary([got])
    assert "CANARY" not in json.dumps([got, summary])
    assert "not what it showed" in summary["lines"][0]["message"]


def test_only_the_two_rules_read_reports():
    """No other rule changed what closes it.
    MUTATION: give the A1c rule `also_in` -> red."""
    assert {r["id"] for r in CARE_GAP_RULES
            if r["satisfied_by"].get("also_in")} == set(RULES)


@pytest.mark.parametrize("path", ["/r6/fhir/Patient/$care-gaps",
                                  "/r6/fhir/AppointmentBrief"])
def test_a_stored_report_reaches_both_surfaces(
        app, client, tenant_id, tenant_headers, path):
    """MUTATION: drop `reports=` from either caller -> red."""
    from r6.models import R6Resource, db
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    ref = {"subject": {"reference": "Patient/p1"}}
    with app.app_context():
        for res in ({**WOMAN, "id": "p1"},
                    _doc("DiagnosticReport", "24606-6", today, **ref)):
            db.session.add(R6Resource(
                resource_type=res["resourceType"], resource_id=res["id"],
                resource_json=json.dumps(res), tenant_id=tenant_id))
        db.session.commit()
    r = client.get(path, headers=tenant_headers)
    body = r.get_data(as_text=True)
    if "care-gaps" in path:
        detail = next(json.loads(p["valueString"])
                      for p in r.get_json()["parameter"]
                      if p["name"] == "detail")
        assert [(d["status"], d["last_done"]) for d in detail
                if d["rule_id"] == "mammography"] == [("up_to_date", today)]
    assert "whether you are due for a cervical cancer screening" in body
    assert "whether you are due for a breast cancer screening" not in body
    assert "may be due for a breast cancer" not in body
