"""The visit brief's allergies, immunizations and reported medicines.

An empty allergy list is the dangerous case: read by a person or a model it
becomes "no known allergies", which only an explicit human attestation may
say. So the section is never empty when the records were read: it says none
are listed here and to tell the clinic about any.

The three sections are sent only when `?include=` names them. A client
written before them must get exactly the answer it got before.
"""

import json

import pytest

from r6.brief.engine import (
    ALLERGY_TELL,
    ALLERGY_UNREADABLE,
    ALLERGIES_NONE_LISTED,
    DATE_NOT_SHOWN,
    DOSE_NOT_LISTED,
    ENTRY_NOT_SHOWN,
    MEDICINE_ENTRY_UNREADABLE,
    UNKNOWN,
    CHECK_WITH,
    MEDICINE_NOT_STATED,
    MEDICINE_UNCLEAR,
    UNLABELLED,
    build_allergies,
    build_immunizations,
    build_medication_statements,
    build_medications,
    generate_brief,
)
from r6.caregaps.report import _NOT_EVALUATED_NOTES
from r6.models import AuditEventRecord, R6Resource, db
from r6.voice import PATIENT, SAMPLE

pytestmark = pytest.mark.extension

_URL = "/r6/fhir/AppointmentBrief"
_PREFIX = "https://healthclaw.io/fhir/StructureDefinition/brief-section-"
_SNOMED = "http://snomed.info/sct"
_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
_CVX = "http://hl7.org/fhir/sid/cvx"
_CANARY = "Zqcanary Patientname"


def _allergy(aid, code="91936005", system=_SNOMED, clinical="active",
             verification="confirmed"):
    out = {"resourceType": "AllergyIntolerance", "id": aid,
           "patient": {"reference": "Patient/p1"},
           "code": {"text": _CANARY, "coding": [
               {"system": system, "code": code, "display": _CANARY}]}}
    if clinical:
        out["clinicalStatus"] = {"coding": [{"code": clinical}]}
    if verification:
        out["verificationStatus"] = {"coding": [{"code": verification}]}
    return out


def _shot(sid, code="140", when="2025-10-06", status="completed"):
    out = {"resourceType": "Immunization", "id": sid, "status": status,
           "patient": {"reference": "Patient/p1"},
           "vaccineCode": {"text": _CANARY, "coding": [
               {"system": _CVX, "code": code, "display": _CANARY}]}}
    if when:
        out["occurrenceDateTime"] = when
    return out


def _statement(mid, status="active", code="7980", **extra):
    return {"resourceType": "MedicationStatement", "id": mid,
            "status": status, "subject": {"reference": "Patient/p1"},
            "medicationCodeableConcept": {"text": _CANARY, "coding": [
                {"system": _RXNORM, "code": code, "display": _CANARY}]},
            "dosage": [{"text": _CANARY}], **extra}


# --- allergies ----------------------------------------------------------------

def _only_the_none_listed_line(fields):
    assert [(f.value, f.source_id) for f in fields] == [
        (ALLERGIES_NONE_LISTED, "")]


def test_no_allergy_records_says_none_here_and_to_tell_the_clinic():
    _only_the_none_listed_line(build_allergies([]))
    said = ALLERGIES_NONE_LISTED.lower()
    assert "in these records" in said and "tell the clinic" in said
    assert "no known" not in said


@pytest.mark.parametrize("code", ["716186003", "409137002", "1631000175102"])
def test_a_no_known_allergy_code_never_reads_as_a_fact(code):
    _only_the_none_listed_line(build_allergies([_allergy("a1", code)]))


def test_an_absence_beside_a_real_allergy_leaves_only_the_allergy():
    [field] = build_allergies([_allergy("a1", "716186003"), _allergy("a2")])
    assert (field.label, field.value, field.source_id) == (
        "Allergy to penicillin", "Active", "a2")


