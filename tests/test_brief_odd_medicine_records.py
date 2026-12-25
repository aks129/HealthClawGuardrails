"""One odd medicine record must not hide or distort the brief (#1293, #1297).

Ingest does not check `status`, so an order can be stored with one we cannot
read. It is shown with a note, never dropped in silence and never called
current. An order NOT to use a medicine never reads as a current one.
Synthetic records only.
"""

import json

import pytest

from r6.voice import SAMPLE
from r6.brief.engine import (
    CONDITION_NOT_STATED,
    CONDITION_UNCLEAR,
    DOSE_NOT_LISTED,
    build_labs,
    build_medications,
    build_problems,
    build_visits,
)

pytestmark = pytest.mark.extension

_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
_SECTION = "https://healthclaw.io/fhir/StructureDefinition/brief-section-"
_UNCLEAR = ("We couldn't read all of this record, so we can't tell if this "
            "is a current medicine. Check with a pharmacist or doctor.")
_NOT_TO_USE = ("There is an order on record not to use this. "
               "Check with a pharmacist or doctor.")


def _order(**fields):
    return {"resourceType": "MedicationRequest", "id": "m-1",
            "status": "active", "intent": "order",
            "medicationCodeableConcept": {"coding": [
                {"system": _RXNORM, "code": "7980"}]}, **fields}


def _rows(*orders):
    return [(f.label, f.value) for f in build_medications(list(orders))]


@pytest.mark.parametrize("status", [
    ["active"], {"code": "active"}, 1, True, None, "", "Active", "nonsense"])
def test_an_unreadable_status_is_shown_and_never_called_current(status):
    assert _rows(_order(status=status)) == [("Penicillin", _UNCLEAR)]


def test_an_unknown_status_says_the_record_does_not_say():
    """The record was read. It is the source that does not know."""
    assert _rows(_order(status="unknown")) == [("Penicillin", (
        "This record doesn't say if this is a current medicine. "
        "Check with a pharmacist or doctor."))]
    # A flag we cannot read is still the bigger problem, and an order not to
    # use it still says that.
    assert _rows(_order(status="unknown", doNotPerform="x")) == [
        ("Penicillin", _UNCLEAR)]
    assert _rows(_order(status="unknown", doNotPerform=True)) == [
        ("Order not to use: Penicillin", _NOT_TO_USE)]


def test_a_missing_status_is_shown_with_the_note():
    order = _order()
    del order["status"]
    assert _rows(order) == [("Penicillin", _UNCLEAR)]


@pytest.mark.parametrize("status", [
    "on-hold", "ended", "stopped", "completed", "cancelled",
    "entered-in-error", "draft"])
def test_an_order_the_record_says_is_not_current_is_still_left_off(status):
    # Beside a current one, so a list that dropped everything would fail.
    current = ("Penicillin", DOSE_NOT_LISTED)
    assert _rows(_order(status=status), _order()) == [current]
    assert _rows(_order(status=status, doNotPerform=True), _order()) == [
        current]


def test_an_order_not_to_use_a_medicine_says_so_in_its_name():
    """The label carries it too: a page that lists the names alone, under a
    heading for current medicines, must not show a bare "Penicillin"."""
    assert _rows(_order(doNotPerform=True)) == [
        ("Order not to use: Penicillin", _NOT_TO_USE)]


def test_an_unnamed_medicine_in_an_order_not_to_use_it_reads_as_one():
    order = _order(doNotPerform=True)
    del order["medicationCodeableConcept"]
    assert _rows(order) == [
        ("Order not to use: a medicine we can't name", _NOT_TO_USE)]


def test_an_unreadable_status_does_not_hide_an_order_not_to_use():
    assert _rows(_order(doNotPerform=True, status=["active"])) == [
        ("Order not to use: Penicillin", _NOT_TO_USE)]


