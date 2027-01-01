"""One record we cannot read costs its own row, never the brief (#1301).

Ingest stores a field of any shape. Here each field the brief reads takes
each odd value, beside a good record that must keep its row. Synthetic only.
"""

import copy
import json

import pytest
from sqlalchemy.exc import OperationalError

from r6.audit import AuditWriteError
from r6.brief import engine
from r6.brief.engine import (
    CONDITION_UNCLEAR,
    CHECK_WITH,
    MEDICINE_UNCLEAR,
    MORE_RESULTS_NAME,
    RECORD_UNREADABLE,
    build_labs,
    build_medications,
    build_problems,
    build_visits,
    generate_brief,
)

pytestmark = pytest.mark.extension

_MORE = ("More visits",
         "More on file that we couldn't read. Check with a doctor.")
_LOINC, _SNOMED = "http://loinc.org", "http://snomed.info/sct"
_ACT = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"


def _coded(system, code):
    return {"coding": [{"system": system, "code": code}]}


def _condition(**f):
    return {"resourceType": "Condition", "id": "c",
            "clinicalStatus": _coded("x", "active"),
            "code": _coded(_SNOMED, "44054006"), **f}


def _order(**f):
    return {"resourceType": "MedicationRequest", "id": "m", "status": "active",
            "medicationCodeableConcept": _coded(_RXNORM, "7980"), **f}


def _lab(**f):
    return {"resourceType": "Observation", "id": "o",
            "effectiveDateTime": "2026-01-01", "code": _coded(_LOINC, "4548-4"),
            "valueQuantity": {"value": 6.1, "unit": "%"}, **f}


def _visit(**f):
    return {"resourceType": "Encounter", "id": "e", "status": "finished",
            "class": {"system": _ACT, "code": "AMB"},
            "period": {"start": "2026-01-01"}, **f}


#: section: (generate_brief argument, a good record, the fields it reads)
_SECTIONS = {
    "problems": ("conditions", _condition(
        id="good", code=_coded(_SNOMED, "38341003")), _condition(), (
            "clinicalStatus", "verificationStatus", "code", "onsetDateTime",
            "onsetPeriod", "recordedDate")),
    "medications": ("medication_requests", _order(id="good"), _order(), (
        "status", "doNotPerform", "medicationCodeableConcept",
        "medicationReference")),
    "labs": ("observations", _lab(id="good"), _lab(), (
        "effectiveDateTime", "effectivePeriod", "issued", "code", "category",
        "valueQuantity", "valueCodeableConcept", "component")),
    "visits": ("encounters", _visit(id="good"), _visit(), (
        "status", "type", "class", "period", "meta")),
}
_ODD = [
    None, True, 0, 5, 1.5, 10 ** 400, "", "x", "2026-13-40", [], [5], [None],
    ["x"], {}, {"a": 1}, {"start": 5}, {"start": [1]}, {"lastUpdated": 5},
    {"value": 5, "unit": []}, {"value": 5, "code": {}}, {"value": 10 ** 400},
    {"coding": 5}, {"coding": [5]}, _coded([], "x"), _coded({}, {}),
    [_coded(5, 5)], [{"code": 5, "valueQuantity": 5}]]


@pytest.mark.parametrize("section,field", [
    (s, f) for s, (_, _, _, fields) in _SECTIONS.items() for f in fields])
def test_no_odd_field_takes_the_brief_or_a_good_record_down(section, field):
    """MUTATION: read the records without the guard -> red."""
    arg, good, odd, _ = _SECTIONS[section]
    for value in _ODD:
        for drop in ((), ("effectiveDateTime", "valueQuantity", "period")):
            record = {k: v for k, v in odd.items() if k not in drop}
            record[field] = value
            for records in ([record, good], [good, record]):
                kw = dict(conditions=[], medication_requests=[],
                          observations=[], encounters=[], care_gap_result={})
                kw[arg] = copy.deepcopy(records)
                rows = getattr(generate_brief(**kw), section)
                assert "good" in [r.source_id for r in rows], value


@pytest.mark.parametrize("fields", [
    {"effectiveDateTime": 5}, {"effectiveDateTime": [1]},
    {"effectiveDateTime": None, "effectivePeriod": 5},
    {"effectiveDateTime": None, "effectivePeriod": [1]},
    {"effectiveDateTime": None, "effectivePeriod": {"start": 5}},
    {"effectiveDateTime": None, "issued": 5}])
def test_a_lab_we_cannot_read_keeps_its_name_and_says_so(fields):
    """Its number is not shown: we cannot say when it is from. MUTATION: drop
    the record without a row -> red."""
    rows = build_labs([_lab(id="odd", **fields), _lab(id="good")])
    assert [(r.source_id, r.label, r.value) for r in rows] == [
        ("good", "Hemoglobin A1c", "6.1 % (Jan 1, 2026)"),
        ("odd", "Hemoglobin A1c", RECORD_UNREADABLE)]


