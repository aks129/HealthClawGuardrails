"""Signing in at the portal again opens a connection Fasten had revoked.

`patient.authorization_revoked` marked the row revoked and nothing ever set
it back, so when Fasten returned the same org_connection_id after a new
sign-in every later export was refused. Only a signed connection_success for
the same open tenant may reopen it, and only while Fasten itself says the
connection is authorized: Fasten re-signs and re-dates each retry, so the
event cannot say whether the sign-in came before the revocation.

Real signatures, synthetic ids and records. No test here reaches Fasten.
"""

import base64
import hashlib
import hmac
import json
import time
from collections import Counter
from unittest.mock import MagicMock, patch

import pytest
import requests

from models import db
from r6.fasten import ingester
from r6.fasten.api import fetch_connection_status
from r6.fasten.models import FastenConnection, FastenJob, TenantClosure
from r6.fasten.revoke import revoke_tenant
from r6.models import AuditEventRecord, R6Resource

TENANT, OTHER = "reconnect-tenant", "reconnect-other"
ORG = "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6"

#: GET /bridge/org_connection/{id} as the live service answered it, HTTP 200
#: with Basic auth, on 2026-12-27. The field names are the captured ones; every
#: value is replaced with a synthetic one. `authorized` and `revoked` were
#: seen; `refreshing` is only documented
#: (docs.connect.fastenhealth.com/api-reference/organization_connection/get).
LIVE_SHAPE = {"success": True, "data": {
    "id": "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6",
    "org_connection_id": ORG,
    "org_id": "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6",
    "catalog_brand_id": "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6",
    "catalog_portal_id": "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6",
    "catalog_endpoint_id": "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6",
    "platform_type": "epic", "api_mode": "live", "status": "authorized",
    "scope": "openid fhirUser offline_access patient/*.read",
    "consent_expires_at": "2026-01-17T00:00:00Z"}}
RAW = b"0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("FASTEN_WEBHOOK_SECRET",
                       "whsec_" + base64.b64encode(RAW).decode())
    monkeypatch.setenv("FASTEN_PUBLIC_KEY", "public_test_x")
    monkeypatch.setenv("FASTEN_PRIVATE_KEY", "private_test_x")


class Fasten:
    """Fasten's API as the engine sees it: one status, exports counted."""
    status, http, down, during = "authorized", 200, False, None

    def __init__(self):
        self.asked, self.exports = [], []

    def get(self, url, **_kw):
        self.asked.append(url)
        if self.down:
            raise requests.ConnectionError()
        if self.during:
            self.during()
        return MagicMock(status_code=self.http, json=lambda: {
            **LIVE_SHAPE,
            "data": {**LIVE_SHAPE["data"], "status": self.status}})

    def post(self, _url, json, **_kw):
        self.exports.append(json["org_connection_id"])
        return MagicMock(status_code=200, json=lambda: {"data": {
            "task_id": "t", "status": "pending"}})


@pytest.fixture
def fasten():
    fake = Fasten()
    with patch("r6.fasten.api.requests.get", fake.get), \
         patch("r6.fasten.api.requests.post", fake.post):
        yield fake


@pytest.fixture
def conn(app):
    db.session.add(FastenConnection(org_connection_id=ORG, tenant_id=TENANT))
    db.session.commit()


def _event(client, kind, signed=True, event_id="evt-1", **data):
    body = json.dumps({"api_mode": "live", "type": f"patient.{kind}",
                       "date": "2026-10-08T12:00:00Z", "id": event_id,
                       "data": {"org_connection_id": ORG, **data}})
    ts = str(int(time.time()))
    sig = base64.b64encode(hmac.new(
        RAW, f"{event_id}.{ts}.{body}".encode(), hashlib.sha256).digest())
    resp = client.post("/fasten/webhook", data=body, headers={
        "webhook-id": event_id, "webhook-timestamp": ts,
        "webhook-signature": "v1," + (sig.decode() if signed else "bm8=")})
    db.session.expire_all()
    return resp.status_code


def _success(client, **kw):
    return _event(client, "connection_success",
                  **{"external_id": TENANT, "connection_status": "authorized",
                     **kw})


def _revoked(client):
    assert _event(client, "authorization_revoked", event_id="evt-rv") == 200
    assert _status() == "revoked"


def _status():
    return db.session.get(FastenConnection, ORG).connection_status


def _audit():
    return [(r.event_type, r.agent_id, r.outcome, r.detail)
            for r in AuditEventRecord.query.filter_by(tenant_id=TENANT)
            if r.event_type != "fasten_connection_revoked"]


def _refusal(why):
    return [("fasten_import_refused", "fasten-connect", "failure",
             f"reconnect refused: {why}")]


def _export(client, monkeypatch, task, value):
    """A whole export, ingested inside the request instead of a thread."""
    records = [{"resourceType": "Patient", "id": "p1", "gender": "female",
                "birthDate": "1950-03-04"}] + [
        {"resourceType": "Observation", "id": f"o{n}", "status": "final",
         "code": {"coding": [{"system": "http://loinc.org",
                              "code": "8480-6"}]},
         "subject": {"reference": "Patient/p1"},
         "valueQuantity": {"value": value}} for n in (1, 2)]
    stream = MagicMock()
    stream.__enter__.return_value.iter_lines.return_value = [
        json.dumps(r) for r in records]
    monkeypatch.setattr(ingester.httpx, "stream", lambda *a, **k: stream)

    def now(target, args, **_kw):
        return MagicMock(start=lambda: target(*args))
    monkeypatch.setattr("r6.fasten.routes.threading.Thread", now)
    assert _event(client, "ehi_export_success", task_id=task, download_links=[
        "https://api.connect.fastenhealth.com/e.jsonl"]) == 200


