"""Two Patient rows in one tenant are one person only when the birth date,
sex, last name and first given name all agree. Anything else stays
ambiguous and evaluates nothing: a wrong match gives someone else's gaps.

Synthetic data only.
"""

import ast
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from r6.caregaps.report import READ_TOGETHER_NOTES
from r6.voice import PATIENT, SAMPLE
from tests.test_care_gap_register_drift import REGISTER

pytestmark = pytest.mark.extension


def _name(family="Testerly", given=("Avery",), use="official"):
    return {"use": use, "family": family, "given": list(given)}


def _patient(pid, *names, **fields):
    return {"resourceType": "Patient", "id": pid, "gender": "female",
            "birthDate": "1970-05-01", "name": list(names) or [_name()],
            **fields}


def _bp(rid, ref):
    obs = {"resourceType": "Observation", "id": rid, "status": "final",
           "code": {"coding": [{"system": "http://loinc.org",
                                "code": "8480-6"}]},
           "effectiveDateTime": datetime.now(timezone.utc).date().isoformat()}
    return {**obs, "subject": {"reference": ref}} if ref else obs


def _lipid(rid, ref):
    return {**_bp(rid, ref), "code": {"coding": [{"code": "2093-3"}]}}


def _store(app, tenant_id, *resources):
    from r6.models import R6Resource, db
    with app.app_context():
        for res in resources:
            db.session.add(R6Resource(
                resource_type=res["resourceType"], resource_id=res["id"],
                resource_json=json.dumps(res), tenant_id=tenant_id))
        db.session.commit()


def _gaps(client, headers, query="include=read-together"):
    r = client.post(f"/r6/fhir/Patient/$care-gaps?{query}", headers=headers,
                    json={})
    assert r.status_code == 200, r.get_data(as_text=True)
    out = {p["name"]: p["valueString"] for p in r.get_json()["parameter"]}
    detail = {d["rule_id"]: d["status"] for d in json.loads(out["detail"])}
    return (json.loads(out["subjectResolution"]), detail,
            json.loads(out["consumerSummary"]))


def test_two_portals_with_the_same_person_are_read_together(
        app, client, tenant_id, tenant_headers):
    """Blood pressure from one portal, cholesterol from the other: both count.
    MUTATION: read only the first row's resources -> red."""
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"), _lipid("o2", "https://x.example/Patient/b"))
    resolution, detail, consumer = _gaps(client, tenant_headers)
    assert resolution == {"state": "same-person", "subject": "Patient/a"}
    assert detail["bp-screening"] == detail["lipid-screening"] == "up_to_date"
    assert detail["flu-immunization"] == "due"
    assert consumer["unevaluated"] != "ambiguous-patient"


@pytest.mark.parametrize("first, second", [
    (_name("O'Brien-Lee", ["José"]), _name("OBRIEN LEE", ["JOSE"])),
    (_name("Testerly", ["Avery", "Quinn"]), _name("Testerly", ["Avery", "Q."])),
    (_name("Testerly", ["Avery", "Quinn"]), _name("Testerly", ["Avery"])),
    (_name("Testerly", ["Avery", "Quinn", "Lee"]),
     _name("Testerly", ["Avery", "Q", "L"])),
    (_name(), _name(use="usual")),
    (_name("शर्मा", ["रीमा"]), _name("शर्मा", ["रीमा"])),
])
def test_two_spellings_of_one_name_agree(app, client, tenant_id,
                                         tenant_headers, first, second):
    """MUTATION: compare middle names without allowing an initial -> red."""
    _store(app, tenant_id, _patient("a", first), _patient("b", second))
    assert _gaps(client, tenant_headers)[0]["state"] == "same-person"


def test_a_former_name_beside_the_current_one_is_not_compared(
        app, client, tenant_id, tenant_headers):
    """MUTATION: add "maiden" to `_CURRENT_USES`, first -> red."""
    _store(app, tenant_id, _patient("a"),
           _patient("b", _name("Oldname", use="maiden"), _name()))
    assert _gaps(client, tenant_headers)[0]["state"] == "same-person"


