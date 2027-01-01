"""The intake form lists each condition once (#1364).

A real portal files one problem again at every visit, codes screening visits
as problems, and carries codes we have no name for. The review page listed
every row, most of them reading only "Condition". Synthetic records only.
"""

import json
import re

import pytest

from models import db
from r6.models import R6Resource
from r6.redaction import apply_redaction
from r6.sdc.populate import (
    POPULATED_ROW_SOURCE_URL,
    _condition_codes,
    one_row_per_condition,
)
from tests.approval_helpers import approval_headers, propose_headers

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
    assert _CANARY not in str(out)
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


@pytest.mark.extension
@pytest.mark.parametrize("a,b", [
    (("I10",), ("I10",)), (("I10",), ("E11.9",)), (("I10",), (" I10 ",)),
    (("I10", (_SNOMED, "38341003")), ((_SNOMED, "38341003"), "I10")),
    (("I10",), ("I10", (_SNOMED, "38341003"))),
    (("I10", (_ICD10, 0)), ("I10", (_ICD10, None))),
    (("I10",), ("I10", ("", "x"))), (((_NULL, "UNK"),), ((_NULL, "UNK"),)),
    (((_ICD10, True),), ((_ICD10, True),)), (((_ICD10, {}),), ((_ICD10, {}),))])
def test_the_form_never_merges_codes_the_brief_keeps_apart(a, b):
    """The two rules live apart until #1301 lands. On codes the form's may
    only be the stricter one. Drop this, and the private import, when they
    are one.
    MUTATION: have the brief's _codings stop trimming codes -> red.
    MUTATION: have _condition_codes keep only the first code -> red.
    MUTATION: drop `readable` in _condition_codes -> red."""
    from r6.brief.engine import _identity
    a, b = _condition("a", *a), _condition("b", *b)
    if _condition_codes(a) and _condition_codes(a) == _condition_codes(b):
        assert _identity(a) == _identity(b) is not None
    else:
        # Not redacted, so each has its text as a name and is its own row.
        assert len(one_row_per_condition([a, b])) == 2


def test_which_entry_stands_for_a_merge_does_not_depend_on_the_order():
    """The two orders of the codes give two names.
    MUTATION: do not sort in one_row_per_condition -> red."""
    a = _condition("a", "I10", (_SNOMED, "38341003"))
    b = _condition("b", (_SNOMED, "38341003"), "I10")
    assert _rows(a, b) == _rows(b, a) == [("a", _HTN)]
    assert _rows(b) != [("b", _HTN)]


def test_spaces_around_a_code_do_not_make_a_second_row():
    """MUTATION: drop the strip in _condition_codes -> red."""
    assert _rows(_condition("a", "I10"), _condition("b", " I10 ")) == [
        ("a", _HTN)]


@pytest.mark.extension
def test_clinical_status_parts_entries_in_the_brief_and_not_on_the_form():
    """The form shows only the name, so two rows would read the same. Drop
    this too when #1301 lands.
    MUTATION: compare clinical status in one_row_per_condition -> red.
    MUTATION: drop status from the key in _first_of_each -> red."""
    from r6.brief.engine import _first_of_each
    a, b = _condition("a", "I10"), _condition(
        "b", "I10", clinicalStatus={"coding": [{"code": "recurrence"}]})
    assert _rows(a, b) == [("a", _HTN)]
    assert len(_first_of_each([(a, "active"), (b, "recurrence")])) == 2


def test_a_screening_visit_is_not_a_condition():
    """MUTATION: drop the is_encounter_concept test -> red."""
    assert _rows(_condition("a", "Z12.11"), _condition("b", "I10")) == [
        ("b", _HTN)]
    assert len(_rows(_condition("a", "Z12.11", "I10"))) == 1


def test_those_without_a_name_are_one_last_row_with_the_count():
    """MUTATION: list each of them -> red."""
    assert _rows(_condition("a", "Q99.98"), _condition("a2", "Q99.98"),
                 _condition("b", "Q99.97"), _condition("c", "I10")) == [
        ("c", _HTN), ("a", "2 conditions on record, names not shown")]


def test_one_without_a_name_is_counted_too():
    """MUTATION: list each of them -> red."""
    assert _rows(_condition("a", "Q99.98")) == [
        ("a", "1 condition on record, name not shown")]


def test_entries_that_say_only_that_a_code_is_missing_are_each_counted():
    """MUTATION: drop the _NO_CODE_SYSTEMS test -> red."""
    assert _rows(_condition("a", (_NULL, "UNK")), _condition("b", (_NULL, "UNK")),
                 _condition("c")) == [
        ("a", "3 conditions on record, names not shown")]


def test_what_the_form_leaves_out_is_not_counted():
    """MUTATION: drop the _condition_included test -> red."""
    old = _condition("a", "Q99.98",
                     clinicalStatus={"coding": [{"code": "resolved"}]})
    others = [{"resourceType": "Observation", "id": "o"},
              apply_redaction(old)]
    assert one_row_per_condition(others) == others


@pytest.mark.parametrize("code", [None, {}, {"coding": [{}]},
                                  {"coding": [{"system": [1], "code": {}}]}])
def test_one_with_no_readable_code_is_counted(code):
    """MUTATION: list each of them -> red."""
    [row] = one_row_per_condition(
        [apply_redaction(dict(_condition("a"), code=code))])
    assert row["code"]["text"].startswith("1 condition on record")


def test_the_review_page_lists_each_once_and_records_the_same(
        app, client, tenant_id, tenant_headers, auth_headers):
    """MUTATION: pass content.resources as they are in _draft_qr -> red.
    MUTATION: do so for the submit only -> red.
    MUTATION: cite only the first record on a row for several -> red.
    MUTATION: cite the first of each repeat on the count row -> red."""
    rows = [{"resourceType": "Patient", "id": "p1", "birthDate": "1970-01-01"},
            *[_condition(f"c{n}", "I10") for n in range(5)],
            _condition("s", "Z12.11"),
            _condition("u1", "Q99.98"), _condition("u1b", "Q99.98"),
            _condition("u2", "Q99.97")]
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

    # #1175 adds this field and refuses a submit without it. Until then the
    # page has none and "" is ignored.
    digest = re.search(r'name="draft_digest" value="([^"]*)"', page)
    answer = client.post(
        f"/r6/actions/{action_id}/review",
        json={"nka": True, "condition-0": "confirm", "condition-1": "confirm",
              "draft_digest": digest.group(1) if digest else ""},
        headers=approval_headers(app, auth_headers, action_id))
    assert answer.status_code == 200, answer.get_data(as_text=True)
    with app.app_context():
        stored = json.loads(R6Resource.query.filter_by(
            resource_type="QuestionnaireResponse").one().resource_json)
    [group] = [g for g in stored["item"] if g["linkId"] == "conditions"]
    assert [(row["item"][0]["answer"][0]["valueString"],
             [e["valueReference"]["reference"] for e in row["extension"]
              if e["url"] == POPULATED_ROW_SOURCE_URL])
            for row in group["item"]] == [
        # Not c0 alone, as #1370 had it: "remove" left c1 to c4 on record.
        (_HTN, [f"Condition/c{n}" for n in range(5)]),
        ("2 conditions on record, names not shown",
         ["Condition/u1", "Condition/u1b", "Condition/u2"])]