@pytest.mark.parametrize("verification", ["refuted", "entered-in-error"])
def test_a_refuted_or_mistaken_allergy_is_left_out(verification):
    _only_the_none_listed_line(build_allergies(
        [_allergy("a1", verification=verification)]))


def test_an_allergy_is_never_hidden_for_its_status_or_its_code():
    """Hiding an allergy is the unsafe mistake: a past one, one with no
    status and one we cannot name are all listed, current ones first."""
    fields = build_allergies([
        _allergy("past", clinical="resolved"),
        _allergy("bare", clinical=None),
        _allergy("odd", code="999999999999"),
        {"resourceType": "AllergyIntolerance", "id": "nocode"},
        {"resourceType": "AllergyIntolerance", "id": "junk",
         "code": "x", "clinicalStatus": {"coding": []},
         "verificationStatus": ["x"]},
    ])
    unread = ". " + ENTRY_NOT_SHOWN + ALLERGY_TELL
    assert [(f.source_id, f.label, f.value) for f in fields] == [
        ("odd", ALLERGY_UNREADABLE, "Marked active in the record" + unread),
        ("bare", "Allergy to penicillin", "Status not listed"),
        ("nocode", ALLERGY_UNREADABLE, "Status not listed" + unread),
        ("junk", ALLERGY_UNREADABLE, "Status not listed" + unread),
        ("past", "Allergy to penicillin", "Resolved"),
    ]


@pytest.mark.parametrize("clinical,word", [
    ("inactive", "Inactive"), ("resolved", "Resolved")])
def test_a_past_allergy_says_so_and_comes_after_a_current_one(clinical, word):
    """MUTATION: call it active -> red."""
    fields = build_allergies([_allergy("past", clinical=clinical),
                              _allergy("now")])
    assert [(f.source_id, f.value) for f in fields] == [
        ("now", "Active"), ("past", word)]


@pytest.mark.parametrize("code", [
    {"text": _CANARY}, {"text": "No known allergies"}, {"coding": [
        {"system": _SNOMED, "code": "999999999999", "display": _CANARY}]},
    None], ids=["words only", "says there are none", "no name for the code",
                "nothing"])
def test_an_allergy_entry_we_cannot_read_says_so_and_what_to_do(code):
    """Never the record's own words. An entry that says in words that there
    are no allergies gets the same row, so the row must be true of it too:
    it never says that there is an allergy, or that it has a name.
    MUTATION: name it from `text` or `display` -> red. MUTATION: keep the
    old names -> red. MUTATION: ask the sample person to tell -> red."""
    allergy = dict(_allergy("a1"), code=code)
    for voice, value in (
            (PATIENT, "Marked active in the record. We can't show what this "
                      "entry says. Tell the clinic about any allergy you "
                      "have."),
            (SAMPLE, "Marked active in the record. We can't show what this "
                     "entry says.")):
        [field] = build_allergies([allergy], voice)
        assert (field.label, field.value) == (
            "An allergy entry we can't read", value)


@pytest.mark.parametrize("clinical,named,unread", [
    ("active", "Active", "Marked active in the record"),
    ("inactive", "Inactive", "Marked inactive in the record"),
    ("resolved", "Resolved", "Marked resolved in the record"),
    ("odd", "Status not listed", "Status not listed"),
    (None, "Status not listed", "Status not listed")])
@pytest.mark.parametrize("verification,said", [
    ("confirmed", ""), ("unconfirmed", ", not confirmed")])
def test_each_status_an_allergy_can_show(
        clinical, named, unread, verification, said):
    """Every status a person can see. An entry we cannot read says whose
    word the status is; one with a name reads as before.
    MUTATION: leave out "not confirmed" -> red. MUTATION: put "Marked" on a
    named row, or leave it off the other -> red."""
    allergy = _allergy("a1", clinical=clinical, verification=verification)
    assert [f.value for f in build_allergies([allergy])] == [named + said]
    [field] = build_allergies([dict(allergy, code=None)], SAMPLE)
    assert field.value == f"{unread}{said}. {ENTRY_NOT_SHOWN}"