@pytest.mark.parametrize("flag", ["true", "false", 1, 0, [True], {}])
def test_a_do_not_perform_we_cannot_read_is_never_called_current(flag):
    assert _rows(_order(doNotPerform=flag)) == [("Penicillin", _UNCLEAR)]


@pytest.mark.parametrize("flag", [False, None])
def test_an_ordinary_order_is_unchanged(flag):
    assert _rows(_order(doNotPerform=flag)) == [
        ("Penicillin", DOSE_NOT_LISTED)]


@pytest.mark.parametrize("reference", ["Medication/x", ["x"], 1])
def test_a_malformed_medicine_reference_does_not_raise(reference):
    order = _order(medicationReference=reference)
    del order["medicationCodeableConcept"]
    [(label, value)] = _rows(order)
    assert label.startswith("A medicine is listed, but we can't show")
    assert value == DOSE_NOT_LISTED


@pytest.mark.parametrize("coding", [5, True, "x", {"code": "7980"}, [5]])
def test_a_malformed_coding_does_not_raise(coding):
    [(label, value)] = _rows(
        _order(medicationCodeableConcept={"coding": coding}))
    assert label.startswith("A medicine is listed, but we can't show")
    assert value == DOSE_NOT_LISTED


# The reader of a concept's codings is shared, so the same odd value is
# tried on the other sections.
_ODD_CODING = pytest.mark.parametrize("odd", [{"coding": 5}, {"coding": True}])


@_ODD_CODING
def test_a_condition_with_a_malformed_code_is_still_listed(odd):
    [row] = build_problems([{
        "resourceType": "Condition", "id": "c-1", "code": odd,
        "clinicalStatus": {"coding": [{"code": "active"}]}}])
    assert (row.label, row.value) == ("Unknown", "Active")


@_ODD_CODING
def test_a_lab_with_a_malformed_code_keeps_its_number(odd):
    [row] = build_labs([{
        "resourceType": "Observation", "id": "o-1", "code": odd,
        "valueQuantity": {"value": 5}}])
    assert (row.label, row.value) == ("Unknown", "5")


def _lab(oid="o-1", when="2026-12-01", code="4548-4", **value):
    return {"resourceType": "Observation", "id": oid,
            "code": {"coding": [{"system": "http://loinc.org",
                                 "code": code}]},
            "effectiveDateTime": when, **value}


_WORDS = {"valueCodeableConcept": {"text": "Positive"}}


def _a1c(oid, when, value=9.1):
    return _lab(oid, when, valueQuantity={"value": value, "unit": "%"})


@pytest.mark.parametrize("odd", [
    {"coding": 5}, {"coding": True}, {"coding": [5]}, {"coding": None},
    "positive", [1]])
def test_a_malformed_result_says_so_and_keeps_its_name(odd):
    [row] = build_labs([_lab(valueCodeableConcept=odd)])
    assert row.label == "Hemoglobin A1c"
    assert row.value == "We couldn't read this result (Dec 1, 2026)"


@pytest.mark.parametrize("words", [
    # Empty, or only words, as sent and as redaction leaves them.
    {"coding": []}, {"coding": [{}]}, {}, {"text": "Positive"},
    {"coding": [{"display": "Positive"}], "text": "Positive"}])
def test_a_result_sent_only_as_words_reads_as_on_file(words):
    """We read it, and do not show the source's own words."""
    [row] = build_labs([_lab(valueCodeableConcept=words)])
    assert (row.label, row.value) == (
        "Hemoglobin A1c",
        "Result on file \u2014 see your record (Dec 1, 2026)")
    [row] = build_labs([_lab(valueCodeableConcept=words)], voice=SAMPLE)
    assert row.value.startswith("Result on file \u2014 see these made-up")


