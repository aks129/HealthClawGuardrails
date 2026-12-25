"""A share is about one person we can name, or it is refused (#1312).

An account can hold two Patient records: two people, or one person with
records from two sources. `$share-bundle` with no `patient_id` put them all
in one bundle, names included on the intake profile. Synthetic records only.
"""

import pytest

from models import db
from r6.models import AuditEventRecord, R6Resource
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
    {"patient_id": ""}, {"patient_id": None}, {"patient_id": []},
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