OTHER = {
    "twin": _patient("b", _name(given=["Blake"])),
    "twin told apart by the middle name":
        _patient("b", _name(given=["Avery", "Beth"])),
    "twin whose middle name starts with the other's":
        _patient("b", _name(given=["Avery", "Anna"])),
    "twin whose middle initial is another letter":
        _patient("b", _name(given=["Avery", "B."])),
    "twin with both names in one string":
        _patient("b", _name(given=["Avery Beth"])),
    "twin of the other sex": _patient("b", gender="male"),
    "parent": _patient("b", birthDate="1941-05-01"),
    "changed last name": _patient("b", _name("Newname")),
    "last name only as a former name": _patient("b", _name(use="old")),
    "two different current names": _patient("b", _name(), _name("Newname")),
    "no birth date": _patient("b", birthDate=None),
    "sex unknown": _patient("b", gender="unknown"),
    "no name": _patient("b", name=[]),
    "no given name": _patient("b", _name(given=[])),
    "no last name": _patient("b", _name(family=None)),
    "a last name of punctuation": _patient("b", _name(family="--")),
    "fields of the wrong shape":
        _patient("b", name="Avery Testerly", birthDate=["1970-05-01"]),
}


@pytest.mark.parametrize("why", OTHER)
def test_anything_missing_or_different_stays_ambiguous(
        app, client, tenant_id, tenant_headers, why):
    """MUTATION, one per field: drop it from the comparison -> red. For the
    middle initial: let any initial agree with any middle name -> red."""
    first = _patient("a", _name(given=["Avery", "Ann"]))
    _store(app, tenant_id, first, OTHER[why], _bp("o1", "Patient/a"))
    resolution, detail, consumer = _gaps(client, tenant_headers)
    assert resolution == {"state": "ambiguous-patient", "subject": None}
    assert detail == {} and consumer["lines"] == []
    assert "same person" in consumer["unevaluated_note"]


@pytest.mark.parametrize("one, other", [
    ("रीमा", "रोमा"),  # Reema, Roma
    ("मीना", "मीनू"),  # Meena, Meenu
    ("かき", "かぎ"),  # Kaki, Kagi: only the voicing mark differs
])
def test_names_that_differ_only_in_a_vowel_sign_or_voicing_mark_are_two(
        app, client, tenant_id, tenant_headers, one, other):
    """These marks are part of the name, unlike the accent in "José".
    MUTATION: keep only letters and digits in `_plain` -> red."""
    _store(app, tenant_id, _patient("a", _name(given=[one])),
           _patient("b", _name(given=[other])))
    assert _gaps(client, tenant_headers)[0]["state"] == "ambiguous-patient"


@pytest.mark.parametrize("fields", [
    {"birthDate": None}, {"birthDate": "1970"}, {"birthDate": "1970-05"},
    {"birthDate": "1970-13-45"}, {"birthDate": "19700501"},
    {"birthDate": "1970-W18-5"}, {"birthDate": "1970-05-01T00:00:00Z"},
    {"gender": "unknown"}, {"gender": None},
    {"name": []}, {"name": None}, {"name": [_name(family=None)]},
    {"name": [_name(given=[])]},
    # The same two current names on both rows: neither says which is theirs.
    {"name": [_name(), _name("Newname")]}])
def test_two_rows_missing_the_same_field_do_not_agree(
        app, client, tenant_id, tenant_headers, fields):
    """Two blanks are equal and prove nothing, nor does a date we cannot read
    as a day. MUTATION: drop the birth date pattern, or the calendar check,
    or take one of two current names -> red."""
    _store(app, tenant_id, *({**_patient(p), **fields} for p in "ab"))
    assert _gaps(client, tenant_headers)[0]["state"] == "ambiguous-patient"


def test_one_other_person_among_several_rows_makes_all_ambiguous(
        app, client, tenant_id, tenant_headers):
    """MUTATION: compare only the first two rows -> red."""
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _patient("c", birthDate="1999-01-01"))
    assert _gaps(client, tenant_headers)[0]["state"] == "ambiguous-patient"


@pytest.mark.parametrize("middles", [(["Ann"], [], ["Beth"]),
                                     ([], ["Ann"], ["Beth"])])
