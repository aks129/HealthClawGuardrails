"""The visit brief on records shaped as a real portal sends them (#1364).

A visit's vitals share a day with its labs, so sorted by date they took all
ten places and no laboratory result was shown; a height came twice, in two
units; a visit planned for a past day still read "Planned"; and most
conditions repeated "Recorded, name unavailable". Synthetic records only.
"""

import json
from datetime import datetime, timezone

import pytest

from r6.brief.engine import (
    PLANNED_DAY_PASSED,
    UNLABELLED,
    build_visits,
    generate_brief,
)
from tests.test_brief_routes import _URL, _store

pytestmark = pytest.mark.extension

_LOINC = "http://loinc.org"
_ICD10 = "http://hl7.org/fhir/sid/icd-10-cm"
LABS = [("2345-7", 95), ("2160-0", 0.9), ("718-7", 14)]


def _obs(oid, code, value, unit, category=None, when="2026-05-01T09:00:00Z"):
    out = {"resourceType": "Observation", "id": oid, "status": "final",
           "code": {"coding": [{"system": _LOINC, "code": code}]},
           "effectiveDateTime": when,
           "valueQuantity": {"value": value, "code": unit}}
    if category:
        out["category"] = [{"coding": [{"code": category}]}]
    return out


def _lab(code, value, when="2026-05-01T08:00:00Z"):
    return _obs(f"lab-{code}-{when}", code, value, "mg/dL", "laboratory", when)


def _vital(code, value, unit, oid=None, when="2026-05-01T09:00:00Z",
           category="vital-signs"):
    return _obs(oid or f"v-{code}", code, value, unit, category, when)


def _results(observations):
    return generate_brief([], [], observations, [], {}).labs


def test_labs_come_before_the_same_visits_vitals():
    """MUTATION: call build_labs(observations) in generate_brief -> red."""
    vitals = [_vital(code, 70 + n, "%", oid=f"v{n}") for n, code in enumerate(
        ["8867-4", "9279-1", "8310-5", "39156-5", "59408-5", "8480-6",
         "8462-4", "8302-2", "29463-7", "9843-4"])]
    ids = [f.source_id for f in _results(
        vitals + [_lab(c, v) for c, v in LABS])]
    assert [i.startswith("lab-") for i in ids[:3]] == [True] * 3
    assert len(ids) == 13 and not any(i.startswith("lab-") for i in ids[3:])


def test_a_vital_with_no_category_is_known_by_its_code():
    ids = [f.source_id for f in _results([
        _vital("8867-4", 70, "%", category=None), _lab("2345-7", 95)])]
    assert ids == ["lab-2345-7-2026-05-01T08:00:00Z", "v-8867-4"]


def test_a_result_that_does_not_say_what_it_is_counts_as_a_lab():
    """MUTATION: return "other" at the end of _result_group -> red."""
    unsaid = _obs("unsaid", "2345-7", 95, "mg/dL", when="2026-04-01")
    survey = _obs("survey", "2345-7", 1, "1", "survey")
    assert [f.source_id for f in _results(
        [_vital("8867-4", 70, "%"), survey, unsaid])] == [
        "unsaid", "v-8867-4", "survey"]


def test_of_one_days_readings_the_one_we_can_name_is_shown():
    """MUTATION: drop the UNLABELLED test in rank -> red."""
    [row] = _results([
        _vital("8302-2", 70, "[in_i]", "named"),
        _vital("3137-7", 70, "[in_i]", "unnamed", "2026-05-01T09:05:00Z")])
    assert row.source_id == "named"


def test_a_reading_the_lab_took_is_a_lab():
    rows = _results([_vital("2708-6", 97, "%", category="laboratory"),
                     _vital("59408-5", 98, "%")])
    assert len(rows) == 2


