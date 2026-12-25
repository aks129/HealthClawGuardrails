"""A share is about one person we can name, or it is refused (#1312).

An account can hold two Patient records: two people, or one person with
records from two sources. `$share-bundle` with no `patient_id` put them all
in one bundle, names included on the intake profile. Synthetic records only.
"""

import pytest

from models import db
from r6.models import AuditEventRecord, R6Resource
from r6.safe_read import is_about_patient, patient_named
from tests.test_share_bundle import _seed_resource

ROUTE = "/r6/fhir/$share-bundle"
#: Every word of the two people that could identify them or their care.
WORDS = ("Zzfirst", "Zzsecond", "pt-a", "pt-b", "1970-01-01", "1980-02-02",
         "38341003", "44054006")


def _patient(pid, family, born):
    return {"resourceType": "Patient", "id": pid, "birthDate": born,
            "name": [{"family": family, "given": ["Test"]}]}


def _condition(cid, pid, code):
    return {"resourceType": "Condition", "id": cid,
            "subject": {"reference": f"Patient/{pid}"},
            "code": {"coding": [{"system": "http://snomed.info/sct",
                                 "code": code}]}}


@pytest.fixture
def two_people(app, tenant_id):
    for r in (_patient("pt-a", "Zzfirst", "1970-01-01"),
              _patient("pt-b", "Zzsecond", "1980-02-02"),
              _condition("c-a", "pt-a", "38341003"),
              _condition("c-b", "pt-b", "44054006")):
        _seed_resource(app, r["resourceType"], r, tenant_id)


@pytest.mark.parametrize("body", [
    None, {}, {"profile": "intake"}, {"profile": "deidentified"},
    {"patient_id": ""}, {"patient_id": None},
    # Asking for no Patient still mixes two people's records.
    {"resource_types": ["Condition"]},
    {"profile": "deidentified", "resource_types": ["Condition"]}])
def test_two_patient_records_and_no_name_share_nothing(
        client, auth_headers, tenant_id, two_people, body):
    """MUTATION: drop the refusal; count only the types asked for; or treat an
    empty patient_id as a name -> red."""
    resp = client.post(ROUTE, json=body, headers=auth_headers)
    text = resp.get_data(as_text=True)
    assert resp.status_code == 400
    [issue] = resp.get_json()["issue"]
    assert issue["code"] == "multiple-matches"
    assert "patient_id" in issue["diagnostics"]
    assert [w for w in WORDS if w in text] == []
    [row] = AuditEventRecord.query.filter_by(
        resource_id="share-bundle", tenant_id=tenant_id).all()
    profile = (body or {}).get("profile", "intake")
    assert row.outcome == "failure"
    assert row.detail == (f"share-bundle export (profile={profile}) refused: "
                          "more than one patient record and no patient_id")


@pytest.mark.parametrize("profile", ["intake", "deidentified"])
def test_a_named_patient_is_shared_and_the_other_is_not(
        client, auth_headers, two_people, profile):
    """MUTATION: refuse on two records whatever is named -> red."""
    resp = client.post(ROUTE, headers=auth_headers,
                       json={"profile": profile, "patient_id": "pt-a"})
    assert resp.status_code == 200
    assert sorted(e["resource"]["resourceType"]
                  for e in resp.get_json()["entry"]) == ["Condition", "Patient"]
    text = resp.get_data(as_text=True)
    assert "38341003" in text
    assert ("Zzfirst" in text) == (profile == "intake")
    for word in ("Zzsecond", "pt-b", "1980-02-02", "44054006"):
        assert word not in text, word


@pytest.mark.parametrize("profile", ["checkin", "ktc"])
def test_the_profiles_with_their_own_tokens_also_need_a_name(
        client, auth_headers, two_people, monkeypatch, profile):
    """Theirs is refused before the token is looked at. MUTATION: default
    their patient_id to the first Patient -> red."""
    monkeypatch.setenv("KTC_EXPORT_ENABLED", "true")
    monkeypatch.setenv("KTC_LINK_ENABLED", "true")
    for extra in ({}, {"deliver": "link"}):
        resp = client.post(ROUTE, headers=auth_headers, json={
            "profile": profile, "resource_types": ["Patient"], **extra})
        text = resp.get_data(as_text=True)
        assert resp.status_code == 400, text
        assert "patient_id" in text
        assert [w for w in WORDS if w in text] == []