def test_a_row_with_no_middle_name_does_not_join_two_twins(
        app, client, tenant_id, tenant_headers, middles):
    """It agrees with each twin, and the twins do not agree with each other.
    MUTATION: compare middle names only between neighbouring rows, or only
    with the first row -> red."""
    _store(app, tenant_id, *(
        _patient(pid, _name(given=["Avery", *middle]))
        for pid, middle in zip("abc", middles)))
    assert _gaps(client, tenant_headers)[0]["state"] == "ambiguous-patient"


@pytest.mark.parametrize("rows, state", [(10, "same-person"),
                                         (11, "ambiguous-patient")])
def test_ten_rows_are_compared_and_eleven_are_not(
        app, client, tenant_id, tenant_headers, rows, state):
    """MUTATION: change MAX_ROWS either way, or leave the limit out of the
    note, which would then blame details that all match -> red."""
    from r6.caregaps.same_person import MAX_ROWS
    _store(app, tenant_id, *(_patient(f"p{i:02d}") for i in range(rows)))
    resolution, _, consumer = _gaps(client, tenant_headers)
    assert resolution["state"] == state
    assert (f"only when there are {MAX_ROWS} or fewer"
            in consumer["unevaluated_note"]) is (rows > MAX_ROWS)


def test_a_named_patient_reads_that_row_alone(
        app, client, tenant_id, tenant_headers):
    """MUTATION: match the tenant's rows for a named subject too -> red."""
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"), _lipid("o2", "Patient/b"))
    resolution, detail, _ = _gaps(
        client, tenant_headers, "subject=Patient/a&include=read-together")
    assert resolution["state"] == "supplied"
    assert detail["bp-screening"] == "up_to_date"
    assert detail["lipid-screening"] == "due"


def test_a_result_that_names_nobody_is_theirs_and_a_strangers_is_not(
        app, client, tenant_id, tenant_headers):
    """MUTATION: leave unnamed results out, or count an unnamed shot
    -> red."""
    _store(app, tenant_id, _patient("a"), _patient("b"), _bp("o1", None),
           _lipid("o2", "Patient/stranger"),
           {"resourceType": "Immunization", "id": "i1", "status": "completed",
            "vaccineCode": {"coding": [{"code": "150"}]},
            "occurrenceDateTime":
                datetime.now(timezone.utc).date().isoformat()})
    _, detail, _ = _gaps(client, tenant_headers)
    assert detail["bp-screening"] == "up_to_date"
    assert detail["lipid-screening"] == detail["flu-immunization"] == "due"


def test_the_brief_lists_gaps_for_two_portals_too(
        app, client, tenant_id, tenant_headers):
    """MUTATION: drop one_person in r6/brief/routes.py -> red."""
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"), _lipid("o2", "Patient/b"))
    body = client.get("/r6/fhir/AppointmentBrief?include=read-together",
                      headers=tenant_headers).get_data(as_text=True)
    assert "may be due for an influenza" in body
    assert "due for a cholesterol" not in body
    assert "due for a blood pressure" not in body


@pytest.mark.parametrize("second", [_patient("b"), OTHER["parent"]])
def test_no_compared_value_reaches_the_answer_the_audit_or_the_log(
        app, client, tenant_id, tenant_headers, caplog, second):
    """MUTATION: put the first row's name in the note, or drop the count of
    rows from the audit -> red."""
    from r6.models import AuditEventRecord
    _store(app, tenant_id, _patient("a"), second)
    caplog.set_level("DEBUG")
    r = client.post("/r6/fhir/Patient/$care-gaps?include=read-together",
                    headers=tenant_headers, json={})
    with app.app_context():
        details = [row.detail for row in AuditEventRecord.query.filter_by(
            tenant_id=tenant_id).all() if "care-gaps" in (row.detail or "")]
    same = second["birthDate"] == "1970-05-01"
    assert len(details) == 1
    assert details[0].startswith(
        "care-gaps; subject=same-person patients=2 evaluated=7 " if same
        else "care-gaps; subject=ambiguous-patient evaluated=0 ")
    seen = r.get_data(as_text=True) + details[0] + caplog.text
    for value in ("Testerly", "testerly", "Avery", "avery", "1970-05-01",
                  "1941-05-01"):
        assert value not in seen