@pytest.mark.parametrize("verification", ["confirmed", "presumed", None])
def test_only_an_unconfirmed_allergy_says_it_is_not_confirmed(verification):
    """MUTATION: say it of every allergy that is not confirmed -> red."""
    [field] = build_allergies([_allergy("a1", verification=verification)])
    assert field.value == "Active"


def test_a_caller_that_did_not_read_allergies_claims_nothing():
    assert generate_brief([], [], [], [], {}).allergies == []
    _only_the_none_listed_line(
        generate_brief([], [], [], [], {}, allergies=[]).allergies)


# --- immunizations ------------------------------------------------------------

def test_shots_are_named_by_code_newest_first():
    fields = build_immunizations([
        _shot("old", when="2019"), _shot("new"),
        _shot("undated", when=None), _shot("odd", code="99999"),
        {"resourceType": "Immunization", "id": "nocode",
         "status": "completed"}])
    assert [(f.source_id, f.value) for f in fields] == [
        ("new", "Given Oct 6, 2025"), ("odd", "Given Oct 6, 2025"),
        ("old", "Given 2019"), ("undated", DATE_NOT_SHOWN),
        ("nocode", DATE_NOT_SHOWN)]
    assert "vaccine" in fields[0].label.lower()
    assert fields[1].label == UNLABELLED
    assert fields[-1].label == UNKNOWN


@pytest.mark.parametrize("status", ["not-done", "entered-in-error", "", None])
def test_a_shot_that_was_not_given_is_not_listed(status):
    assert build_immunizations([_shot("s1", status=status)]) == []


# --- medicines ----------------------------------------------------------------

@pytest.mark.parametrize("status", [
    "stopped", "completed", "on-hold", "not-taken", "entered-in-error"])
def test_stopped_medicines_are_left_out(status):
    assert build_medication_statements(
        [_statement("m1", status)], "2026-06-01") == []


@pytest.mark.parametrize("status,says", [
    ("unknown", MEDICINE_NOT_STATED), (None, MEDICINE_UNCLEAR),
    ("", MEDICINE_UNCLEAR), ("nonsense", MEDICINE_UNCLEAR),
    (["stopped"], MEDICINE_UNCLEAR), ({"code": "active"}, MEDICINE_UNCLEAR),
    (5, MEDICINE_UNCLEAR)], ids=repr)
def test_a_status_that_does_not_tell_reads_as_it_does_on_an_order(
        status, says):
    """One page lists both, so it says one thing for one status.
    MUTATION: drop the row -> red. MUTATION: say how to take it -> red."""
    order = dict(_statement("o1", status), resourceType="MedicationRequest")
    for voice, value in ((PATIENT, says + CHECK_WITH), (SAMPLE, says)):
        for fields in (
                build_medication_statements(
                    [_statement("m1", status)], "2026-06-01", voice),
                build_medications([order], voice)):
            assert [(f.label, f.value) for f in fields] == [
                ("Penicillin", value)]


@pytest.mark.parametrize("end,listed", [
    ("2025-01-01", False), ("2026-05-31T10:00:00Z", False), ("2025", False),
    ("2026-06-01", True), ("2026", True), ("2027-01-01", True),
    (None, True), (["x"], True),
    ("01/05/2025", True), ("1", True), ("201", True), ("0000", True),
    ("02026", True), ("2025-13", True), ("2025-1-1", True),
    ("0001-01-01", True), ("2025-01-32", True), ("2025-01-00", True),
    ("2025-02-30", True), ("2024-02-29", False), ("2025-02", False)])