def test_a_deleted_record_and_another_tenants_do_not_count(
        app, client, auth_headers, tenant_id, other_tenant_headers):
    """MUTATION: count deleted rows, or every tenant's -> red."""
    kept = _patient("pt-a", "Zzfirst", "1970-01-01")
    _seed_resource(app, "Patient", kept, tenant_id)
    gone = _seed_resource(
        app, "Patient", _patient("pt-b", "Zzsecond", "1980-02-02"), tenant_id)
    R6Resource.query.filter_by(id=gone, tenant_id=tenant_id).one(
        ).is_deleted = True
    db.session.commit()
    _seed_resource(app, "Patient", _patient("pt-c", "Zzthird", "1990-03-03"),
                   other_tenant_headers["X-Tenant-Id"])
    resp = client.post(ROUTE, json={}, headers=auth_headers)
    assert resp.status_code == 200
    assert [e["resource"]["id"] for e in resp.get_json()["entry"]] == ["pt-a"]


def test_without_a_token_nobody_learns_there_is_more_than_one(
        client, tenant_headers, two_people):
    """MUTATION: refuse before the step-up check -> red."""
    resp = client.post(ROUTE, json={}, headers=tenant_headers)
    assert resp.status_code == 401
    assert "more than one" not in resp.get_data(as_text=True)


# --- one live patient, and what is left of the others -------------------------

def _delete(tenant_id, rid):
    R6Resource.query.filter_by(
        resource_type="Patient", id=rid,
        tenant_id=tenant_id).one().is_deleted = True
    db.session.commit()


def _refused(resp, tenant_id, code, reason, profile="intake"):
    """A 400 with this code, no word about anyone, and one audit entry."""
    text = resp.get_data(as_text=True)
    assert resp.status_code == 400, text
    assert [i["code"] for i in resp.get_json()["issue"]] == [code]
    assert [w for w in WORDS if w in text] == []
    [row] = AuditEventRecord.query.filter_by(
        resource_id="share-bundle", tenant_id=tenant_id).all()
    assert (row.outcome, row.detail) == (
        "failure", f"share-bundle export (profile={profile}) refused: {reason}")


@pytest.fixture
def leftovers(app, tenant_id, two_people):
    """pt-a lives. pt-b is deleted and their Condition is not. The rest name
    a patient never stored, nobody, or somebody we cannot read."""
    _delete(tenant_id, "pt-b")
    for rid, extra in {
            "c-never-stored": {"subject": {"reference": "Patient/pt-z"}},
            "c-names-nobody": {},
            "c-display-only": {"subject": {"display": "Zzsecond"}},
            "c-odd-subject": {"subject": "Patient/pt-a"},
            "c-another-type": {"subject": {"reference": "Group/pt-a"}},
            "c-names-both": {"subject": {"reference": "Patient/pt-a"},
                             "patient": {"reference": "Patient/pt-b"}},
    }.items():
        _seed_resource(app, "Condition", {
            "resourceType": "Condition", "id": rid, **extra}, tenant_id)


@pytest.mark.parametrize("profile", ["intake", "deidentified"])
@pytest.mark.parametrize("named", [{}, {"patient_id": "pt-a"}])
def test_only_the_live_patients_own_records_go(
        client, auth_headers, leftovers, profile, named):
    """MUTATION: leave out nothing when no patient_id is given; share a
    record that names nobody; or let any one matching reference do -> red."""
    resp = client.post(ROUTE, headers=auth_headers,
                       json={"profile": profile, **named})
    assert resp.status_code == 200
    assert sorted(e["resource"]["id"] for e in resp.get_json()["entry"]) == [
        "c-a", "pt-a"]
    text = resp.get_data(as_text=True)
    assert "38341003" in text
    for word in ("Zzsecond", "pt-b", "1980-02-02", "44054006"):
        assert word not in text, word
    if profile == "deidentified":
        for e in resp.get_json()["entry"]:
            assert {"system": "https://healthclaw.io/patient-id",
                    "value": "pt-a"} in e["resource"]["identifier"]