def test_the_answer_says_the_records_were_read_as_one_person(
        app, client, tenant_id, tenant_headers):
    """Two people can share every detail compared, and only the person can
    notice, so a client that asks has to show `note`.
    MUTATION: drop `read_together=` in caregaps/routes.py -> red."""
    _store(app, tenant_id, _patient("a"))
    _, _, one = _gaps(client, tenant_headers)
    _store(app, tenant_id, _patient("b"))
    _, _, two = _gaps(client, tenant_headers)
    assert "read_together" not in one and "one person's" not in one["note"]
    assert two["read_together"] is True
    assert two["note"] == f"{READ_TOGETHER_NOTES[PATIENT]} {one['note']}"
    # Why, what to do, and no promise to separate them.
    for said in ("birth date, sex and name match", "isn't yours",
                 "can't separate", "check with your doctor"):
        assert said in two["note"]


@pytest.mark.parametrize("rows, query", [
    ([_patient("a"), OTHER["parent"]], ""),
    ([_patient("a"), _patient("b")], "&subject=Patient/a"),
    ([], "")])
def test_it_is_said_only_when_records_were_read_together(
        app, client, tenant_id, tenant_headers, rows, query):
    """MUTATION: say it for every answer -> red."""
    _store(app, tenant_id, *rows)
    _, _, consumer = _gaps(client, tenant_headers,
                           f"include=read-together{query}")
    assert "read_together" not in consumer
    assert READ_TOGETHER_NOTES[PATIENT] not in consumer["note"]


def _brief_gaps(client, headers, query):
    """(items, the other parts by name) of the brief's care-gaps section."""
    brief = client.get(
        f"/r6/fhir/AppointmentBrief?{query}",
        headers={**headers, "X-Internal-Secret": "s" * 40}).get_json()
    [section] = [e["extension"] for e in brief["extension"]
                 if e["url"].endswith("brief-section-care-gaps")]
    return ([json.loads(f["valueString"]) for f in section
             if f["url"] == "field"],
            {f["url"]: f["valueString"] for f in section
             if f["url"] != "field"})


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
@pytest.mark.parametrize("second, together", [(_patient("b"), True),
                                              (None, False)])
def test_the_brief_says_it_beside_the_screenings_never_as_one(
        app, client, tenant_id, tenant_headers, monkeypatch, voice, second,
        together):
    """MUTATION: drop it in brief/routes.py, or in `build_care_gaps`; send it
    as an item; use the patient's words in the sample voice -> red."""
    monkeypatch.setenv("INTERNAL_TOKEN_MINT_SECRET", "s" * 40)
    _store(app, tenant_id, *filter(None, [_patient("a"), second]))
    items, parts = _brief_gaps(
        client, tenant_headers,
        f"voice={voice}&include=allergies,%20read-together")
    assert any("may be due" in item["value"] for item in items)
    assert all(item["sourceType"] == "MeasureReport" for item in items)
    assert parts.get("read-together") == (
        READ_TOGETHER_NOTES[voice] if together else None)


@pytest.mark.parametrize("unevaluated", [None, "evidence-not-read"])
def test_with_nothing_due_the_list_stays_empty(unevaluated):
    """An item here would hide the page's "nothing due". MUTATION: send the
    sentence as an item, or drop it from either return -> red."""
    from r6.brief.engine import build_care_gaps
    section = build_care_gaps({
        "consumer": {"lines": [], "unevaluated": unevaluated},
        "read_together_note": "Read together."})
    assert (section.fields, section.read_together_note) == ([], "Read together.")


NOT_ASKED = ["", "include=", "include=allergies", "include=read-togetherness",
             "read-together=1"]