_NOT_SHOWN = {
    "words only": _WORDS,
    "malformed": {"valueCodeableConcept": {"coding": 5}},
    "unnamed value": {"valueCodeableConcept": {"coding": [
        {"system": "urn:local", "code": "x-1"}]}},
    "unknown unit": {"valueQuantity": {"value": 5, "unit": "zz"}},
    "unnamed test": {"code": {"coding": [
        {"system": "urn:local", "code": "x-1"}]},
        "valueQuantity": {"value": 5, "unit": "%"}},
    "no test code": {"code": {}, "valueQuantity": {"value": 5, "unit": "%"}},
}


@pytest.mark.parametrize("kind", _NOT_SHOWN)
def test_a_result_we_cannot_show_never_takes_a_readable_ones_place(kind):
    """Ten newer results we cannot show pushed an A1c of 9.1% off the ten."""
    odd = [{**_lab(f"odd-{i}", f"2026-12-{i + 1:02d}"), **_NOT_SHOWN[kind]}
           for i in range(10)]
    rows = build_labs(odd + [_a1c("a1c", "2024-01-01")])
    # The ten newest first: nine we cannot show, then the older A1c, and the
    # one left out is the oldest we cannot show.
    assert [r.source_id for r in rows] == [
        *(f"odd-{i}" for i in range(9, 0, -1)), "a1c", ""]
    assert rows[9].value == "9.1 % (Jan 1, 2024)"
    assert (rows[-1].label, rows[-1].value) == (
        "More results", "1 more on file \u2014 see your record")


def test_more_than_ten_readable_results_shows_the_newest_and_counts_the_rest():
    labs = [_a1c(f"a-{i}", f"2026-{i + 1:02d}-01", 5 + i) for i in range(12)]
    rows = build_labs([_lab("w", "2026-12-31", **_WORDS), *labs,
                       _lab("none", "2026-12-31")])
    assert [r.source_id for r in rows] == [
        *(f"a-{i}" for i in range(11, 1, -1)), ""]
    # Two older ones and the words-only one. The lab with no value at all is
    # not a result.
    assert rows[-1].value == "3 more on file \u2014 see your record"
    sample = build_labs(labs, voice=SAMPLE)[-1]
    assert sample.value == "2 more on file \u2014 see these made-up records"


def test_ten_results_or_fewer_say_nothing_about_more():
    labs = [_a1c(f"a-{i}", f"2026-{i + 1:02d}-01") for i in range(10)]
    rows = build_labs(labs)
    assert len(rows) == 10
    assert "More results" not in [r.label for r in rows]


def _in_category(*code_values):
    return {"category": [{"coding": [{"code": c}]} for c in code_values]}


@pytest.mark.parametrize("category,counted", [
    (_in_category("laboratory"), True),
    (_in_category("vital-signs", "laboratory"), True),
    # A category we do not know, or none: it may be a lab.
    (_in_category("local-7"), True), ({}, True), ({"category": 5}, True),
    ({"category": [5]}, True),
    (_in_category("vital-signs"), False), (_in_category("survey"), False),
    (_in_category("social-history", "local-7"), False)])
def test_more_on_file_counts_labs_only(category, counted):
    """MUTATION: count every reading -> red. MUTATION: count only what says
    "laboratory" -> red."""
    labs = [_a1c(f"a-{i}", f"2026-{i + 1:02d}-01") for i in range(10)]
    rows = build_labs([*labs, dict(_a1c("old", "2020-01-01"), **category)])
    assert [r.source_id for r in rows][:10] == [f"a-{i}" for i in
                                                range(9, -1, -1)]
    assert [r.value for r in rows[10:]] == (
        ["1 more on file \u2014 see your record"] if counted else [])


def test_more_on_file_leaves_out_a_vital_sign_with_no_category():
    """Home blood pressures often carry none. MUTATION: go by category
    alone -> red."""
    labs = [_a1c(f"a-{i}", f"2026-{i + 1:02d}-01") for i in range(10)]
    pulse = _lab("pulse", "2020-01-01", "8867-4",
                 valueQuantity={"value": 60, "unit": "/min", "code": "/min"})
    marked = dict(pulse, id="m", **_in_category("laboratory"))
    assert len(build_labs([*labs, pulse])) == 10
    assert build_labs([*labs, pulse, marked])[-1].value == (
        "1 more on file \u2014 see your record")