def test_each_vital_is_one_line_whatever_its_unit_or_code():
    """MUTATION: key _latest_vitals on the record -> red."""
    rows = _results([
        _vital("8302-2", 70, "[in_i]", "h-in"),
        _vital("8302-2", 178, "cm", "h-cm", when="2026-05-01T09:01:00Z"),
        _vital("3137-7", 177, "cm", "h-old", when="2020-01-01"),
        _vital("29463-7", 80, "kg", "w-kg", when="2026-05-01T09:01:00Z"),
        _vital("29463-7", 176, "[lb_av]", "w-lb")])
    assert {f.source_id for f in rows} == {"h-cm", "w-kg"}


def test_readings_with_no_code_share_one_line():
    """MUTATION: make each its own kind -> red."""
    odd = [dict(_vital("8867-4", n, "%", oid=f"x{n}"), code={})
           for n in range(12)]
    assert len(_results(odd + [_vital("8302-2", 70, "[in_i]", "h")])) == 2


def test_a_reading_with_no_value_never_hides_an_earlier_one():
    """MUTATION: drop the _obs_value test in _latest_vitals -> red."""
    empty = _vital("8302-2", 70, "[in_i]", "empty", when="2026-06-01")
    del empty["valueQuantity"]
    [row] = _results([_vital("8302-2", 70, "[in_i]", "shown"), empty])
    assert row.source_id == "shown"


def test_of_one_days_readings_the_one_we_can_show_is_kept():
    [row] = _results([
        _vital("8302-2", 70, "[in_i]", "shown"),
        _vital("8302-2", 17, "hands", "odd", when="2026-05-01T09:05:00Z")])
    assert row.source_id == "shown" and "70 in" in row.value


def test_other_records_only_fill_the_places_labs_leave():
    survey = [_obs(f"s{n}", "44261-6", n, "%", "survey") for n in range(12)]
    rows = _results(survey + [_lab(c, v) for c, v in LABS])
    assert [f.source_id[:3] for f in rows] == ["lab"] * 3 + [
        f"s{n}"[:3] for n in range(7)]
    many = [_lab("2345-7", 90 + n, f"2026-04-{n + 1:02}") for n in range(12)]
    # Ten labs, and the row that says there are more.
    rows = _results(survey + many)
    assert [f.source_id[:3] for f in rows] == ["lab"] * 10 + [""]


def test_an_odd_category_is_not_fatal():
    for category in ("laboratory", [None], [{"coding": "x"}], {"a": 1}):
        assert len(_results([dict(_lab("2345-7", 95), category=category)])) == 1


# --- visits -------------------------------------------------------------------

def _visit(status="planned", **when):
    return {"resourceType": "Encounter", "id": "e1", "status": status, **when}


@pytest.mark.parametrize("when", [
    {"period": {"start": "2026-05-31T10:00:00Z"}},
    {"period": {"start": "2026-05-30", "end": "2026-05-31"}},
    {"plannedStartDate": "2026-05-31"}, {"plannedEndDate": "2026-05-31"},
    {"period": {"start": "2025"}}])
def test_a_planned_visit_whose_day_passed_says_so(when):
    [row] = build_visits([_visit(**when)], "2026-06-01")
    assert row.value == PLANNED_DAY_PASSED


@pytest.mark.parametrize("when", [
    {"period": {"start": "2026-06-01"}}, {"period": {"start": "2026-07-01"}},
    {"period": {"start": "2026-05-31", "end": "2026-06-02"}},
    {"period": {"start": "2026"}}, {"period": {"start": "soon"}}, {},
    {"period": {"start": "2026-05-30", "end": "2026"}},
    {"meta": {"lastUpdated": "2020-01-01"}}])
def test_one_still_to_come_or_with_no_day_stays_planned(when):
    [row] = build_visits([_visit(**when)], "2026-06-01")
    assert row.value == "Planned"


def test_a_finished_visit_is_unchanged():
    [row] = build_visits(
        [_visit("finished", period={"start": "2026-05-01"})], "2026-06-01")
    assert row.value == "Finished"