def test_a_lab_we_cannot_read_is_counted_when_ten_others_fill_the_list():
    """MUTATION: put it before the ones we can read, or do not count it ->
    red."""
    labs = [_lab(id=f"l{i}") for i in range(10)]
    rows = build_labs([_lab(id="odd", effectiveDateTime=5)] + labs)
    assert [r.source_id for r in rows[:10]] == [f"l{i}" for i in range(10)]
    assert [(r.label, r.value[:12]) for r in rows[10:]] == [
        (MORE_RESULTS_NAME, "1 more on fi")]


@pytest.mark.parametrize("fields,label", [
    ({"period": 5}, "Office visit"), ({"period": {"start": 5}}, "Office visit"),
    ({"status": ["finished"]}, "Office visit"), ({"type": 5}, "Visit"),
    ({"period": None, "meta": 5}, "Office visit")])
def test_a_visit_we_cannot_read_says_so_after_the_others(fields, label):
    """MUTATION: drop the record without a row -> red."""
    rows = build_visits([_visit(id="odd", **fields), _visit(id="good")])
    assert [r.source_id for r in rows] == ["good", "odd"]
    assert (rows[1].label, rows[1].value) == (label, RECORD_UNREADABLE)


def test_visits_we_cannot_read_take_only_the_places_left():
    """MUTATION: list every one of them, or do not say there are more ->
    red."""
    odd = [_visit(id=f"x{i}", period=5) for i in range(9)]
    rows = build_visits(odd + [_visit(id="good")])
    assert [r.source_id for r in rows] == ["good", "x0", "x1", "x2", "x3", ""]
    assert (rows[5].label, rows[5].value) == _MORE
    assert len(build_visits(odd[:4] + [_visit(id="good")])) == 5


def test_a_visit_we_cannot_read_never_vanishes_behind_five_others():
    """It could be the one still to come. MUTATION: no last row -> red."""
    full = [_visit(id=f"v{i}") for i in range(5)]
    coming = _visit(id="odd", status="planned", period={"start": 20270105})
    rows = build_visits(full + [coming])
    assert [r.source_id for r in rows] == [f"v{i}" for i in range(5)] + [""]
    assert (rows[5].label, rows[5].value) == _MORE
    assert len(build_visits(full)) == 5


@pytest.mark.parametrize("fields", [
    {}, {"valueQuantity": None}, {"valueCodeableConcept": None},
    {"component": []}])
def test_no_result_and_a_bad_date_is_left_off_and_not_counted(fields):
    """Like any lab with no result. MUTATION: read the date first -> red."""
    odd = {k: v for k, v in _lab(id="odd", effectiveDateTime=5).items()
           if k != "valueQuantity"}
    odd.update(fields)
    assert build_labs([odd]) == []
    full = [_lab(id=f"l{i}") for i in range(10)]
    assert len(build_labs(full + [odd])) == 10


@pytest.mark.parametrize("fields", [
    {"effectiveDateTime": 5}, {"valueQuantity": 5},
    {"valueQuantity": {"value": "72"}}])
@pytest.mark.parametrize("code", ["8867-4", "4548-4"])
def test_a_result_we_cannot_read_never_vanishes_behind_ten_others(
        code, fields):
    """A vital sign too, though one we can read is not counted. MUTATION:
    count labs only -> red."""
    full = [_lab(id=f"l{i}") for i in range(10)]
    pulse = _lab(id="odd", code=_coded(_LOINC, code), **fields)
    rows = build_labs(full + [pulse])
    assert [r.source_id for r in rows] == [f"l{i}" for i in range(10)] + [""]
    assert rows[10].value.startswith("1 more on file")
    fine = _lab(id="fine", code=_coded(_LOINC, "8867-4"),
                effectiveDateTime="2020-01-01")
    assert len(build_labs(full + [fine])) == 10


@pytest.mark.parametrize("vq,row", [
    (5, True), ("6.1", True), ([], True), (True, True),
    ({"value": "6.1", "unit": "%"}, True), ({"value": True}, True),
    ({"value": 10 ** 400}, True), ({"value": [6.1]}, True),
    (None, False), ({}, False), ({"unit": "%"}, False),
    ({"value": None}, False)])
def test_a_number_we_cannot_read_says_so_and_no_number_is_left_off(vq, row):
    """A lab that vanished would look not done. MUTATION: leave off a number
    we cannot read -> red."""
    want = [("odd", "We couldn't read this result (Jan 1, 2026)")] * row
    assert [(r.source_id, r.value) for r in build_labs(
        [_lab(id="odd", valueQuantity=vq)])] == want
    panel = {"resourceType": "Observation", "id": "odd",
             "effectiveDateTime": "2026-01-01",
             "code": _coded(_LOINC, "85354-9"), "component": [
                 {"code": _coded(_LOINC, "8480-6"), "valueQuantity": vq},
                 {"code": _coded(_LOINC, "8462-4"),
                  "valueQuantity": {"value": 80, "unit": "mm[Hg]"}}]}
    assert [(r.source_id, r.value) for r in build_labs([panel])] == want


