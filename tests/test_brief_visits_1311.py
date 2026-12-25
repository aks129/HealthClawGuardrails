"""A visit we can date is not pushed off the brief by one we cannot (#1311).

The visits list holds five. An undated visit was given the day we stored it,
so five of them read as visits on the import day and took every place, and
five entered in error did the same. Synthetic records only.
"""

import json

import pytest

from careagents.brief import parse_sections
from models import db
from r6.brief.engine import (
    MORE_VISITS, MORE_VISITS_NAME, SAMPLE_MORE_VISITS, build_visits,
    generate_brief)
from r6.models import R6Resource
from r6.voice import SAMPLE

pytestmark = pytest.mark.extension

STORED = "2026-12-20T09:00:00Z"
_NO_START = object()


def _visit(vid, start=_NO_START, status="finished", stored=STORED):
    enc = {"resourceType": "Encounter", "id": vid, "status": status,
           "class": {"system":
                     "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                     "code": "AMB"},
           "meta": {"lastUpdated": stored}}
    if start is not _NO_START:
        enc["period"] = {"start": start}
    return enc


def _ids(rows):
    return [r.source_id for r in rows]


@pytest.mark.parametrize("other", [
    lambda i: _visit(f"o{i}"),
    lambda i: {**_visit(f"o{i}"), "period": "2026"},
    lambda i: _visit(f"o{i}", start=None),
    lambda i: _visit(f"o{i}", start="last spring"),
    lambda i: _visit(f"o{i}", start=2026),
    lambda i: _visit(f"o{i}", start="99999-01-15"),
    lambda i: _visit(f"o{i}", start="99"),
    lambda i: _visit(f"o{i}", start="2026-13-40"),
    lambda i: {**_visit(f"o{i}"), "actualPeriod": "2026"},
    lambda i: {**_visit(f"o{i}"), "plannedStartDate": "2026-12-01"},
], ids=["no-period", "odd-period", "null", "words", "number", "long-year",
        "short-year", "no-such-day", "odd-actual", "finished-planned-day"])
def test_an_undated_visit_never_takes_a_dated_ones_place(other):
    """MUTATION: sort an undated visit by the day it was stored -> red."""
    real = _visit("real", "2019-03-04")
    rows = build_visits([other(i) for i in range(5)] + [real])
    assert _ids(rows)[0] == "real"
    assert rows[0].label == "Office visit (Mar 4, 2019)"
    assert len(rows) == 6


def test_an_undated_visit_shows_no_date():
    """MUTATION: show meta.lastUpdated -> red."""
    [row] = build_visits([_visit("v")])
    assert (row.label, row.value) == ("Office visit", "Finished")


def test_visits_entered_in_error_are_left_off_and_are_not_more():
    """MUTATION: list them, or count them as more -> red."""
    wrong = [_visit(f"w{i}", f"2026-11-0{i + 1}", "entered-in-error")
             for i in range(6)]
    [row] = build_visits(wrong + [_visit("real", "2019-03-04")])
    assert row.source_id == "real"
    assert build_visits(wrong) == []


def test_a_cancelled_visit_keeps_its_place():
    """Only entered-in-error says it never was one."""
    [row] = build_visits([_visit("v", "2026-11-01", "cancelled")])
    assert (row.source_id, row.value) == ("v", "Cancelled")


def test_dated_visits_read_newest_first_then_the_last_stored():
    rows = build_visits([
        _visit("u-old", stored="2026-01-01T00:00:00Z"), _visit("d-old", "2020"),
        _visit("u-new"), _visit("d-new", "2027-01-05")])
    assert _ids(rows) == ["d-new", "d-old", "u-new", "u-old"]


@pytest.mark.parametrize("n,more", [(4, False), (5, False), (6, True)])
def test_a_last_row_says_when_there_are_more(n, more):
    """With no number (#939). MUTATION: say it at five, never, or with a
    count -> red."""
    rows = build_visits([_visit(f"v{i}", f"2026-0{i + 1}-01")
                         for i in range(n)])
    assert len(rows) == min(n, 5) + more
    tail = [(r.label, r.value) for r in rows[5:]]
    assert tail == [("More visits",
                     "More on file \u2014 see your record")] * more


def test_the_last_row_on_made_up_records_does_not_say_your():
    rows = build_visits([_visit(f"v{i}", "2026-01-01") for i in range(6)],
                        SAMPLE)
    assert rows[-1].value == SAMPLE_MORE_VISITS
    assert "your" not in SAMPLE_MORE_VISITS


def test_the_brief_passes_the_voice_on():
    """MUTATION: call build_visits without the voice -> red."""
    brief = generate_brief([], [], [], [_visit(f"v{i}", "2026-01-01")
                                        for i in range(6)], {}, voice=SAMPLE)
    assert brief.visits[-1].value == SAMPLE_MORE_VISITS


def test_the_brief_answers_with_the_real_visit_first(
        client, tenant_headers, tenant_id):
    """Through the route, where every stored record has a lastUpdated."""
    for enc in [_visit(f"u{i}") for i in range(5)] + [
            _visit("w", "2026-11-01", "entered-in-error"),
            _visit("real", "2019-03-04")]:
        db.session.add(R6Resource(
            resource_type="Encounter", resource_json=json.dumps(enc),
            resource_id=enc["id"], tenant_id=tenant_id))
    db.session.commit()
    resp = client.get("/r6/fhir/AppointmentBrief", headers=tenant_headers)
    assert resp.status_code == 200
    rows = [(f["label"], f["value"])
            for f in parse_sections(resp.get_json())["visits"]]
    assert rows == ([("Office visit (Mar 4, 2019)", "Finished")]
                    + [("Office visit", "Finished")] * 4
                    + [(MORE_VISITS_NAME, MORE_VISITS)])


def test_a_visit_dated_the_newer_way_keeps_its_date_and_place():
    """R5 and R6 name it `actualPeriod`; our own demo history does too.
    MUTATION: read only `period` -> red."""
    newer = {**_visit("newer"), "actualPeriod": {"start": "2026-10-06T09:00Z"}}
    rows = build_visits([_visit(f"d{i}", f"201{i}-01-01") for i in range(5)]
                        + [newer])
    assert (rows[0].source_id, rows[0].label) == (
        "newer", "Office visit (Oct 6, 2026)")


@pytest.mark.parametrize("day", [
    {"plannedStartDate": "2027-01-05"}, {"period": {"start": "2027-01-05"}}])
def test_a_planned_visit_never_reads_as_one_that_happened(day):
    """MUTATION: do not read plannedStartDate, or drop "planned for" ->
    red."""
    [row] = build_visits([{**_visit("p", status="planned"), **day}])
    assert (row.label, row.value) == (
        "Office visit (planned for Jan 5, 2027)", "Planned")


def test_a_planned_visit_with_no_day_makes_none_up():
    [row] = build_visits([_visit("p", status="planned")])
    assert (row.label, row.value) == ("Office visit", "Planned")


def test_our_demo_history_shows_its_visit_dates():
    from r6.smbp.demo_history import _encounter
    [row] = build_visits([_encounter("e", "p", "2026-03-04")])
    assert row.label == "Office visit (Mar 4, 2026)"