@pytest.mark.parametrize("second", [_patient("b"), OTHER["parent"]])
@pytest.mark.parametrize("query", NOT_ASKED)
def test_a_client_that_does_not_ask_gets_nothing_combined(
        app, client, tenant_id, tenant_headers, query, second):
    """It might not show the warning, and the person would never hear of a
    wrong match. The answer is the one several rows always got, and says
    nothing of comparing them. MUTATION: combine whether or not the client
    asks, in either route -> red."""
    from r6.caregaps.report import _NOT_EVALUATED_NOTES
    _store(app, tenant_id, _patient("a"), second, _bp("o1", "Patient/a"))
    note = _NOT_EVALUATED_NOTES["ambiguous-patient"]
    resolution, detail, consumer = _gaps(client, tenant_headers, query)
    assert resolution == {"state": "ambiguous-patient", "subject": None}
    assert (detail, consumer["lines"]) == ({}, [])
    assert consumer["unevaluated_note"] == note
    assert "same person" not in note
    assert _brief_gaps(client, tenant_headers, query) == ([], {
        "status": "unavailable", "reason": note,
        "cause": "ambiguous-patient"})


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
def test_a_client_that_asks_is_told_why_the_rows_were_not_combined(
        app, client, tenant_id, tenant_headers, monkeypatch, voice):
    """MUTATION: drop `compared=` in brief/routes.py -> red."""
    from r6.caregaps.report import _NOT_MATCHED_NOTES
    monkeypatch.setenv("INTERNAL_TOKEN_MINT_SECRET", "s" * 40)
    _store(app, tenant_id, _patient("a"), OTHER["parent"])
    _, parts = _brief_gaps(client, tenant_headers,
                           f"voice={voice}&include=read-together")
    assert parts == {"status": "unavailable", "cause": "ambiguous-patient",
                     "reason": _NOT_MATCHED_NOTES[voice]}


#: Every other engine read that can span the tenant's Patient rows, and the
#: calls behind the MCP tools and the consumer client's record reads.
OTHER_READS = [
    ("GET", "Patient", None), ("GET", "Observation", None),
    ("GET", "Observation?patient=Patient/a", None),
    ("GET", "Observation/$lastn", None),
    ("GET", "Observation/$stats?code=8480-6", None),
    ("POST", "Observation/$interpret", {}),
    ("POST", "Observation/$interpret?subject=Patient/a", {}),
    ("GET", "$inventory", None), ("GET", "$profile-adherence", None),
    ("POST", "$share-bundle", {"patient_id": "a"}),
    ("POST", "Questionnaire/$populate",
     {"resourceType": "Parameters", "parameter": [
         {"name": "subject", "valueReference": {"reference": "Patient/a"}},
         {"name": "questionnaire", "resource": {
             "resourceType": "Questionnaire", "status": "active",
             "item": [{"linkId": "name", "type": "string",
                       "text": "Name"}]}}]}),
    ("GET", "AppointmentBrief", None),
    ("GET", "Patient/$care-gaps", None), ("POST", "Patient/$care-gaps", {}),
]


@pytest.mark.parametrize("method, path, body", OTHER_READS)
def test_no_other_read_compares_patient_rows(
        app, client, tenant_id, auth_headers, monkeypatch, method, path, body):
    """Labs and searches with no patient named read every row without
    comparing them (#1315): this says nothing about those.
    MUTATION: give `resolve_person` `combine=True` by default -> red."""
    from r6.caregaps import routes
    asked = []
    monkeypatch.setattr(routes, "same_person",
                        lambda rows: asked.append(len(rows)) or True)
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"), _lipid("o2", "Patient/b"))
    call = {"json": body} if body is not None else {}
    r = client.open(f"/r6/fhir/{path}", method=method, headers=auth_headers,
                    **call)
    assert r.status_code == 200, r.get_data(as_text=True)
    assert asked == []


def test_a_drafted_form_reads_one_patient_row(
        app, client, tenant_id, tenant_headers, auth_headers, monkeypatch):
    """MUTATION: draft the form from `resolve_person(..., combine=True)`
    -> red."""
    from r6.caregaps import routes
    from tests.actions.test_review_flow import _get, _staged_form_fill
    asked = []
    monkeypatch.setattr(routes, "same_person",
                        lambda rows: asked.append(len(rows)) or True)
    problem = {"resourceType": "Condition", "clinicalStatus": {
        "coding": [{"code": "active"}]}}
    _store(app, tenant_id, _patient("a"), _patient("b"),
           {**problem, "id": "c1", "subject": {"reference": "Patient/a"},
            "code": {"coding": [{"system": "http://snomed.info/sct",
                                 "code": "38341003"}]}},
           {**problem, "id": "c2", "subject": {"reference": "Patient/b"},
            "code": {"coding": [{"system": "http://snomed.info/sct",
                                 "code": "44054006"}]}})
    action = _staged_form_fill(client, tenant_headers, auth_headers,
                               subject_ref="Patient/a")
    r = _get(client, auth_headers, action)
    page = r.get_data(as_text=True).lower()
    assert r.status_code == 200 and "hypertens" in page
    assert "diabetes" not in page and asked == []