def _fails_on(monkeypatch, name, exc):
    """Make reading the record whose id is "odd" raise `exc`."""
    real = getattr(engine, name)

    def read(record, *args):
        if record.get("id") == "odd":
            raise exc
        return real(record, *args)
    monkeypatch.setattr(engine, name, read)


def test_a_condition_or_medicine_that_fails_keeps_a_row(monkeypatch):
    """No shape we know of still gets this far. MUTATION: drop the record
    without a row -> red."""
    _fails_on(monkeypatch, "_code_text", TypeError("odd"))
    _fails_on(monkeypatch, "_medication_display", TypeError("odd"))
    rows = build_problems([_condition(id="odd"), _condition(id="good")])
    assert [(r.source_id, r.value) for r in rows] == [
        ("good", "Active"), ("odd", CONDITION_UNCLEAR)]
    rows = build_medications([_order(id="odd"), _order(id="good")])
    assert [r.source_id for r in rows] == ["odd", "good"]
    assert rows[0].value == MEDICINE_UNCLEAR + CHECK_WITH
    # An order NOT to use one says so even when its name is what failed.
    [row] = build_medications([_order(id="odd", doNotPerform=True)])
    assert row.label.startswith("Order not to use: ")


@pytest.mark.parametrize("exc", [
    OperationalError("select", {}, Exception("gone")), AuditWriteError("no")])
def test_a_database_or_audit_failure_is_not_an_odd_record(monkeypatch, exc):
    """MUTATION: catch every exception -> red."""
    for name, build, record in (
            ("_code_text", build_problems, _condition),
            ("_medication_display", build_medications, _order),
            ("_obs_value", build_labs, _lab),
            ("_encounter_display", build_visits, _visit)):
        with monkeypatch.context() as m:
            _fails_on(m, name, exc)
            with pytest.raises(type(exc)):
                build([record(id="odd")])


def _store(app, tenant_id, *records):
    from tests.test_share_bundle import _seed_resource
    for r in records:
        _seed_resource(app, r["resourceType"], r, tenant_id)


def test_the_route_answers_with_an_odd_record_of_every_kind(
        app, client, auth_headers, tenant_id, caplog):
    """Stored, redacted and read back. The log has no word of the record."""
    _store(app, tenant_id, _condition(onsetPeriod=5), _order(status=[]),
           _lab(effectiveDateTime=[987654]), _visit(period="Zzcanary"),
           {k: v for k, v in _lab(id="bp", component=5).items()
            if k != "valueQuantity"})
    resp = client.get("/r6/fhir/AppointmentBrief", headers=auth_headers)
    assert resp.status_code == 200
    rows = [json.loads(e["valueString"])
            for s in resp.get_json()["extension"] for e in s["extension"]
            if e["url"] == "field"]
    assert {"c", "m", "o", "e", "bp"} <= {r["sourceId"] for r in rows}
    assert [r["value"] for r in rows if r["sourceId"] in ("o", "e")] == [
        RECORD_UNREADABLE] * 2
    for kind in ("lab", "visit"):
        assert f"a {kind} could not be read" in caplog.text
    assert "Zzcanary" not in caplog.text + resp.get_data(as_text=True)
    assert "987654" not in caplog.text


@pytest.mark.parametrize("where,exc", [
    ("_resources_for", OperationalError("select", {}, Exception("gone"))),
    ("record_audit_event", AuditWriteError("no"))])
def test_the_route_still_fails_when_a_read_or_its_audit_does(
        app, client, auth_headers, tenant_id, monkeypatch, where, exc):
    """MUTATION: answer 200 with an empty brief -> red."""
    from r6.brief import routes

    def fail(*args, **kwargs):
        raise exc
    monkeypatch.setattr(routes, where, fail)
    app.config["PROPAGATE_EXCEPTIONS"] = False
    monkeypatch.setitem(app.config, "TESTING", False)
    resp = client.get("/r6/fhir/AppointmentBrief", headers=auth_headers)
    assert resp.status_code >= 500


@pytest.mark.parametrize("odd", [None, 5, "x", []])
def test_one_odd_component_does_not_hide_a_blood_pressure(odd):
    """MUTATION: give up on the panel at the first odd component -> red."""
    def part(code, value):
        return {"code": _coded(_LOINC, code),
                "valueQuantity": {"value": value, "unit": "mm[Hg]"}}
    good = [part("8480-6", 182), part("8462-4", 121)]
    for components in (good + [odd], [odd] + good):
        [row] = build_labs([{
            "resourceType": "Observation", "id": "bp",
            "effectiveDateTime": "2026-01-01",
            "code": _coded(_LOINC, "85354-9"), "component": components}])
        assert row.value == "182/121 mmHg (Jan 1, 2026)"