def test_a_reported_medicine_that_has_ended_is_left_out(end, listed):
    """An end that is not a FHIR date, or is a placeholder year, does not say
    the medicine has ended.
    MUTATION: drop the shape check -> red. MUTATION: allow any year -> red.
    MUTATION: take any month and day -> red. MUTATION: days up to 31 -> red."""
    fields = build_medication_statements(
        [_statement("m1", effectivePeriod={"start": "2020", "end": end})],
        "2026-06-01")
    assert bool(fields) is listed


def test_a_reported_medicine_is_named_by_code_and_says_it_was_reported():
    fields = build_medication_statements(
        [_statement("m1"), _statement("m2", "intended", code="0")],
        "2026-06-01")
    assert [(f.label, f.value, f.source_type, f.source_id)
            for f in fields] == [
        ("Penicillin", f"Listed as taken. {DOSE_NOT_LISTED}",
         "MedicationStatement", "m1"),
        (MEDICINE_ENTRY_UNREADABLE, ENTRY_NOT_SHOWN + CHECK_WITH,
         "MedicationStatement", "m2")]


def _r5(adherence=None, status="recorded", **extra):
    """The R5/R6 shape, as tests/test_medication_statement.py stores it."""
    out = {"resourceType": "MedicationStatement", "id": "m5",
           "status": status, "medication": {"concept": {
               "text": _CANARY, "coding": [{
                   "system": _RXNORM, "code": "7980",
                   "display": _CANARY}]}}, **extra}
    if adherence:
        out["adherence"] = {"code": {"coding": [{"code": adherence}]}}
    return out


@pytest.mark.parametrize("adherence,value", [
    ("taking", f"Listed as taken. {DOSE_NOT_LISTED}"),
    ("taking-not-as-directed", f"Listed as taken. {DOSE_NOT_LISTED}"),
    (None, DOSE_NOT_LISTED), ("unknown", DOSE_NOT_LISTED)])
def test_a_recorded_r5_statement_is_listed_by_its_code(adherence, value):
    [field] = build_medication_statements([_r5(adherence)], "2026-06-01")
    assert (field.label, field.value) == ("Penicillin", value)


@pytest.mark.parametrize("statement", [
    _r5("stopped"), _r5("stopped-as-directed"), _r5("not-taking"),
    _r5("on-hold"), _r5(status="draft"), _r5(status="entered-in-error"),
    _r5("taking", effectivePeriod={"end": "2025-01-01"})])
def test_a_stopped_r5_statement_is_left_out(statement):
    assert build_medication_statements([statement], "2026-06-01") == []


_NOT_ASKED = {"system": _SNOMED, "code": "1631000175102"}


def _shapes(concept):
    """A statement of `concept` marked as taken, as R4 and as R5/R6 write it."""
    return [dict(_statement("m1"), medicationCodeableConcept=concept),
            dict(_r5("taking"), medication={"concept": concept})]


def test_an_entry_coded_only_as_an_absence_is_not_a_medicine():
    """MUTATION: list it -> red."""
    for statement in _shapes({"text": _CANARY, "coding": [_NOT_ASKED]}):
        assert build_medication_statements([statement], "2026-06-01") == []


@pytest.mark.parametrize("concept", [
    {"text": "No known medications"}, {}, None, "No known medications",
    {"coding": [{"system": "urn:local", "code": "none"}]},
    {"coding": [_NOT_ASKED, {"system": _RXNORM, "code": "7980"}]}], ids=repr)
def test_an_entry_we_cannot_name_is_not_listed_as_taken(concept):
    """It may say that there are no medicines, so the row does not say that
    there is one. MUTATION: call it a medicine, or taken -> red."""
    for statement in _shapes(concept):
        for voice, tell in ((PATIENT, CHECK_WITH), (SAMPLE, "")):
            [field] = build_medication_statements(
                [statement], "2026-06-01", voice)
            assert (field.label, field.value) == (
                MEDICINE_ENTRY_UNREADABLE, ENTRY_NOT_SHOWN + tell)