@pytest.mark.parametrize("profile", ["intake", "deidentified"])
@pytest.mark.parametrize("body", [
    {"patient_id": "pt-b"}, {"patient_id": "pt-z"},
    {"patient_id": "Patient/pt-a"},
    # Text a database driver will not take: a miss, not a 500.
    {"patient_id": "pt-a\x00"}, {"patient_id": "\ud800"}])
def test_naming_a_deleted_or_unknown_patient_is_refused(
        client, auth_headers, tenant_id, leftovers, profile, body):
    """Their leftover records are not shared either. MUTATION: look the named
    patient up without is_deleted, or not at all -> red."""
    _refused(client.post(ROUTE, headers=auth_headers,
                         json={"profile": profile, **body}),
             tenant_id, "not-found", "no such patient record", profile)


@pytest.mark.parametrize("body", [{}, {"resource_types": ["Condition"]},
                                  {"patient_id": "pt-a"}])
@pytest.mark.parametrize("deleted", [True, False])
def test_with_no_live_patient_nothing_goes(
        app, client, auth_headers, tenant_id, body, deleted):
    """Deleted, or never stored; the Condition is still here. MUTATION: share
    when there is no live Patient -> red."""
    _seed_resource(app, "Condition", _condition("c-a", "pt-a", "38341003"),
                   tenant_id)
    if deleted:
        _seed_resource(app, "Patient",
                       _patient("pt-a", "Zzfirst", "1970-01-01"), tenant_id)
        _delete(tenant_id, "pt-a")
    _refused(client.post(ROUTE, json=body, headers=auth_headers),
             tenant_id, "not-found", "no such patient record")


@pytest.mark.parametrize("name", ["pt-z", "", None])
def test_the_refusal_says_the_id_is_what_did_not_match(
        app, client, auth_headers, tenant_id, name):
    """"There is no patient record" reads as an empty account when a wrong id
    is what missed. MUTATION: one sentence for both -> red."""
    if name:
        _seed_resource(app, "Patient",
                       _patient("pt-a", "Zzfirst", "1970-01-01"), tenant_id)
    resp = client.post(ROUTE, headers=auth_headers, json={"patient_id": name})
    _refused(resp, tenant_id, "not-found", "no such patient record")
    assert resp.get_json()["issue"][0]["diagnostics"] == (
        ("No live patient record matches patient_id" if name else
         "There is no patient record to share") + ", so nothing was shared.")


@pytest.mark.parametrize("odd", [
    ["pt-a"], [], {"id": "pt-a"}, {}, 7, 0, True, False])
def test_a_patient_id_that_is_not_text_is_refused(
        app, client, auth_headers, tenant_id, odd):
    """It was an empty 200, which reads as "no records". MUTATION: take a
    falsy one as not given, or look an odd one up -> red."""
    _seed_resource(app, "Patient", _patient("pt-a", "Zzfirst", "1970-01-01"),
                   tenant_id)
    _refused(client.post(ROUTE, json={"patient_id": odd}, headers=auth_headers),
             tenant_id, "value", "patient_id is not text")


@pytest.mark.parametrize("ref,mine", [
    ("Patient/pt-a", True), ("Patient/pt-a/_history/2", True),
    ("https://ehr.example/fhir/Patient/pt-a", True),
    ("urn:uuid:pt-a", True), ("Patient/pt-ab", False), ("pt-a", False),
    ("Group/pt-a", False), ("", False), (None, False)])
@pytest.mark.parametrize("field", ["subject", "patient", "beneficiary"])
def test_the_reference_forms_that_name_the_patient(field, ref, mine):
    """The forms labs and care gaps take (#867), so a share does not lose
    records labs shows. MUTATION: compare with Patient/<id> exactly -> red."""
    assert is_about_patient({field: {"reference": ref}}, "pt-a") is mine


# --- an id as long as the store holds -----------------------------------------

@pytest.mark.parametrize("length", [64, 65, 128, 129, 200, 255])
@pytest.mark.parametrize("profile", [
    "intake", "deidentified", "checkin", "ktc"])
