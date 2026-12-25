"""A record whose status does not show the thing was done closes no gap.

A Procedure marked `not-done` closed a screening gap, so a screening that
never happened read as up to date. Only an Immunization's status was checked.

Synthetic data only.
"""

import json
from datetime import datetime, timezone

import pytest

from r6.caregaps.evaluate import CARE_GAP_RULES, evaluate_care_gaps
from r6.caregaps.report import build_consumer_summary
from r6.voice import PATIENT, SAMPLE

pytestmark = pytest.mark.extension

WOMAN = {"resourceType": "Patient", "id": "p1", "gender": "female",
         "birthDate": "1970-05-01"}
DIABETES = {"resourceType": "Condition", "id": "c1",
            "code": {"coding": [{"code": "44054006"}]}}
#: Every code in FHIR R4's list for each type (EventStatus for a Procedure,
#: ObservationStatus), by whether it shows the thing was done.
DONE = {"Procedure": ("completed",),
        "Observation": ("final", "amended", "corrected")}
NOT_DONE = {
    "Procedure": ("preparation", "in-progress", "not-done", "on-hold",
                  "stopped", "entered-in-error", "unknown"),
    "Observation": ("registered", "preliminary", "cancelled",
                    "entered-in-error", "unknown"),
}
#: A status nobody can read shows nothing either.
UNREADABLE = (None, "", ["completed", "final"], {"code": "final"})
RULES = {r["id"]: r["satisfied_by"] for r in CARE_GAP_RULES
         if r["satisfied_by"]["resource"] in DONE}


#: Rules that answer "ask your doctor" when they find nothing, never "due".
ASKS = {r["id"] for r in CARE_GAP_RULES if r.get("unread_evidence")}


def _record(rule_id, status, date="2025-12-01", rid="r1"):
    satisfied = RULES[rule_id]
    kind = satisfied["resource"]
    field = ("performedDateTime" if kind == "Procedure"
             else "effectiveDateTime")
    return {"resourceType": kind, "id": rid, "status": status, field: date,
            "code": {"coding": [{"code": min(satisfied["codes"])}]}}


def _row(rule_id, *records):
    kind = RULES[rule_id]["resource"]
    results = evaluate_care_gaps(
        WOMAN, conditions=[DIABETES], as_of="2026-01-01",
        observations=records if kind == "Observation" else (),
        procedures=records if kind == "Procedure" else ())
    return next(r for r in results if r["rule_id"] == rule_id)


def _status(rule_id, *records):
    return _row(rule_id, *records)["status"]


CASES = [(rule_id, status) for rule_id, s in RULES.items()
         for status in (*NOT_DONE[s["resource"]], *UNREADABLE)]


@pytest.mark.parametrize("rule_id, status", CASES)
def test_a_status_that_does_not_show_it_was_done_closes_nothing(
        rule_id, status):
    """MUTATION, one per status: add it to `_DONE_STATUS` -> red."""
    assert _status(rule_id, _record(rule_id, status)) == (
        "indeterminate" if rule_id in ASKS else "due")


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
@pytest.mark.parametrize("rule_id, status", [
    case for case in (
        ("diabetes-a1c", "preliminary"), ("mammography", "in-progress"),
        ("mammography", "not-done"), ("lipid-screening", None))
    if case[0] not in ASKS])
def test_one_on_file_but_unfinished_is_not_called_not_found(
        rule_id, status, voice):
    """MUTATION: drop the `finished=False` branch in evaluate.py, or the
    `unfinished` wording of the sample voice in report.py -> red."""
    def _said(*records):
        row = _row(rule_id, *records)
        [line] = build_consumer_summary([row], voice=voice)["lines"]
        return row["note"] + line["message"]
    nothing, found = _said(), _said(_record(rule_id, status))
    for absent in ("didn't find", "Nothing in these", "elsewhere"):
        assert absent not in found
    assert "isn't marked as finished" in found
    # And with none on file, or only an old one, the usual words stand.
    old = _said(_record(rule_id, status, "2009-01-01"))
    assert nothing == old and "didn't find" in nothing


@pytest.mark.parametrize("rule_id, status", [
    (rule_id, status) for rule_id, s in RULES.items()
    for status in DONE[s["resource"]]])
def test_a_finished_record_still_closes_the_gap(rule_id, status):
    """MUTATION, one per status: take it out of `_DONE_STATUS` -> red."""
    assert _status(rule_id, _record(rule_id, status)) == "up_to_date"


def test_every_rule_that_reads_these_types_is_covered():
    """Six rules; the seventh reads Immunizations (#880). MUTATION: move one
    rule to a type not listed in DONE -> red."""
    assert len(RULES) == 6 and len(CARE_GAP_RULES) == 7


def test_a_newer_one_not_done_does_not_hide_an_older_one_that_was():
    """MUTATION: return from `_most_recent` at the first record that does not
    count -> red."""
    assert _status("mammography",
                   _record("mammography", "not-done", "2025-12-01", "new"),
                   _record("mammography", "completed", "2025-02-01", "old"),
                   ) == "up_to_date"


@pytest.mark.parametrize("status", ["not-done", "completed"])
def test_a_stored_mammogram_that_was_not_done_is_not_reported_as_done(
        app, client, tenant_id, tenant_headers, status):
    """MUTATION: count `not-done` for a Procedure -> red."""
    from r6.models import R6Resource, db
    today = datetime.now(timezone.utc).date().isoformat()
    with app.app_context():
        for res in (WOMAN, _record("mammography", status, today)):
            db.session.add(R6Resource(
                resource_type=res["resourceType"], resource_id=res["id"],
                resource_json=json.dumps(res), tenant_id=tenant_id))
        db.session.commit()
    r = client.post("/r6/fhir/Patient/$care-gaps", headers=tenant_headers,
                    json={})
    out = {p["name"]: p["valueString"] for p in r.get_json()["parameter"]}
    detail = {d["rule_id"]: d["status"] for d in json.loads(out["detail"])}
    assert (detail["mammography"] == "up_to_date") is (status == "completed")