def test_a_lab_with_no_result_at_all_is_still_left_off():
    lab = {"resourceType": "Observation", "id": "o-1",
           "code": {"coding": [{"system": "http://loinc.org",
                                "code": "4548-4"}]}}
    kept = dict(lab, id="o-2", valueCodeableConcept={})
    rows = build_labs([lab, dict(lab, valueCodeableConcept=None), kept])
    assert [row.source_id for row in rows] == ["o-2"]


_MALFORMED = [5, "active", [5], {"coding": 5}, {"coding": []},
              {"coding": [5]}, {"coding": [{"code": ["active"]}]}]
_CONDITION_UNCLEAR = (
    "We couldn't read all of this record, so we can't tell if this is a "
    "current condition. Check with a doctor.")


def _status(*values):
    return {"coding": [{"code": v} for v in values]}


def _condition(**fields):
    return {"resourceType": "Condition", "id": "c-1",
            "code": {"coding": [{"system": "http://snomed.info/sct",
                                 "code": "44054006"}]},
            "clinicalStatus": {"coding": [{"code": "active"}]}, **fields}


@pytest.mark.parametrize("odd", _MALFORMED + [
    _status("Active"), _status("nonsense"), {"text": "Active"}, {}])
def test_a_condition_whose_status_we_cannot_read_says_so(odd):
    """Listed, and never called active."""
    [row] = build_problems([_condition(clinicalStatus=odd)])
    assert row.label == "Type 2 diabetes mellitus"
    assert row.value == _CONDITION_UNCLEAR


@pytest.mark.parametrize("said", [("unknown",), ("local-1", "unknown")])
def test_a_condition_the_record_is_unsure_about_says_that(said):
    """It was read. MUTATION: say we couldn't read it -> red."""
    [row] = build_problems([_condition(clinicalStatus=_status(*said))])
    assert row.value == ("This record doesn't say if this is a current "
                         "condition. Check with a doctor.")


@pytest.mark.parametrize("unsure", [_status("unknown"), _status("Active"), 5])
@pytest.mark.parametrize("status", ["active", "recurrence", "relapse"])
def test_one_condition_whose_records_disagree_is_listed_once_as_current(
        unsure, status):
    """In either order, dated by the record that says it is current.
    MUTATION: list both, or keep the unsure one -> red."""
    records = [_condition(id="sure", clinicalStatus=_status(status),
                          onsetDateTime="2021-03-04"),
               _condition(id="unsure", clinicalStatus=unsure,
                          onsetDateTime="2019-03-04")]
    for order in (records, records[::-1]):
        [row] = build_problems(order)
        assert (row.source_id, row.value) == (
            "sure", f"{status.capitalize()} since Mar 2021")


def test_an_unsure_record_of_another_condition_keeps_its_row():
    """MUTATION: drop every unsure record beside a current one -> red."""
    other = _condition(id="c-2", clinicalStatus=_status("unknown"),
                       code={"coding": [{"system": "http://snomed.info/sct",
                                         "code": "38341003"}]})
    unnamed = _condition(id="c-3", clinicalStatus=_status("unknown"),
                         code={"text": "words"})
    assert [r.source_id for r in build_problems(
        [_condition(), other, unnamed])] == ["c-1", "c-2", "c-3"]


def test_an_unrecognised_status_code_does_not_hide_one_we_know():
    [row] = build_problems([
        _condition(clinicalStatus=_status("local-1", "active")),
        _condition(id="c-2", clinicalStatus=_status("local-1", "resolved"))])
    assert (row.source_id, row.value) == ("c-1", "Active")


@pytest.mark.parametrize("odd,other,value", [
    ("Active", "unknown", CONDITION_UNCLEAR),
    ("Active", "Active", CONDITION_UNCLEAR),
    ("unknown", "unknown", CONDITION_NOT_STATED)])