_NONE_GIVEN = {"system": _CVX, "code": "998"}


@pytest.mark.parametrize("coding", [
    [_NONE_GIVEN], [_NONE_GIVEN, {"display": _CANARY}],
    [{"system": "urn:oid:2.16.840.1.113883.12.292", "code": "998"}]])
def test_no_vaccine_administered_is_not_a_shot(coding):
    """CVX 998 is "no vaccine administered". MUTATION: list it -> red."""
    assert build_immunizations(
        [dict(_shot("s1"), vaccineCode={"coding": coding})]) == []


def test_a_shot_with_another_code_beside_998_is_kept():
    """MUTATION: drop a shot with 998 anywhere -> red."""
    [field] = build_immunizations([dict(_shot("s1"), vaccineCode={
        "coding": [_NONE_GIVEN, {"system": _CVX, "code": "140"}]})])
    assert field.value == "Given Oct 6, 2025"


def test_ended_medicines_are_left_out_when_no_date_is_given():
    ended = _statement("m1", effectivePeriod={"end": "2001-01-01"})
    assert generate_brief([], [], [], [], {}, medication_statements=[
        ended]).medication_statements == []


# --- the route ----------------------------------------------------------------

_ALL = "allergies,immunizations,medication-statements"
_SIX = ["problems", "medications", "labs", "lab-trends", "care-gaps",
        "visits"]


def _get(client, headers, include=_ALL):
    r = client.get(_URL, headers=headers, query_string=(
        {} if include is None else {"include": include}))
    assert r.status_code == 200
    return r, {
        e["url"][len(_PREFIX):]: [json.loads(f["valueString"])
                                  for f in e["extension"]
                                  if f["url"] == "field"]
        for e in r.get_json()["extension"]}


def _store(app, tenant_id, *resources):
    with app.app_context():
        for res in resources:
            db.session.add(R6Resource(
                resource_type=res["resourceType"], resource_id=res["id"],
                resource_json=json.dumps(res), tenant_id=tenant_id))
        db.session.commit()


def _audit_rows(app, tenant_id):
    with app.app_context():
        return AuditEventRecord.query.filter_by(
            tenant_id=tenant_id, resource_type="AppointmentBrief").count()


def _field(url, *fields):
    return {"url": _PREFIX + url, "extension": [
        {"url": "field", "valueString": json.dumps(dict(zip(
            ("label", "value", "sourceType", "sourceId"), f)))}
        for f in fields]}


def test_a_client_that_does_not_ask_gets_the_answer_it_always_got(
        app, client, tenant_id, tenant_headers):
    """The whole answer, word for word as it was before these sections. The
    expected value was read from the code without them.
    MUTATION: send the sections unasked -> red."""
    order = dict(_statement("o1"), resourceType="MedicationRequest")
    _store(app, tenant_id, _allergy("a1"), _shot("s1"), _statement("m1"),
           order,
           {"resourceType": "Condition", "id": "c1",
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "code": {"text": _CANARY, "coding": [
                {"system": _SNOMED, "code": "44054006"}]}},
           {"resourceType": "Encounter", "id": "e1", "status": "finished",
            "period": {"start": "2026-03-02"}})
    r, _ = _get(client, tenant_headers, include=None)
    body = r.get_json()
    gaps = body["extension"].pop(4)
    assert gaps["url"] == _PREFIX + "care-gaps"
    assert [(e["url"], e["valueString"]) for e in gaps["extension"]] == [
        ("status", "unavailable"),
        ("reason", _NOT_EVALUATED_NOTES["no-patient"]),
        ("cause", "no-patient")]
    assert body == {
        "resourceType": "Basic",
        "id": f"appointment-brief-{tenant_id}",
        "meta": {"profile": [
            "https://healthclaw.io/fhir/StructureDefinition/"
            "AppointmentBrief"]},
        "code": {"coding": [{
            "system":
                "https://healthclaw.io/fhir/CodeSystem/resource-types",
            "code": "appointment-brief", "display": "Appointment Brief"}]},
        "extension": [
            _field("problems", ("Type 2 diabetes mellitus", "Active",
                                "Condition", "c1")),
            _field("medications",
                   ("Penicillin", DOSE_NOT_LISTED, "MedicationRequest",
                    "o1")),
            _field("labs"), _field("lab-trends"),
            _field("visits", ("Visit (Mar 2, 2026)", "Finished", "Encounter",
                              "e1")),
        ],
    }


