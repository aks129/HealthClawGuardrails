"""Two Patient rows in one tenant are one person only when the birth date,
sex, last name and first given name all agree. Anything else stays
ambiguous and evaluates nothing: a wrong match gives someone else's gaps.

Synthetic data only.
"""

import json
from datetime import datetime, timezone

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


def _gaps(client, headers, query=""):
    r = client.post(f"/r6/fhir/Patient/$care-gaps{query}", headers=headers,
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
    """MUTATION: change MAX_ROWS either way -> red."""
    _store(app, tenant_id, *(_patient(f"p{i:02d}") for i in range(rows)))
    assert _gaps(client, tenant_headers)[0]["state"] == state


def test_a_named_patient_reads_that_row_alone(
        app, client, tenant_id, tenant_headers):
    """MUTATION: match the tenant's rows for a named subject too -> red."""
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"), _lipid("o2", "Patient/b"))
    resolution, detail, _ = _gaps(client, tenant_headers,
                                  "?subject=Patient/a")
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
    """MUTATION: drop patient_ids in r6/brief/routes.py -> red."""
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
    r = client.post("/r6/fhir/Patient/$care-gaps", headers=tenant_headers,
                    json={})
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
    notice. `note` is the text every client already shows.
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
    ([_patient("a"), _patient("b")], "?subject=Patient/a"),
    ([], "")])
def test_it_is_said_only_when_records_were_read_together(
        app, client, tenant_id, tenant_headers, rows, query):
    """MUTATION: say it for every answer -> red."""
    _store(app, tenant_id, *rows)
    _, _, consumer = _gaps(client, tenant_headers, query)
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
    assert (section.fields, section.read_together) == ([], "Read together.")


@pytest.mark.parametrize("query", ["", "include=allergies",
                                   "include=read-togetherness"])
def test_a_client_that_does_not_ask_for_the_warning_gets_nothing_combined(
        app, client, tenant_id, tenant_headers, query):
    """An older page would drop a part it does not know, and the person would
    never hear of a wrong match. MUTATION: combine whether or not the client
    asks -> red."""
    from r6.brief.engine import CARE_GAPS_REASON_NOT_COMBINED
    _store(app, tenant_id, _patient("a"), _patient("b"),
           _bp("o1", "Patient/a"))
    assert _brief_gaps(client, tenant_headers, query) == ([], {
        "status": "unavailable", "reason": CARE_GAPS_REASON_NOT_COMBINED})
    assert _brief_gaps(client, tenant_headers, "include=read-together")[0]


def test_the_register_quotes_the_sentence_the_patient_reads():
    """A clinician initials the register's copy. MUTATION: change a word of
    the patient's sentence -> red."""
    text = REGISTER.read_text(encoding="utf-8")
    assert f'"{READ_TOGETHER_NOTES[PATIENT]}"' in " ".join(text.split())


def test_the_care_gaps_page_draws_the_note():
    """The page draws `consumer.note` whatever else it draws.
    MUTATION: drop that line from the template -> red."""
    from tests.test_mcp_app_care_gaps import _code_only, _render_body
    assert ("if(consumer.note){ parts.push("
            "`<div class=\"note\">${esc(consumer.note)}</div>`); }"
            in _render_body(_code_only()))