def _records():
    rows = R6Resource.query.filter_by(tenant_id=TENANT).all()
    values = {json.loads(r.resource_json)["valueQuantity"]["value"]
              for r in rows if r.resource_type == "Observation"}
    return Counter(r.resource_type for r in rows), values


def test_signing_in_again_brings_records_back_without_doubling(
        client, conn, fasten, monkeypatch):
    _export(client, monkeypatch, "task-1", 120)
    counts, values = _records()
    assert (counts, values) == ({"Patient": 1, "Observation": 2}, {120})

    _revoked(client)
    _export(client, monkeypatch, "task-refused", 125)
    assert _records() == (counts, {120})
    assert FastenJob.query.filter_by(task_id="task-refused").first() is None

    assert _success(client) == 200
    assert _status() == "authorized"
    assert fasten.exports == [ORG]
    assert fasten.asked[0].endswith(f"/bridge/org_connection/{ORG}")

    _export(client, monkeypatch, "task-2", 130)
    assert _records() == (counts, {130})


def test_reopening_is_audited_without_phi(client, conn, fasten):
    _revoked(client)
    _success(client)
    assert _audit() == [("fasten_connection_reauthorized", "fasten-connect",
                         "success",
                         "reopened: Fasten reports the connection authorized")]


def test_reopening_touches_only_the_connection_named(client, conn, fasten):
    for org, tenant in (("oc-second", TENANT), ("oc-other", OTHER)):
        db.session.add(FastenConnection(org_connection_id=org,
                                        tenant_id=tenant,
                                        connection_status="revoked"))
    # Another tenant's disconnect must not hold this one closed either.
    db.session.add(TenantClosure(tenant_id=OTHER))
    db.session.commit()
    _revoked(client)
    _success(client)
    assert {c.org_connection_id: c.connection_status
            for c in FastenConnection.query} == {
        ORG: "authorized", "oc-second": "revoked", "oc-other": "revoked"}


SAID_NO, NO_ANSWER = "not authorized at Fasten", "no usable answer from Fasten"


@pytest.mark.parametrize("answer, why", [
    ({"status": "revoked"}, SAID_NO), ({"status": "refreshing"}, SAID_NO),
    ({"status": None}, NO_ANSWER), ({"http": 500}, NO_ANSWER),
    ({"down": True}, NO_ANSWER)], ids=str)
def test_a_success_fasten_does_not_confirm_changes_nothing(
        client, conn, fasten, answer, why):
    """A success from before the revocation, delivered late or replayed. The
    signature and the time on it are new, so only Fasten's status tells."""
    _success(client)                    # the original sign-in
    fasten.exports.clear()
    _revoked(client)
    vars(fasten).update(answer)
    assert _success(client) == 200      # the same event again
    assert _success(client, event_id="evt-never-seen") == 200
    assert _status() == "revoked"
    assert fasten.exports == []
    assert _audit() == _refusal(why) * 2


@pytest.mark.parametrize("ids, audited", [
    ({"external_id": OTHER}, True),
    ({"external_id": "", "tenant_id": TENANT}, True),
    ({"external_id": None}, False),     # names no tenant: dropped earlier
], ids=str)
def test_a_success_that_does_not_name_this_tenant_changes_nothing(
        client, conn, fasten, ids, audited):
    _revoked(client)
    assert _success(client, **ids) == 200
    assert _status() == "revoked"
    assert fasten.asked == fasten.exports == []
    assert _audit() == (_refusal("external_id is not this tenant") if audited else [])
    assert AuditEventRecord.query.filter_by(tenant_id=OTHER).count() == 0


def test_a_disconnect_by_the_account_holder_stays_closed(
        client, conn, fasten):
    revoke_tenant(TENANT)
    assert _success(client) == 200
    assert _status() == "revoked"
    assert fasten.asked == fasten.exports == []


def test_a_disconnect_while_fasten_is_asked_wins(client, conn, fasten):
    """The tenant is closed after the handler checked it."""
    _revoked(client)

    def close():
        db.session.add(TenantClosure(tenant_id=TENANT))
        db.session.commit()
    fasten.during = close
    _success(client)
    assert _status() == "revoked"
    assert fasten.exports == []
    assert _audit() == _refusal("changed meanwhile")


def test_an_unsigned_success_changes_nothing(client, conn, fasten):
    _revoked(client)
    assert _success(client, signed=False) == 401
    assert _status() == "revoked"
    assert fasten.asked == fasten.exports == []


def test_a_browser_cannot_reopen_it(client, conn, fasten):
    _revoked(client)
    resp = client.post("/fasten/connections", headers={"X-Tenant-Id": TENANT},
                       json={"org_connection_id": ORG,
                             "connection_status": "authorized"})
    assert resp.get_json()["status"] == "already_registered"
    db.session.expire_all()
    assert _status() == "revoked"
    assert fasten.asked == fasten.exports == []


def test_an_answer_about_another_connection_is_no_answer(fasten):
    assert fetch_connection_status(ORG) == "authorized"
    assert fetch_connection_status("oc-someone-else") is None


def test_the_id_cannot_change_the_path_asked(fasten):
    fetch_connection_status("../revoke?x=1")
    assert fasten.asked[0].endswith("/org_connection/..%2Frevoke%3Fx%3D1")


def test_no_keys_is_recorded_as_no_answer(client, conn, fasten, monkeypatch):
    monkeypatch.delenv("FASTEN_PRIVATE_KEY")
    _revoked(client)
    _success(client)
    assert _status() == "revoked"
    assert fasten.asked == fasten.exports == []
    assert _audit() == _refusal(NO_ANSWER)