@pytest.mark.parametrize("include,more", [
    (None, []), ("", []), ("true", []), ("problems", []),
    ("allergies", ["allergies"]),
    (" immunizations ,allergies,nonsense", ["allergies", "immunizations"]),
    (["immunizations", "allergies"], ["allergies", "immunizations"]),
    (_ALL, ["allergies", "immunizations", "medication-statements"])])
def test_only_the_sections_named_are_added(
        client, tenant_headers, include, more):
    """A list is the parameter given more than once: every value counts.
    MUTATION: read the first value only -> red."""
    _, sections = _get(client, tenant_headers, include)
    assert list(sections) == _SIX + more


def test_the_route_serves_them_by_code_with_no_upstream_words(
        app, client, tenant_id, tenant_headers):
    _store(app, tenant_id, _allergy("a1"), _shot("s1"), _statement("m1"),
           _statement("m2", "stopped"))
    # Another tenant's, which must not appear.
    _store(app, "some-other-tenant", _allergy("other"))
    before = _audit_rows(app, tenant_id)
    r, sections = _get(client, tenant_headers)
    assert _CANARY not in r.get_data(as_text=True)
    assert [f["sourceId"] for f in sections["allergies"]] == ["a1"]
    assert sections["allergies"][0]["label"] == "Allergy to penicillin"
    assert [f["sourceId"] for f in sections["immunizations"]] == ["s1"]
    # Listed medicines keep their own section: never merged into orders.
    assert [f["sourceId"] for f in sections["medication-statements"]] == ["m1"]
    assert sections["medications"] == []
    assert _audit_rows(app, tenant_id) == before + 1


def test_asked_for_with_no_records_the_allergy_list_is_never_empty(
        client, tenant_headers):
    _, sections = _get(client, tenant_headers)
    assert [f["value"] for f in sections["allergies"]] == [
        ALLERGIES_NONE_LISTED]
    assert sections["immunizations"] == []
    assert sections["medication-statements"] == []


# --- where these meet the rules for orders (#1293) and odd records (#1297) -----

_ODD = [5, "x", True, None, [], ["x"], {}, {"coding": 5}, {"coding": "x"},
        {"coding": True}, {"coding": [5]}, {"coding": None},
        {"coding": {"code": "x"}}, {"coding": [{"code": ["x"]}]},
        {"coding": [{"system": 5, "code": {"x": 1}}]}]


def _odd_records(odd):
    """Each record with one field that is not what FHIR says it is. Each
    statement is one in which that field is read: a `recorded` one for
    `adherence`, one with no code of its own for the rest."""
    uncoded = _statement("x")
    del uncoded["medicationCodeableConcept"]
    records = [
        _allergy("x") | {"code": odd}, _allergy("x") | {"clinicalStatus": odd},
        _allergy("x") | {"verificationStatus": odd},
        _shot("x") | {"vaccineCode": odd},
        _shot("x") | {"occurrenceDateTime": odd},
        _statement("x") | {"status": odd},
        _statement("x") | {"effectivePeriod": odd},
        _statement("x") | {"effectivePeriod": {"end": odd}},
        _statement("x") | {"medicationCodeableConcept": odd},
        uncoded | {"medicationReference": odd},
        uncoded | {"medicationReference": {"reference": odd}},
        uncoded | {"medication": odd}, uncoded | {"medication": {
            "concept": odd}},
        _r5() | {"adherence": odd}, _r5() | {"adherence": {"code": odd}}]
    return [dict(res, id=f"r{n}") for n, res in enumerate(records)]


