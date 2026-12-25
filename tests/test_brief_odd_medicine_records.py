"""One odd medicine record must not hide or distort the brief (#1293, #1297).

Ingest does not check `status`, so an order can be stored with one we cannot
read. It is shown with a note, never dropped in silence and never called
current. An order NOT to use a medicine never reads as a current one.
Synthetic records only.
"""

import json

import pytest

from r6.brief.engine import (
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


@pytest.mark.parametrize("odd", [
    {"coding": 5}, {"coding": True}, {"coding": [5]}, "positive", [1],
    # Well formed, with no code: empty, or only words, as sent and as
    # redaction leaves them.
    {"coding": []}, {"coding": [{}]}, {}, {"text": "Positive"},
    {"coding": [{"display": "Positive"}], "text": "Positive"}])
def test_a_lab_we_cannot_read_says_so_and_keeps_its_name(odd):
    [row] = build_labs([{
        "resourceType": "Observation", "id": "o-1",
        "code": {"coding": [{"system": "http://loinc.org",
                             "code": "4548-4"}]},
        "effectiveDateTime": "2026-12-01", "valueCodeableConcept": odd}])
    assert row.label == "Hemoglobin A1c"
    assert row.value == "We couldn't read this result (Dec 1, 2026)"


def test_a_lab_with_no_result_at_all_is_still_left_off():
    lab = {"resourceType": "Observation", "id": "o-1",
           "code": {"coding": [{"system": "http://loinc.org",
                                "code": "4548-4"}]}}
    kept = dict(lab, id="o-2", valueCodeableConcept={})
    rows = build_labs([lab, dict(lab, valueCodeableConcept=None), kept])
    assert [row.source_id for row in rows] == ["o-2"]


_MALFORMED = [5, "active", [5], {"coding": 5}, {"coding": []},
              {"coding": [5]}, {"coding": [{"code": ["active"]}]}]


def _condition(**fields):
    return {"resourceType": "Condition", "id": "c-1",
            "code": {"coding": [{"system": "http://snomed.info/sct",
                                 "code": "44054006"}]},
            "clinicalStatus": {"coding": [{"code": "active"}]}, **fields}


@pytest.mark.parametrize("odd", _MALFORMED)
def test_a_condition_whose_status_we_cannot_read_says_so(odd):
    """Listed, and never called active."""
    [row] = build_problems([_condition(clinicalStatus=odd)])
    assert row.label == "Type 2 diabetes mellitus"
    assert row.value == (
        "We couldn't read all of this record, so we can't tell if this is a "
        "current condition. Check with a doctor.")


@pytest.mark.parametrize("fields", [
    {"clinicalStatus": {"coding": [{"code": "resolved"}]}},
    {"clinicalStatus": None},
    {"clinicalStatus": 5,
     "verificationStatus": {"coding": [{"code": "refuted"}]}}])
def test_a_condition_left_off_before_is_still_left_off(fields):
    kept = _condition(id="c-2")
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
