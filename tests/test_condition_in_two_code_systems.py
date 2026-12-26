"""One condition sent in ICD-10-CM and again in SNOMED CT is one row (#1364).

A portal sends both, and the brief and the intake review listed the same
name twice. Synthetic records only.
"""

import json
import re

import pytest

from models import db
from r6.condition_names import join_same_name
from r6.models import R6Resource
from r6.sdc.populate import POPULATED_ROW_SOURCE_URL
from tests.approval_helpers import approval_headers, propose_headers

ICD, SCT = "http://hl7.org/fhir/sid/icd-10-cm", "http://snomed.info/sct"
ASTHMA, ASTHMA_SCT = (ICD, "J45.909"), (SCT, "195967001")   # both "Asthma"
ANXIETY_SCT = (SCT, "48694002")
UPSTREAM = "Zqcanary Patientname"


def _condition(cid, *codes, clinical="active", verification="confirmed",
               **extra):
    out = {"resourceType": "Condition", "id": cid,
           "clinicalStatus": {"coding": [{"code": clinical}]},
           "subject": {"reference": "Patient/p1"},
           "code": {"text": UPSTREAM, "coding": [
               {"system": s, "code": c, "display": UPSTREAM}
               for s, c in codes]}, **extra}
    if verification:
        out["verificationStatus"] = {"coding": [{"code": verification}]}
    return out


def _ids(*rows):
    """`rows` are (name, record, ...); the ids each joined row stands for."""
    return [[r["id"] for r in records] for _, records in join_same_name(
        [(name, list(records)) for name, *records in rows])]


def test_the_same_name_in_both_systems_is_one_row():
    """MUTATION: return the rows as they are -> red."""
    icd = _condition("a", ASTHMA), _condition("b", ASTHMA)
    assert _ids(("Asthma", *icd), ("Other", _condition("x", ANXIETY_SCT)),
                ("Asthma", _condition("c", ASTHMA_SCT))) == [
        ["a", "b", "c"], ["x"]]


@pytest.mark.parametrize("name,other", [
    ("asthma", _condition("b", ASTHMA_SCT)),                # other words
    ("Asthma", _condition("b", ASTHMA_SCT, clinical="recurrence")),
    ("Asthma", _condition("b", ASTHMA_SCT, verification="provisional")),
    ("Asthma", _condition("b", ASTHMA_SCT, verification=None)),
    ("Asthma", _condition("b", (ICD, "J45.20"))),           # one system
    ("Asthma", _condition("b", ASTHMA, ASTHMA_SCT)),        # both on one
    ("Asthma", _condition("b", ASTHMA_SCT, ("urn:local", "7"))),
    ("Asthma", _condition("b"))])
def test_anything_else_stays_apart(name, other):
    """MUTATION: ignore clinical or verification status -> red.
    MUTATION: join whatever the systems are -> red."""
    assert _ids(("Asthma", _condition("a", ASTHMA)), (name, other)) == [
        ["a"], ["b"]]


def test_two_codes_of_one_system_are_not_joined_through_the_other():
    """Which of the two is the SNOMED CT entry? We cannot tell.
    MUTATION: join the first pair found -> red."""
    assert _ids(("Asthma", _condition("a", ASTHMA)),
                ("Asthma", _condition("b", (ICD, "J45.20"))),
                ("Asthma", _condition("c", ASTHMA_SCT))) == [
        ["a"], ["b"], ["c"]]


def test_a_third_row_whose_records_differ_in_status_counts_too():
    """The form groups repeats by code, so one row can hold both statuses.
    MUTATION: leave such a row out of the count -> red."""
    mixed = (_condition("b", (ICD, "J45.20")),
             _condition("c", (ICD, "J45.20"), clinical="recurrence"))
    rows = [("Asthma", _condition("a", ASTHMA)),
            ("Asthma", _condition("d", ASTHMA_SCT))]
    assert _ids(rows[0], ("Asthma", *mixed), rows[1]) == [
        ["a"], ["b", "c"], ["d"]]
    # Nor is such a row joined itself. MUTATION: allow it -> red.
    assert _ids(("Asthma", *mixed), rows[1]) == [["b", "c"], ["d"]]
    # A row that has only another status does not count.
    assert _ids(rows[0], ("Asthma", mixed[1]), rows[1]) == [
        ["a", "d"], ["c"]]