def test_with_no_day_given_nothing_is_called_past():
    [row] = build_visits([_visit(period={"start": "2020-01-01"})])
    assert row.value == "Planned"


@pytest.mark.parametrize("hour,minute,day", [
    (11, 59, "2026-05-31"), (12, 0, "2026-06-01")])
def test_a_day_is_over_only_when_it_is_over_everywhere(hour, minute, day):
    """MUTATION: drop the 12 hours in today_everywhere -> red."""
    from r6.brief.routes import today_everywhere
    now = datetime(2026, 6, 1, hour, minute, tzinfo=timezone.utc)
    assert today_everywhere(now) == day


# --- conditions we cannot name ------------------------------------------------

def _condition(cid, code):
    return {"resourceType": "Condition", "id": cid,
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "code": {"coding": [{"system": _ICD10, "code": code}]}}


def test_conditions_we_cannot_name_are_one_line_with_the_count():
    """MUTATION: drop count_unnamed from generate_brief -> red."""
    rows = generate_brief([
        _condition("a", "Q99.98"), _condition("named", "I10"),
        _condition("b", "Q99.97"), _condition("c", "Q99.96")],
        [], [], [], {}).problems
    assert [(f.source_id, f.label) for f in rows] == [
        ("named", "High blood pressure (essential hypertension)"),
        ("", "3 conditions we can't name")]
    assert UNLABELLED not in str(rows)


def test_one_condition_we_cannot_name_still_has_its_line():
    [row] = generate_brief([_condition("a", "Q99.98")], [], [], [], {}).problems
    assert (row.label, row.source_id) == ("1 condition we can't name", "a")


# --- the endpoint -------------------------------------------------------------

def test_the_endpoint_waits_until_the_day_is_over_everywhere(
        app, client, tenant_id, tenant_headers, monkeypatch):
    """MUTATION: pass the UTC date in the route -> red."""
    monkeypatch.setattr("r6.brief.routes.today_everywhere",
                        lambda: "2020-01-02")
    for day in ("2020-01-01", "2020-01-02"):
        _store(app, dict(_visit(period={"start": day}), id=day), tenant_id)
    body = client.get(_URL, headers=tenant_headers).get_json()
    fields = [json.loads(f["valueString"]) for e in body["extension"]
              if e["url"].endswith("section-visits")
              for f in e["extension"] if f["url"] == "field"]
    assert {f["sourceId"]: f["value"] for f in fields} == {
        "2020-01-01": PLANNED_DAY_PASSED, "2020-01-02": "Planned"}


def test_the_endpoint_shows_all_of_it(app, client, tenant_id, tenant_headers):
    """Through redaction, which must keep the categories the order needs:
    only its category makes the first oxygen reading a lab.
    MUTATION: drop `category` in _resources_for -> red.
    MUTATION: do not pass today= in the route -> red."""
    for resource in [_vital("8867-4", 70 + n, "%", oid=f"v{n}",
                            when=f"2026-05-01T09:{n:02}:00Z")
                     for n in range(12)] + [
            _lab("2345-7", 95), _condition("a", "Q99.98"),
            _vital("2708-6", 97, "%", "o2-lab", when="2026-04-02",
                   category="laboratory"),
            _vital("59408-5", 98, "%", "o2-vital", when="2026-04-01"),
            _visit(period={"start": "2020-01-01"})]:
        _store(app, resource, tenant_id)
    body = client.get(_URL, headers=tenant_headers).get_json()
    rows = {e["url"].rsplit("section-", 1)[1]: [
        json.loads(f["valueString"]) for f in e["extension"]
        if f["url"] == "field"] for e in body["extension"]}
    assert [r["sourceId"] for r in rows["labs"]] == [
        "lab-2345-7-2026-05-01T08:00:00Z", "o2-lab", "v11", "o2-vital"]
    assert [r["value"] for r in rows["visits"]] == [PLANNED_DAY_PASSED]
    assert [r["label"] for r in rows["problems"]] == [
        "1 condition we can't name"]
