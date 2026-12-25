"""One odd medicine record must not hide or distort the brief (#1293, #1297).

Ingest does not check `status`, so an order can be stored with one we cannot
read. It is shown with a note, never dropped in silence and never called
current. An order NOT to use a medicine never reads as a current one.
Synthetic records only.
"""

import json

import pytest

from r6.brief.engine import DOSE_NOT_LISTED, build_medications

pytestmark = pytest.mark.extension

_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
_SECTION = ("https://healthclaw.io/fhir/StructureDefinition/"
            "brief-section-medications")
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


def test_a_missing_status_is_shown_with_the_note():
    order = _order()
    del order["status"]
    assert _rows(order) == [("Penicillin", _UNCLEAR)]


@pytest.mark.parametrize("status", [
    "on-hold", "ended", "stopped", "completed", "cancelled",
    "entered-in-error", "draft"])
def test_an_order_the_record_says_is_not_current_is_still_left_off(status):
    assert _rows(_order(status=status)) == []
    assert _rows(_order(status=status, doNotPerform=True)) == []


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
    r = client.post(
        "/r6/fhir/internal/ingest-bundle",
        data=json.dumps({"bundle": {
            "resourceType": "Bundle", "type": "collection",
            "entry": [{"resource": o} for o in orders]}}),
        headers={"X-Tenant-Id": tenant_id,
                 "Content-Type": "application/json"})
    assert r.status_code == 200
    assert r.get_json()["ingested"] == len(orders)

    r = client.get("/r6/fhir/AppointmentBrief", headers=tenant_headers)
    assert r.status_code == 200
    assert planted not in r.get_data(as_text=True)
    [section] = [e for e in r.get_json()["extension"] if e["url"] == _SECTION]
    rows = [json.loads(e["valueString"]) for e in section["extension"]]
    assert len(rows) == len(orders)
    shown = [(row["label"], row["value"]) for row in rows]
    assert ("Penicillin", _UNCLEAR) in shown
    assert ("Order not to use: Penicillin", _NOT_TO_USE) in shown
    assert shown.count(("Penicillin", DOSE_NOT_LISTED)) == 1