def test_conditions_without_a_name_are_not_joined():
    """MUTATION: treat None as a name -> red."""
    assert _ids((None, _condition("a", ASTHMA)),
                (None, _condition("b", ASTHMA_SCT))) == [["a"], ["b"]]


@pytest.mark.extension
def test_the_brief_shows_one_row_that_cites_every_record():
    """MUTATION: cite only the records that stand for a row -> red.
    MUTATION: keep the first record's onset -> red."""
    from r6.brief.engine import generate_brief
    from r6.brief.routes import _field_to_dict
    from r6.redaction import apply_redaction
    rows = [apply_redaction(c) for c in (
        _condition("a", ASTHMA, onsetDateTime="2021-03-01"),
        _condition("b", ASTHMA, onsetDateTime="2022-03-01"),
        _condition("c", ASTHMA_SCT, onsetDateTime="2019-05-01"),
        _condition("x", ANXIETY_SCT))]
    asthma, anxiety = [_field_to_dict(f) for f in generate_brief(
        rows, [], [], [], {}).problems]
    assert (asthma["label"], asthma["sourceIds"]) == ("Asthma", ["a", "b", "c"])
    assert "2019" in asthma["value"] and asthma["sourceId"] == "c"
    assert "sourceIds" not in anxiety and anxiety["sourceId"] == "x"


@pytest.mark.extension
def test_two_unnamed_conditions_stay_two_in_the_brief():
    """MUTATION: join rows that have no name -> red."""
    from r6.brief.engine import generate_brief
    from r6.redaction import apply_redaction
    [row] = generate_brief([apply_redaction(c) for c in (
        _condition("a", (ICD, "Q99.98")),
        _condition("b", (SCT, "999999999999")))], [], [], [], {}).problems
    assert row.label == "2 conditions we can't name"


@pytest.mark.extension
def test_one_unnamed_condition_cites_all_its_repeats():
    """MUTATION: cite one record on that row -> red."""
    from r6.brief.engine import generate_brief
    from r6.brief.routes import _field_to_dict
    from r6.redaction import apply_redaction
    [row] = generate_brief([apply_redaction(_condition(n, (ICD, "Q99.98")))
                            for n in "abc"], [], [], [], {}).problems
    assert row.label == "1 condition we can't name"
    assert _field_to_dict(row)["sourceIds"] == ["a", "b", "c"]


@pytest.mark.parametrize("decision", ["confirm", "remove"])
def test_the_answer_on_the_form_covers_every_record(
        app, client, tenant_id, tenant_headers, auth_headers, decision):
    """MUTATION: carry only the first record on a joined row -> red."""
    rows = [{"resourceType": "Patient", "id": "p1", "birthDate": "1970-01-01"},
            _condition("c1", ASTHMA), _condition("c2", ASTHMA),
            _condition("c3", ASTHMA_SCT), _condition("c4", ANXIETY_SCT)]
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
    url = f"/r6/actions/{action_id}/review"
    page = client.get(url, headers=auth_headers).get_data(as_text=True)
    assert UPSTREAM not in page and 'name="condition-2"' not in page
    # #1175 adds this field; until then "" is ignored.
    digest = re.search(r'name="draft_digest" value="([^"]*)"', page)
    answer = client.post(url, json={
        "nka": True, "condition-0": decision, "condition-1": "confirm",
        "draft_digest": digest.group(1) if digest else ""},
        headers=approval_headers(app, auth_headers, action_id))
    assert answer.status_code == 200, answer.get_data(as_text=True)
    with app.app_context():
        stored = json.loads(R6Resource.query.filter_by(
            resource_type="QuestionnaireResponse").one().resource_json)
    [group] = [g for g in stored["item"] if g["linkId"] == "conditions"]
    cited = [[e["valueReference"]["reference"] for e in row["extension"]
              if e["url"] == POPULATED_ROW_SOURCE_URL]
             for row in group["item"]]
    joined = ["Condition/c1", "Condition/c2", "Condition/c3"]
    assert cited == ([joined] if decision == "confirm" else []) + [
        ["Condition/c4"]]