ROOT = Path(__file__).resolve().parents[1]


def _uses(source, name):
    """Every use of `name` in `source` that is not its definition or a plain
    import: the call, or the bare name when it is passed on or renamed."""
    tree = ast.parse(source)
    called = {id(n.func): n for n in ast.walk(tree) if isinstance(n, ast.Call)}
    found = [called.get(id(n), n) for n in ast.walk(tree)
             if name in (getattr(n, "id", ""), getattr(n, "attr", ""))]
    return found + [n for n in ast.walk(tree)
                    if isinstance(n, ast.alias) and n.name == name and n.asname]


def _asks_to_combine(source):
    """Each use of `resolve_person` that could combine: the argument, however
    it is passed, or the whole use when it is hidden."""
    found = []
    for node in _uses(source, "resolve_person"):
        if not isinstance(node, ast.Call):
            found.append(ast.unparse(node))
            continue
        hidden = (any(isinstance(a, ast.Starred) for a in node.args)
                  or any(k.arg is None for k in node.keywords))
        passed = node.args[2:3] + [k.value for k in node.keywords
                                   if k.arg == "combine"]
        found += [ast.unparse(value) for value in
                  ([node] if hidden else passed)]
    return found


def _our_python():
    skip = {"node_modules", ".venv", "tests", ".claude", "worktrees"}
    for path in ROOT.rglob("*.py"):
        where = path.relative_to(ROOT)
        if not skip & set(where.parts):
            yield str(where), path.read_text(encoding="utf-8")


def test_only_the_two_screening_routes_can_combine():
    """MUTATION: use `resolve_person` to combine from any other module, by
    keyword, position, `**kwargs` or another name, or set either route's
    `combine` to anything but what the request asked -> red."""
    using = {where: text for where, text in _our_python()
             if "resolve_person" in text}
    asks = {where: _asks_to_combine(text) for where, text in using.items()}
    assert {k: v for k, v in asks.items() if v} == {
        "r6/caregaps/routes.py": ["combine"],
        "r6/brief/routes.py": ["combine"]}
    for where in ("r6/caregaps/routes.py", "r6/brief/routes.py"):
        nodes = list(ast.walk(ast.parse(using[where])))
        assert [ast.unparse(n) for n in nodes if isinstance(n, ast.Assign)
                and ast.unparse(n.targets[0]) == "combine"] == [
            "combine = asks_to_read_together(request.args)"], where
        # And it is set nowhere else: not again, in a loop, or in a tuple.
        assert len([n for n in nodes if isinstance(n, ast.Name)
                    and n.id == "combine"
                    and isinstance(n.ctx, ast.Store)]) == 1, where


def test_only_resolve_person_makes_a_match():
    """A match made anywhere else would combine without the warning.
    MUTATION: make a `OnePerson` in another module, a second time, or in a
    helper that `resolve_person` calls -> red."""
    using = {where: text for where, text in _our_python()
             if "OnePerson" in text}
    assert {where: len(_uses(text, "OnePerson"))
            for where, text in using.items()} == {"r6/caregaps/routes.py": 2}
    [text] = using.values()
    within = {f.name: [ast.unparse(n)
                       for n in _uses(ast.unparse(f), "OnePerson")]
              for f in ast.walk(ast.parse(text))
              if isinstance(f, ast.FunctionDef)}
    assert {name: found for name, found in within.items() if found} == {
        "resolve_person": ["OnePerson(tenant_id)"],
        "subject_rows": ["OnePerson"]}


@pytest.mark.parametrize("given", [
    ("a", "b"), ["a", "b"], (), True, "Patient/a", "look-alike",
    "another tenant's", "another subject"])