@pytest.mark.parametrize("dates", [
    (None, None), ("2019-01-01", "2021-01-01"), ("2021-01-01", "2019-01-01")])
def test_one_condition_with_odd_statuses_is_listed_once(
        odd, other, value, dates):
    """When we could not read one of them, the row says so, in either order
    and whichever is older. MUTATION: say what the entry kept says, or what
    the last one says -> red."""
    rows = [_condition(id="c-1", clinicalStatus=_status(odd),
                       onsetDateTime=dates[0]),
            _condition(id="c-2", clinicalStatus=_status(other),
                       onsetDateTime=dates[1])]
    earliest = "c-2" if dates[1] == "2019-01-01" else "c-1"
    for records in (rows, rows[::-1]):
        [row] = build_problems(records)
        assert row.value == value
        if dates[0]:
            assert row.source_id == earliest


@pytest.mark.parametrize("odd", [
    5, ["2020-01-01"], "soon", "", "2020-13-01", {"value": "2020-01-01"}])
def test_an_unreadable_onset_falls_back_to_the_recorded_date(odd):
    for field in ({"onsetDateTime": odd}, {"onsetPeriod": {"start": odd}}):
        [row] = build_problems([_condition(recordedDate="2021-03-04",
                                           **field)])
        assert row.value == "Active since Mar 2021"
    # A year alone is a date, so it stands.
    [row] = build_problems([_condition(recordedDate="2021-03-04",
                                       onsetDateTime="2019")])
    assert row.value == "Active"


@pytest.mark.parametrize("fields", [
    *({"clinicalStatus": _status(s)}
      for s in ("inactive", "remission", "resolved")),
    {"clinicalStatus": None},
    {"clinicalStatus": 5,
     "verificationStatus": {"coding": [{"code": "refuted"}]}}])
def test_a_condition_left_off_before_is_still_left_off(fields):
    # Another condition: a current record of the same one would hide it.
    kept = _condition(id="c-2", code={"coding": [
        {"system": "http://snomed.info/sct", "code": "38341003"}]})
    assert [r.source_id for r in build_problems(
        [_condition(**fields), kept])] == ["c-2"]


@pytest.mark.parametrize("fields", [
    *({"verificationStatus": odd} for odd in _MALFORMED),
    {"onsetDateTime": 5}, {"onsetPeriod": 5}, {"onsetPeriod": {"start": 5}},
    {"recordedDate": ["2020-01-01"]}])
def test_an_odd_verification_or_onset_does_not_raise(fields):
    [row] = build_problems([_condition(**fields)])
    assert (row.label, row.value) == ("Type 2 diabetes mellitus", "Active")


@_ODD_CODING
def test_a_visit_with_a_malformed_type_is_still_listed(odd):
    [row] = build_visits([{
        "resourceType": "Encounter", "id": "e-1", "status": "planned",
        "type": [odd]}])
    assert (row.label, row.value) == ("Visit", "Planned")


@pytest.mark.parametrize("fields", [
    {}, {"status": ["active"]}, {"doNotPerform": True}])
def test_no_row_repeats_the_feeds_own_words(fields):
    """Redaction strips these first; the engine must not lean on that."""
    planted = "Zz Planted Name"
    order = _order(medicationReference={"display": planted},
                   medicationCodeableConcept={"text": planted, "coding": [
                       {"code": "local-1", "display": planted}]}, **fields)
    rows = _rows(order)
    assert len(rows) == 1
    assert planted not in str(rows)