def test_a_long_patient_id_keeps_its_records(
        app, client, monkeypatch, profile, length):
    """The store takes 255 characters; the reader took 128, and the patient's
    records went missing without a word. MUTATION: restore 128 -> red."""
    from tests import checkin_fixtures as f
    from r6.stepup import generate_step_up_token
    monkeypatch.setenv("KTC_EXPORT_ENABLED", "true")
    pid = "e" * length
    # One record for each field that names a patient.
    f.seed(app, f.patient(pid), f.condition("ci-cond", pid),
           f.nka_allergy("ci-nka", pid), f.coverage("ci-cov", pid),
           f.organization())
    types = ["AllergyIntolerance", "Condition", "Coverage", "Patient"]
    if profile in ("checkin", "ktc"):
        mint = f.mint(client, types, purpose=profile)
        assert mint.status_code == 200, mint.get_data(as_text=True)
        token = mint.get_json()["token"]
    else:
        token = generate_step_up_token(f.TENANT)
    resp = client.post(ROUTE, headers={"X-Tenant-Id": f.TENANT,
                                       "X-Step-Up-Token": token},
                       json={"profile": profile, "patient_id": pid,
                             "resource_types": types})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    ids = sorted(r["id"] for r in f.resources(resp)
                 if r["resourceType"] != "Organization")
    assert ids == ["ci-cond", "ci-cov", "ci-nka", pid]


@pytest.mark.parametrize("profile", [
    "intake", "deidentified", "checkin", "ktc"])
def test_an_id_longer_than_the_store_holds_is_refused(
        client, auth_headers, monkeypatch, two_people, profile):
    """`checkin` and `ktc` refuse the shape; the other two find no such
    patient, and there the width is what `patient_named` checks. MUTATION:
    widen the pattern to 256 -> red."""
    monkeypatch.setenv("KTC_EXPORT_ENABLED", "true")
    resp = client.post(ROUTE, headers=auth_headers, json={
        "profile": profile, "patient_id": "e" * 256,
        "resource_types": ["Patient"]})
    assert resp.status_code == 400
    assert "entry" not in resp.get_json()
    if profile in ("intake", "deidentified"):
        assert resp.get_json()["issue"][0]["code"] == "not-found"
    assert patient_named(
        {"subject": {"reference": "Patient/" + "e" * 256}}) is None


# --- the profiles with their own tokens ---------------------------------------

@pytest.mark.parametrize("case,ids", [
    ("live", ["ci-cond", "ci-pt-1"]), ("two-names", ["ci-pt-1"]),
    ("absolute", ["ci-pt-1"])])
def test_checkin_shares_only_a_live_patients_own(app, client, case, ids):
    """ktc sends what the same `collect` gives it. MUTATION: let the first
    matching reference do -> red."""
    from tests import checkin_fixtures as f
    f.seed(app, f.patient())
    cond = f.condition()
    cond["id"] = "ci-cond"
    if case == "two-names":
        cond["patient"] = {"reference": f"Patient/{f.SIBLING}"}
    if case == "absolute":
        cond["subject"] = {"reference": f"https://h.example/Patient/{f.PT}"}
    f.seed(app, cond)
    types = ["Condition", "Patient"]
    resp = f.export(client, f.token(client, types), types)
    assert resp.status_code == 200
    assert sorted(r["id"] for r in f.resources(resp)) == [
        i.replace("ci-pt-1", f.PT) for i in ids]


def test_checkin_refuses_a_deleted_patient_and_keeps_the_token(app, client):
    """The retry with the same single-use token works once the record is
    back. MUTATION: refuse after the token is spent, or answer an empty
    bundle -> red."""
    from tests import checkin_fixtures as f
    f.seed(app, f.patient(), f.condition())
    _delete(f.TENANT, f.PT)
    types = ["Condition", "Patient"]
    tok = f.token(client, types)
    resp = f.export(client, tok, types)
    assert resp.status_code == 422
    assert [i["code"] for i in resp.get_json()["issue"]] == ["not-found"]
    assert f.PT not in resp.get_data(as_text=True)
    [row] = AuditEventRecord.query.filter_by(
        tenant_id=f.TENANT, resource_id="share-bundle").all()
    assert (row.outcome, row.detail) == (
        "failure", "share-bundle export (profile=checkin) refused: "
                   "no live patient record")
    R6Resource.query.filter_by(resource_type="Patient", id=f.PT,
                               tenant_id=f.TENANT).one().is_deleted = False
    db.session.commit()
    resp = f.export(client, tok, types)
    assert resp.status_code == 200
    assert len(f.resources(resp)) == 2