def test_records_are_combined_for_nothing_but_a_match(app, tenant_id, given):
    """MUTATION: accept a list of ids, or drop the check of the type, the
    tenant or the subject -> red."""
    from types import SimpleNamespace
    from r6.caregaps.routes import (
        OnePerson, subject_resources, subject_rows)
    other = f"{tenant_id}-other"
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"), _bp("o2", "Patient/b"), _bp("o3", None))
    _store(app, other, _patient("a"), _patient("b"))
    subject = "Patient/a"
    with app.app_context():
        match = OnePerson(tenant_id)
        rows, _ = subject_rows("Observation", subject, tenant_id,
                               one_person=match)
        assert sorted(r["id"] for r in rows) == ["o1", "o2", "o3"]
        if given == "look-alike":
            given = SimpleNamespace(tenant_id=tenant_id,
                                    patient_ids=("a", "b"))
        elif given == "another tenant's":
            given = OnePerson(other)
        elif given == "another subject":
            given, subject = match, "Patient/c"
        for read in (subject_rows, subject_resources):
            with pytest.raises(TypeError):
                read("Observation", subject, tenant_id, one_person=given)


@pytest.mark.parametrize("rows", [
    [], [_patient("a")], [_patient("a"), OTHER["parent"]],
    [_patient("a"), _patient("b"), dict(OTHER["parent"], id="c")]])
def test_a_match_cannot_be_made_for_rows_that_do_not_match(
        app, tenant_id, rows):
    """The match is run where the object is made, on every row, and its ids
    cannot be given or changed. MUTATION: skip the match there -> red."""
    from dataclasses import FrozenInstanceError
    from r6.caregaps.routes import OnePerson
    _store(app, tenant_id, *rows)
    _store(app, f"{tenant_id}-two", _patient("a"), _patient("b"))
    with app.app_context():
        with pytest.raises(ValueError):
            OnePerson(tenant_id)
        with pytest.raises(TypeError):
            OnePerson(tenant_id, ("a", "b"))
        match = OnePerson(f"{tenant_id}-two")
        for name, value in (("patient_ids", ("a", "c")),
                            ("tenant_id", tenant_id)):
            with pytest.raises(FrozenInstanceError):
                setattr(match, name, value)


def test_only_the_brief_uses_the_helper_that_can_combine():
    """The brief's helper reads the request itself, so a caller cannot choose
    to combine. A new caller must also show the warning, so it is a decision
    made here. MUTATION: call it from another module or a second time, or
    give it a `combine` argument -> red."""
    uses = {where: [ast.unparse(n) for n in _uses(text, "_care_gap_result")]
            for where, text in _our_python() if "_care_gap_result" in text}
    assert uses == {
        "r6/brief/routes.py": ["_care_gap_result(tenant_id, voice)"]}
    from r6.brief.routes import _care_gap_result
    assert list(inspect.signature(_care_gap_result).parameters) == [
        "tenant_id", "voice"]


@pytest.mark.parametrize("use", [
    "resolve_person(None, t, True)", "resolve_person(None, t, combine=wants)",
    "gaps.resolve_person(None, t, combine=True)",
    "resolve_person(*args)", "resolve_person(None, t, **options)",
    "partial(resolve_person, combine=True)", "read = gaps.resolve_person",
    "from r6.caregaps.routes import resolve_person as read"])
def test_the_search_for_callers_sees_every_way_to_ask(use):
    """MUTATION: look for keywords only, or for direct calls only -> red."""
    assert _asks_to_combine(use)
    assert _asks_to_combine("resolve_person(None, t)") == []


@pytest.mark.parametrize("where", ["services/agent-orchestrator/src/*.ts",
                                   "templates/**/*.html"])
def test_no_outside_assistant_or_page_asks_to_combine(where):
    """The MCP tool and the care-gaps page cannot promise that the warning is
    shown. MUTATION: ask in tools.ts or the page -> red."""
    files = list(ROOT.glob(where))
    assert files
    assert not [p for p in files
                if "read-together" in p.read_text(encoding="utf-8")]


def test_the_register_quotes_the_sentence_the_patient_reads():
    """A clinician initials the register's copy. MUTATION: change a word of
    the patient's sentence, or the register's row limit -> red."""
    from r6.caregaps.same_person import MAX_ROWS
    text = " ".join(REGISTER.read_text(encoding="utf-8").split())
    assert f'"{READ_TOGETHER_NOTES[PATIENT]}"' in text
    assert f"More than {MAX_ROWS} rows are never read as one" in text