def test_ingest_stores_the_odd_records_and_the_brief_still_answers(
        client, tenant_id, tenant_headers):
    """The whole path. Ingest takes all of them, and the brief shows each,
    with the good record beside them and none of the feed's own words."""
    planted = "Zz Planted Name"
    odd = _order(id="odd", status=["active"])
    odd["medicationCodeableConcept"]["text"] = planted
    odd["medicationCodeableConcept"]["coding"][0]["display"] = planted
    orders = [
        odd,
        _order(id="not-to-use", doNotPerform=True),
        _order(id="bad-ref", medicationReference=planted,
               medicationCodeableConcept=None),
        _order(id="bad-coding", medicationCodeableConcept={"coding": 5}),
        _order(id="good"),
    ]
    others = [
        {"resourceType": "Condition", "id": "c-1", "code": {"coding": 5},
         "clinicalStatus": {"coding": [{"code": "active"}]}},
        _condition(id="c-odd", clinicalStatus={"coding": 5, "text": planted},
                   verificationStatus={"coding": 5}, onsetDateTime=5),
        {"resourceType": "Observation", "id": "o-1", "status": "final",
         "code": {"coding": [{"system": "http://loinc.org",
                              "code": "4548-4"}]},
         "valueCodeableConcept": {"coding": 5, "text": planted}},
        {"resourceType": "Encounter", "id": "e-1", "status": "planned",
         "period": {"start": "2027-01-05"},
         "type": [{"coding": 5, "text": planted}]},
    ]
    r = client.post(
        "/r6/fhir/internal/ingest-bundle",
        data=json.dumps({"bundle": {
            "resourceType": "Bundle", "type": "collection",
            "entry": [{"resource": o} for o in orders + others]}}),
        headers={"X-Tenant-Id": tenant_id,
                 "Content-Type": "application/json"})
    assert r.status_code == 200
    assert r.get_json()["ingested"] == len(orders + others)

    r = client.get("/r6/fhir/AppointmentBrief", headers=tenant_headers)
    assert r.status_code == 200
    assert planted not in r.get_data(as_text=True)

    def listed(name):
        [section] = [e for e in r.get_json()["extension"]
                     if e["url"] == _SECTION + name]
        rows = [json.loads(e["valueString"]) for e in section["extension"]]
        return [(row["label"], row["value"]) for row in rows]

    assert sorted(listed("problems")) == [
        ("Type 2 diabetes mellitus", (
            "We couldn't read all of this record, so we can't tell if this "
            "is a current condition. Check with a doctor.")),
        ("Unknown", "Active")]
    assert listed("labs") == [
        ("Hemoglobin A1c", "We couldn't read this result")]
    assert listed("visits") == [("Visit (Jan 5, 2027)", "Planned")]
    shown = listed("medications")
    assert len(shown) == len(orders)
    assert ("Penicillin", _UNCLEAR) in shown
    assert ("Order not to use: Penicillin", _NOT_TO_USE) in shown
    assert shown.count(("Penicillin", DOSE_NOT_LISTED)) == 1


@pytest.mark.parametrize("odd", [5, True, 1.5, "x", {"a": 1}, [5]])
def test_an_older_blood_pressure_we_cannot_read_takes_nothing_down(odd):
    """The ten are chosen from every result, so an old odd one is read too.
    MUTATION: loop over `component` whatever it is -> red."""
    labs = [{"resourceType": "Observation", "id": f"l{i}",
             "effectiveDateTime": f"2026-02-{i + 1:02d}",
             "code": {"coding": [{"system": "http://loinc.org",
                                  "code": "4548-4"}]},
             "valueQuantity": {"value": 6.1, "unit": "%"}} for i in range(10)]
    old = {"resourceType": "Observation", "id": "bp", "component": odd,
           "effectiveDateTime": "2020-01-01",
           "code": {"coding": [{"system": "http://loinc.org",
                                "code": "85354-9"}]}}
    rows = build_labs(labs + [old])
    assert [r.source_id for r in rows] == [
        f"l{i}" for i in range(9, -1, -1)] + [""]
    # With a place free it says so. MUTATION: skip the odd part -> red.
    [row] = build_labs([old])
    assert (row.label, row.value) == (
        "Blood pressure panel",
        "We couldn't read this result (Jan 1, 2020)")
