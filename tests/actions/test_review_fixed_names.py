"""The review page and its submit name a record the same way (#1364).

Each drafts the form again. A live service can answer one and not the other,
or in other words, and a second worker remembers none of the first one's
answers. Synthetic records only.
"""

import html
import json
import re
from types import SimpleNamespace

import pytest

from models import db
from r6 import code_names, rxnav, terminology, terminology_resolver
from r6.actions import review
from r6.actions.vocabulary import MEDICINE_UNNAMED
from r6.models import R6Resource
from tests.approval_helpers import approval_headers, propose_headers

ICD10, SNOMED = terminology.ICD10, terminology.SNOMED
#: Rofecoxib, withdrawn: RxNav names it, the file of current medicines does
#: not.
WITHDRAWN = "232158"


@pytest.fixture
def live(monkeypatch):
    """Live services that say something else at every call: the one behind
    curatr and RxNav."""
    calls = []

    def _fetch(code, **_kw):
        calls.append(code)
        return SimpleNamespace(label=f"Live name {len(calls)}")

    class _Service:
        def _lookup_code(self, system, code):
            calls.append(code)
            return {"valid": True, "display": f"Live name {len(calls)}"}
    monkeypatch.setenv(terminology_resolver.ENABLED_ENV, "true")
    monkeypatch.setattr(terminology_resolver, "_engine", lambda: _Service())
    monkeypatch.setattr(rxnav, "fetch", _fetch)
    terminology_resolver.reset_cache()
    yield calls
    terminology_resolver.reset_cache()


def _staged(client, auth_headers):
    """A form for a person with a condition the file names, and a condition,
    an allergy (both only in SNOMED CT) and a medicine that nothing shipped
    names."""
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
             "code": {"coding": [{"system": SNOMED, "code": "987654321"}]}},
            {"resourceType": "MedicationRequest", "id": "m1",
             "subject": subject, "status": "active", "intent": "order",
             "medicationCodeableConcept": {"coding": [
                 {"system": terminology.RXNORM, "code": WITHDRAWN}]}}):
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
    # What has no name is still a row on the page.
    assert 'name="condition-1"' in page and 'name="allergy-0"' in page
    assert 'name="med-0"' in page
    assert MEDICINE_UNNAMED in html.unescape(page)
    # #1175 adds this field and refuses a submit without it. Until then the
    # page has none and "" is ignored.
    digest = re.search(r'name="draft_digest" value="([^"]*)"', page)
    r = client.post(url, json={
        "allergy-0": "confirm", "condition-0": "confirm",
        "condition-1": "confirm", "med-0": "no",
        "draft_digest": digest.group(1) if digest else ""},
        headers=approval_headers(app, auth_headers, aid))
    assert r.status_code == 200, r.get_data(as_text=True)
    kept = R6Resource.query.filter_by(
        resource_type="QuestionnaireResponse",
        tenant_id=auth_headers["X-Tenant-Id"]).one().resource_json
    assert "Psoriasis, unspecified" in kept and "Live name" not in kept
    # Answered "Not anymore": kept, without a name (#1382).
    [stopped] = [g["item"] for g in json.loads(kept)["item"]
                 if g["linkId"] == "medications-no-longer-taken"]
    assert len(stopped) == 1
    assert live == []


def test_other_reads_still_ask_the_live_service(
        client, auth_headers, live, monkeypatch):
    """MUTATION: leave the setting on, always or when the form fails -> red."""
    aid = _staged(client, auth_headers)
    url = f"/r6/actions/{aid}/review"
    assert client.get(url, headers=auth_headers).status_code == 200
    assert terminology.lookup(SNOMED, "123456789") == "Live name 1"
    assert terminology.lookup(terminology.RXNORM, WITHDRAWN) == "Live name 2"

    def _fail(*_a):
        raise RuntimeError
    monkeypatch.setattr(review, "with_medication_names", _fail)
    with pytest.raises(RuntimeError):
        client.get(url, headers=auth_headers)
    assert terminology.lookup(SNOMED, "223456789") == "Live name 3"


def test_without_the_file_only_our_own_wording_is_left(
        live, monkeypatch, tmp_path):
    """MUTATION: ask the live service when the file cannot be read -> red."""
    monkeypatch.setattr(code_names, "_LOCAL", type(code_names._LOCAL)())
    monkeypatch.setattr(code_names, "PATH", tmp_path / "none")
    with terminology.fixed_names():
        assert terminology.lookup(ICD10, "I10")
        assert terminology.lookup(ICD10, "L40.9") is None
    assert live == []
    assert terminology.lookup(ICD10, "L40.9") == "Live name 1"
