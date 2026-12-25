"""A record whose status does not show the thing was done closes no gap.

A Procedure marked `not-done` closed a screening gap, so a screening that
never happened read as up to date. Only an Immunization's status was checked.

Synthetic data only.
"""

import json
from datetime import datetime, timezone

import pytest

from r6.caregaps.evaluate import (
    _ON_FILE_NOTES,
    CARE_GAP_RULES,
    evaluate_care_gaps,
)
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
OBSERVED = [i for i, s in RULES.items() if s["resource"] == "Observation"]
FINISHED = [(i, status) for i, s in RULES.items()
            for status in DONE[s["resource"]]]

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


def _said(row, voice):
    """The one line the person reads. In the sample voice it leaves out
    `note`, which is written to "you"."""
    [line] = build_consumer_summary([row], voice=voice)["lines"]
    return line["message"]


NOT_FOUND = {PATIENT: "didn't find", SAMPLE: "Nothing in these"}
UNFINISHED = {PATIENT: "but it isn't marked as finished.",
              SAMPLE: "show one that isn't marked as finished."}
NO_RESULT = {PATIENT: "but it doesn't show a result.",
             SAMPLE: "show one without a result."}


WORDED = [case for case in (
    ("diabetes-a1c", "preliminary"), ("mammography", "in-progress"),
    ("mammography", "not-done"), ("lipid-screening", None))
    if case[0] not in ASKS]
assert WORDED, "no rule left that says due: this test would check nothing"


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
@pytest.mark.parametrize("rule_id, status", WORDED)
def test_one_on_file_but_unfinished_is_not_called_not_found(
        rule_id, status, voice):
    """MUTATION: never look at what is on file, drop the `unfinished` wording
    or give it the `no-result` words, in either voice, or drop "elsewhere"
    from the note -> red."""
    nothing = _said(_row(rule_id), voice)
    found = _said(_row(rule_id, _record(rule_id, status)), voice)
    assert UNFINISHED[voice] in found
    assert NOT_FOUND[voice] not in found and "result" not in found
    assert ("You may already have had it elsewhere" in found) is (
        voice == PATIENT)
    # And with none on file, or only an old one, the usual words stand.
    old = _said(_row(rule_id, _record(rule_id, status, "2009-01-01")), voice)
    assert nothing == old and NOT_FOUND[voice] in nothing


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
def test_one_entered_in_error_is_not_called_found(voice):
    """MUTATION: drop the `entered-in-error` check in `_on_file` -> red."""
    wrong = _row("lipid-screening",
                 _record("lipid-screening", "entered-in-error"))
    assert _said(wrong, voice) == _said(_row("lipid-screening"), voice)


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
@pytest.mark.parametrize("status", ["not-done", "entered-in-error", None])
def test_a_flu_shot_not_given_keeps_the_usual_words(status, voice):
    """MUTATION: let `_on_file` speak of an Immunization -> red."""
    def _flu(*shots):
        results = evaluate_care_gaps(WOMAN, immunizations=shots,
                                     as_of="2026-01-01")
        return next(r for r in results if r["rule_id"] == "flu-immunization")

    shot = {"resourceType": "Immunization", "id": "i1", "status": status,
            "vaccineCode": {"coding": [{"code": "140"}]},
            "occurrenceDateTime": "2025-12-01"}
    assert _flu({**shot, "status": "completed"})["status"] == "up_to_date"
    row = _flu(shot)
    assert (row["status"], row["on_file"]) == ("due", None)
    assert _said(row, voice) == _said(_flu(), voice)
    assert "We didn't find one in your records" in row["note"]


def _absent(code):
    return {"dataAbsentReason": {"coding": [{"code": code}]}}


ABSENT = _absent("not-performed")
VALUE = {"valueQuantity": {"value": 120}}
#: (what the Observation holds, whether it closes the gap). A result may exist
#: when the reason is `masked` or `as-text`, so the words must be true of those.
RESULTS = [
    (ABSENT, False),
    (_absent("masked"), False),
    ({**_absent("as-text"), "text": {"div": "<div>5.4 %</div>"}}, False),
    ({"component": [ABSENT, ABSENT]}, False),
    ({**ABSENT, "valueString": None, "component": ["x", None]}, False),
    ({**ABSENT, "valueQuantity": {"value": None, "unit": "%"}}, False),
    ({**ABSENT, "valueQuantity": {"value": 0, "unit": "%"}}, True),
    ({"component": [ABSENT, VALUE]}, True),
    ({**ABSENT, "component": [VALUE]}, True),
    ({**ABSENT, "valueInteger": 0}, True),
    ({}, True),
]


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
@pytest.mark.parametrize("holds, closes_the_gap", RESULTS)
@pytest.mark.parametrize("rule_id", OBSERVED)
def test_a_final_record_that_shows_no_result_closes_nothing(
        rule_id, holds, closes_the_gap, voice):
    """MUTATION: ignore `_no_result`, its components, or a value beside the
    reason; take a unit with no number for a value; let `masked` or `as-text` count; drop the `no-result` wording, or
    say "has no result" again, in either voice -> red."""
    row = _row(rule_id, {**_record(rule_id, "final"), **holds})
    if closes_the_gap:
        assert (row["status"], row["on_file"]) == ("up_to_date", None)
        return
    assert (row["status"], row["on_file"]) == ("due", "no-result")
    said = _said(row, voice)
    assert NO_RESULT[voice] in said
    assert "has no result" not in said and "isn't marked" not in said
    assert NOT_FOUND[voice] not in said


def test_the_sample_voice_has_words_for_every_reason():
    """MUTATION: add a reason to `_ON_FILE_NOTES` alone -> red."""
    for why in _ON_FILE_NOTES:
        said = _said({**_row("lipid-screening"), "on_file": why}, SAMPLE)
        assert "These made-up records show one" in said, why


@pytest.mark.parametrize("rule_id, status", FINISHED)
def test_a_finished_record_still_closes_the_gap(rule_id, status):
    """MUTATION, one per status: take it out of `_DONE_STATUS` -> red."""
    assert _status(rule_id, _record(rule_id, status)) == "up_to_date"


def test_every_rule_that_reads_these_types_is_covered():
    """Six rules; the seventh reads Immunizations (#880). MUTATION: move one
    rule to a type not listed in DONE, or to the other type -> red."""
    assert len(RULES) == 6 and len(CARE_GAP_RULES) == 7
    assert len(OBSERVED) == 3
    assert len(FINISHED) == 3 * 1 + 3 * 3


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
    assert detail["mammography"] == (
        "up_to_date" if status == "completed"
        else "indeterminate" if "mammography" in ASKS else "due")
