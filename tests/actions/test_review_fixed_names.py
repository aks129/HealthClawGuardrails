"""The review page and its submit name a record the same way (#1364).

Each drafts the form again. A live service can answer one and not the other,
or in other words, and a second worker remembers none of the first one's
answers. Synthetic records only.
"""

import json
import re

import pytest

from models import db
from r6 import terminology, terminology_resolver
from r6.actions import review
from r6.models import R6Resource
from tests.approval_helpers import approval_headers, propose_headers

ICD10, SNOMED = terminology.ICD10, terminology.SNOMED


@pytest.fixture
def live(monkeypatch):
    """A live service that says something else at every call."""
    calls = []

    class _Service:
        def _lookup_code(self, system, code):
            calls.append(code)
            return {"valid": True, "display": f"Live name {len(calls)}"}
    monkeypatch.setenv(terminology_resolver.ENABLED_ENV, "true")
    monkeypatch.setattr(terminology_resolver, "_engine", lambda: _Service())
    terminology_resolver.reset_cache()
    yield calls
    terminology_resolver.reset_cache()


def _staged(client, auth_headers):
    """A form for a person with a condition the file names, and a condition
    and an allergy coded only in SNOMED CT, which nothing shipped names."""
    subject = {"reference": "Patient/p1"}
    active = {"coding": [{"code": "active"}]}
    for r in (
            {"resourceType": "Patient", "id": "p1", "birthDate": "1970-01-01",
             "name": [{"family": "Example", "given": ["Pat"]}]},
            {"resourceType": "Condition", "id": "c1", "subject": subject,
             "clinicalStatus": active,
             "code": {"coding": [{"system": ICD10, "code": "L40.9"}]}},
            {"resourceType": "Condition", "id": "c2", "subject": subject,
             "clinicalStatus": active,
             "code": {"coding": [{"system": SNOMED, "code": "123456789"}]}},
            {"resourceType": "AllergyIntolerance", "id": "a1",
             "patient": subject, "clinicalStatus": active,
             "code": {"coding": [{"system": SNOMED, "code": "987654321"}]}}):
        db.session.add(R6Resource(
            resource_type=r["resourceType"], resource_json=json.dumps(r),
            resource_id=r["id"], tenant_id=auth_headers["X-Tenant-Id"]))
    db.session.commit()
    r = client.post("/r6/actions/propose", json={
        "kind": "form-fill", "payload": {
            "to": "Intake portal", "questionnaire": "healthclaw-intake",
            "body": "new patient intake form"}},
        headers=propose_headers(auth_headers))
    aid = r.get_json()["id"]
    assert client.post(f"/r6/actions/{aid}/commit",
                       headers=auth_headers).status_code == 202
    return aid


def test_page_and_submit_use_the_same_names(app, client, auth_headers, live):
    """MUTATION: gather the content without fixed_names -> red.
    MUTATION: lookup ignores the setting -> red.
    The next test shows that `live` can be reached at all."""
    aid = _staged(client, auth_headers)
    url = f"/r6/actions/{aid}/review"
    page = client.get(url, headers=auth_headers).get_data(as_text=True)
    assert "Psoriasis, unspecified" in page and "Live name" not in page
    # What has no name is still a row the person must act on.
    assert 'name="condition-1"' in page and 'name="allergy-0"' in page
    # #1175 adds this field and refuses a submit without it. Until then the
    # page has none and "" is ignored.
    digest = re.search(r'name="draft_digest" value="([^"]*)"', page)
    r = client.post(url, json={
        "allergy-0": "confirm", "condition-0": "confirm",
        "condition-1": "confirm",
        "draft_digest": digest.group(1) if digest else ""},
        headers=approval_headers(app, auth_headers, aid))
    assert r.status_code == 200, r.get_data(as_text=True)
    kept = R6Resource.query.filter_by(
        resource_type="QuestionnaireResponse",
        tenant_id=auth_headers["X-Tenant-Id"]).one().resource_json
    assert "Psoriasis, unspecified" in kept and "Live name" not in kept
    assert live == []


def test_other_reads_still_ask_the_live_service(
        client, auth_headers, live, monkeypatch):
    """MUTATION: leave the setting on, always or when the form fails -> red."""
    aid = _staged(client, auth_headers)
    url = f"/r6/actions/{aid}/review"
    assert client.get(url, headers=auth_headers).status_code == 200
    assert terminology.lookup(SNOMED, "123456789") == "Live name 1"

    def _fail(*_a):
        raise RuntimeError
    monkeypatch.setattr(review, "with_medication_names", _fail)
    with pytest.raises(RuntimeError):
        client.get(url, headers=auth_headers)
    assert terminology.lookup(SNOMED, "223456789") == "Live name 2"
