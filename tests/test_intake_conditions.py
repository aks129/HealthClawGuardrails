"""The intake form lists each condition once (#1364).

A real portal files one problem again at every visit, codes screening visits
as problems, and carries codes we have no name for. The review page listed
every row, most of them reading only "Condition". Synthetic records only.
"""

import json

import pytest

from models import db
from r6.models import R6Resource
from r6.redaction import apply_redaction
from r6.sdc.populate import one_row_per_condition
from tests.approval_helpers import propose_headers

_ICD10 = "http://hl7.org/fhir/sid/icd-10-cm"
_SNOMED = "http://snomed.info/sct"
_NULL = "http://terminology.hl7.org/CodeSystem/v3-NullFlavor"
_CANARY = "Zqcanary Patientname"
_HTN = "High blood pressure (essential hypertension)"


def _condition(cid, *codes, **extra):
    """`codes` are ICD-10-CM unless given as (system, code)."""
    pairs = [c if isinstance(c, tuple) else (_ICD10, c) for c in codes]
    return {"resourceType": "Condition", "id": cid,
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "subject": {"reference": "Patient/p1"},
            "code": {"text": _CANARY, "coding": [
                {"system": s, "code": c, "display": _CANARY}
                for s, c in pairs]}, **extra}


def _rows(*conditions):
    out = one_row_per_condition([apply_redaction(c) for c in conditions])
    assert _CANARY not in json.dumps(out)
    return [(r.get("id"), (r.get("code") or {}).get("text")) for r in out]


def test_a_condition_filed_at_every_visit_is_one_row():
    """MUTATION: never skip a seen set of codes -> red."""
    assert _rows(*[_condition(f"c{n}", "I10") for n in range(5)]) == [
        ("c0", _HTN)]


@pytest.mark.parametrize("other", [
    ("I10", (_SNOMED, "363346000")), ("I10", ("", "x")), ("I10", (_ICD10, 7))])
def test_entries_merge_only_when_every_code_matches(other):
    """MUTATION: compare the first code alone -> red."""
    assert len(_rows(_condition("a", "I10"), _condition("b", *other))) == 2


def test_a_screening_visit_is_not_a_condition():
    """MUTATION: drop the is_encounter_concept test -> red."""
    assert _rows(_condition("a", "Z12.11"), _condition("b", "I10")) == [
        ("b", _HTN)]
    assert len(_rows(_condition("a", "Z12.11", "I10"))) == 1


def test_those_without_a_name_are_one_last_row_with_the_count():
    """MUTATION: keep the first record's id on the row -> red."""
    assert _rows(_condition("a", "Q99.98"), _condition("a2", "Q99.98"),
                 _condition("b", "Q99.97"), _condition("c", "I10")) == [
        ("c", _HTN), (None, "2 conditions on record, names not shown")]


def test_one_without_a_name_keeps_its_source():
    assert _rows(_condition("a", "Q99.98")) == [
        ("a", "1 condition on record, name not shown")]


def test_entries_that_say_only_that_a_code_is_missing_are_each_counted():
    assert _rows(_condition("a", (_NULL, "UNK")), _condition("b", (_NULL, "UNK")),
                 _condition("c")) == [
        (None, "3 conditions on record, names not shown")]


def test_what_the_form_leaves_out_is_not_counted():
    old = _condition("a", "Q99.98",
                     clinicalStatus={"coding": [{"code": "resolved"}]})
    others = [{"resourceType": "Observation", "id": "o"},
              apply_redaction(old)]
    assert one_row_per_condition(others) == others


@pytest.mark.parametrize("code", [None, {}, {"coding": [{}]},
                                  {"coding": [{"system": [1], "code": {}}]}])
def test_one_with_no_readable_code_is_counted(code):
    [row] = one_row_per_condition(
        [apply_redaction(dict(_condition("a"), code=code))])
    assert row["code"]["text"].startswith("1 condition on record")


def test_the_review_page_lists_each_once_and_records_the_same(
        app, client, tenant_id, tenant_headers, auth_headers):
    """MUTATION: pass content.resources as they are in _draft_qr -> red."""
    rows = [{"resourceType": "Patient", "id": "p1", "birthDate": "1970-01-01"},
            *[_condition(f"c{n}", "I10") for n in range(5)],
            _condition("s", "Z12.11"),
            _condition("u1", "Q99.98"), _condition("u2", "Q99.97")]
    with app.app_context():
        for r in rows:
            db.session.add(R6Resource(
                resource_type=r["resourceType"], resource_json=json.dumps(r),
                resource_id=r["id"], tenant_id=tenant_id))
        db.session.commit()
    proposed = client.post("/r6/actions/propose", headers=propose_headers(
        tenant_headers), json={"kind": "form-fill", "payload": {
            "to": "Intake portal", "questionnaire": "healthclaw-intake",
            "body": "new patient intake form"}})
    action_id = proposed.get_json()["id"]
    assert client.post(f"/r6/actions/{action_id}/commit",
                       headers=auth_headers).status_code == 202
    page = client.get(f"/r6/actions/{action_id}/review",
                      headers=auth_headers).get_data(as_text=True)
    assert _CANARY not in page
    assert page.count(_HTN) == 1
    assert page.count("2 conditions on record, names not shown") == 1
    assert 'name="condition-1"' in page and 'name="condition-2"' not in page