@pytest.mark.parametrize("odd", _ODD, ids=repr)
def test_an_odd_record_keeps_its_row_and_never_takes_the_page_down(
        app, client, tenant_id, tenant_headers, odd):
    """Through the engine as it is, then through the route.
    MUTATION: read a coding list, `adherence`, `medication` or the reference
    without r6/safe_read.py -> red, each."""
    records = _odd_records(odd)
    kinds = {"AllergyIntolerance": ("allergies", build_allergies),
             "Immunization": ("immunizations", build_immunizations),
             "MedicationStatement": (
                 "medication-statements",
                 lambda rows: build_medication_statements(
                     rows, "2026-06-01"))}
    _store(app, tenant_id, _allergy("good"), *records)
    r, sections = _get(client, tenant_headers)
    assert _CANARY not in r.get_data(as_text=True)
    assert "good" in {f["sourceId"] for f in sections["allergies"]}
    for kind, (section, build) in kinds.items():
        mine = [r for r in records if r["resourceType"] == kind]
        ids = {r["id"] for r in mine}
        assert {f.source_id for f in build(mine)} == ids
        assert ids <= {f["sourceId"] for f in sections[section]}


def test_a_medicine_both_ordered_and_reported_is_on_both_lists(
        app, client, tenant_id, tenant_headers):
    """An order not to use it does not remove the report, nor the report the
    order: which is right is not ours to say. The order's own sentence tells
    the person what to do when both are on the page."""
    order = dict(_statement("o1"), resourceType="MedicationRequest")
    _store(app, tenant_id, _statement("m1"), order,
           dict(order, id="o2", doNotPerform=True),
           dict(order, id="o3", status="on-hold"))
    _, sections = _get(client, tenant_headers)
    assert [(f["sourceId"], f["label"]) for f in sections["medications"]] == [
        ("o1", "Penicillin"), ("o2", "Order not to use: Penicillin")]
    assert "listed on this page as one to take" in (
        sections["medications"][1]["value"])
    assert [(f["sourceId"], f["label"], f["value"])
            for f in sections["medication-statements"]] == [
        ("m1", "Penicillin", f"Listed as taken. {DOSE_NOT_LISTED}")]


def test_a_reported_medicine_is_named_by_the_medication_it_points_at(
        app, client, tenant_id, tenant_headers):
    """As an order is (#1364). MUTATION: do not follow it -> red."""
    pointer = _statement("m1", medicationReference={
        "reference": "Medication/med1", "display": _CANARY})
    del pointer["medicationCodeableConcept"]
    _store(app, tenant_id, pointer, {
        "resourceType": "Medication", "id": "med1",
        "code": _statement("x")["medicationCodeableConcept"]})
    r, sections = _get(client, tenant_headers)
    assert [f["label"] for f in sections["medication-statements"]] == [
        "Penicillin"]
    assert _CANARY not in r.get_data(as_text=True)


def test_the_route_words_the_sections_for_the_sample_person(
        app, client, tenant_id, tenant_headers, monkeypatch):
    """MUTATION: leave the voice out -> red."""
    monkeypatch.setattr("r6.internal_auth.internal_secret_presented",
                        lambda: True)
    _store(app, tenant_id, _statement("m1", "unknown"),
           dict(_allergy("a1"), code={"text": "No known allergies"}))
    r = client.get(_URL, headers=tenant_headers, query_string={
        "include": _ALL, "voice": SAMPLE})
    said = r.get_data(as_text=True)
    assert MEDICINE_NOT_STATED in said and CHECK_WITH.strip() not in said
    assert ENTRY_NOT_SHOWN in said and ALLERGY_TELL not in said
    assert "no known" not in said.lower()