def test_checkin_does_not_say_a_patient_is_missing_without_a_token(client):
    """MUTATION: refuse before the grant -> red."""
    from tests import checkin_fixtures as f
    assert f.export(client, None, ["Patient"]).status_code == 401


# --- saying that something was left out ---------------------------------------

_TAG = {"system": "https://healthclaw.io/share-completeness",
        "code": "may-be-incomplete",
        "display": "Some records were left out because they could not be shown "
                   "to be this patient's. This may not be a complete record."}


def _audit(tenant_id):
    [row] = AuditEventRecord.query.filter_by(
        resource_id="share-bundle", tenant_id=tenant_id).all()
    return row


@pytest.mark.parametrize("profile", ["intake", "deidentified"])
def test_left_out_records_are_counted_and_the_bundle_says_so(
        client, auth_headers, tenant_id, leftovers, profile):
    """Six odd records and the deleted patient's one. The number is in the
    audit entry only. MUTATION: do not count, or do not tag -> red."""
    resp = client.post(ROUTE, headers=auth_headers, json={"profile": profile})
    assert resp.get_json()["meta"] == {"tag": [_TAG]}
    row = _audit(tenant_id)
    assert (row.outcome, row.detail) == (
        "success", f"share-bundle export (profile={profile}): 2 resources "
                   "across 2 type(s); left_out=7; other_patients=0")


def test_only_the_types_asked_for_are_counted(
        client, auth_headers, tenant_id, leftovers):
    """MUTATION: tag every Bundle -> red."""
    resp = client.post(ROUTE, headers=auth_headers,
                       json={"resource_types": ["Patient"]})
    assert "meta" not in resp.get_json()
    assert _audit(tenant_id).detail.endswith("; left_out=0; other_patients=0")


def test_another_live_patients_records_are_not_missing(
        client, auth_headers, tenant_id, two_people):
    """The other patient may be the same person from another source, so the
    audit entry has how many there are, and no more. MUTATION: count every
    record that is not this patient's; or leave the number out -> red."""
    resp = client.post(ROUTE, headers=auth_headers, json={"patient_id": "pt-a"})
    assert resp.status_code == 200
    assert "meta" not in resp.get_json()
    assert _audit(tenant_id).detail.endswith("; left_out=0; other_patients=1")


def test_a_type_that_names_no_patient_stays_out_and_is_counted(
        app, client, auth_headers, tenant_id, two_people):
    """MUTATION: share a record that names nobody -> red."""
    _seed_resource(app, "Organization", {
        "resourceType": "Organization", "id": "org"}, tenant_id)
    resp = client.post(ROUTE, headers=auth_headers, json={
        "patient_id": "pt-a", "resource_types": ["Patient", "Organization"]})
    assert [e["resource"]["id"] for e in resp.get_json()["entry"]] == ["pt-a"]
    assert resp.get_json()["meta"] == {"tag": [_TAG]}
    assert _audit(tenant_id).detail.endswith("; left_out=1; other_patients=1")


def test_somebody_elses_policy_that_covers_the_patient_still_goes(
        app, client, auth_headers, tenant_id, two_people):
    """The beneficiary decides, not the subscriber. MUTATION: read
    `subscriber` as naming the patient too -> red."""
    _seed_resource(app, "Coverage", {
        "resourceType": "Coverage", "id": "cov", "status": "active",
        "beneficiary": {"reference": "Patient/pt-a"},
        "subscriber": {"reference": "Patient/pt-b"}}, tenant_id)
    resp = client.post(ROUTE, headers=auth_headers, json={
        "patient_id": "pt-a", "resource_types": ["Coverage"]})
    assert [e["resource"]["id"] for e in resp.get_json()["entry"]] == ["cov"]


def test_a_record_that_names_nobody_is_not_none_s():
    """MUTATION: drop the None check -> red."""
    assert patient_named({}) is None
    assert is_about_patient({}, None) is False
