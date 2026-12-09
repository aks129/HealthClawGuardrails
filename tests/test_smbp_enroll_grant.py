"""POST /r6/smbp/enroll needs a write grant (#1217).

Enroll creates an SMBPSession, which binds a patient reference to the tenant
and records whether consent was captured. Until #1217 the tenant header was
the whole credential, so anyone who could name a tenant could enroll a patient
and set consent_captured. It now calls require_grant(scope=WRITE) before the
body is parsed, as its sibling /reading does (401 on absent or rejected).

MUTATION: delete the require_grant call from r6/smbp/routes.py::enroll ->
every refusal row answers 201 and writes a session.

Synthetic data only; the patient reference is a canary.
"""

from __future__ import annotations

import pytest

from r6.models import AuditEventRecord
from r6.smbp.models import SMBPSession
from r6.stepup import generate_step_up_token

pytestmark = pytest.mark.extension

CANARY = "Patient/zelda-canaryfield-1217"
OTHER = "smbp-1217-other"


def _sessions(tenant):
    return SMBPSession.query.filter_by(tenant_id=tenant).count()


def _audit_details(tenant):
    return [r.detail or "" for r in AuditEventRecord.query.filter_by(
        tenant_id=tenant).all()]


@pytest.mark.parametrize("make_headers", [
    pytest.param(lambda t: {}, id="absent"),
    pytest.param(lambda t: {"X-Step-Up-Token": "not-a-token"}, id="garbage"),
    pytest.param(lambda t: {"X-Step-Up-Token": generate_step_up_token(
        t, ttl_seconds=-5)}, id="expired"),
    pytest.param(lambda t: {"X-Step-Up-Token": generate_step_up_token(
        OTHER)}, id="other-tenant"),
    pytest.param(lambda t: {"X-Step-Up-Token": generate_step_up_token(
        t, scope="read")}, id="read-scope"),
])
def test_enroll_refuses_a_bad_grant_and_writes_nothing(
        app, client, tenant_headers, make_headers):
    tenant = tenant_headers["X-Tenant-Id"]
    headers = dict(tenant_headers, **make_headers(tenant))
    r = client.post("/r6/smbp/enroll", headers=headers,
                    json={"patient_ref": CANARY, "consent_captured": True})
    assert r.status_code == 401, r.get_data(as_text=True)
    with app.app_context():
        assert _sessions(tenant) == 0
        assert _sessions(OTHER) == 0
        details = _audit_details(tenant)
    assert details, "a refusal must leave an audit row"
    assert all("zelda" not in d.lower() for d in details), details


def test_the_gate_runs_before_the_body_is_read(app, client, tenant_headers):
    """No token: 401, not the 400 a non-object body earns from the parser."""
    tenant = tenant_headers["X-Tenant-Id"]
    r = client.post("/r6/smbp/enroll", data=b"[1, 2]",
                    content_type="application/json", headers=tenant_headers)
    assert r.status_code == 401, r.get_data(as_text=True)
    with app.app_context():
        assert _sessions(tenant) == 0


def test_enroll_with_a_write_grant_succeeds_and_audits(app, client,
                                                       auth_headers):
    tenant = auth_headers["X-Tenant-Id"]
    r = client.post("/r6/smbp/enroll", headers=auth_headers,
                    json={"patient_ref": CANARY, "consent_captured": True})
    assert r.status_code == 201, r.get_data(as_text=True)
    sid = r.get_json()["id"]
    with app.app_context():
        assert _sessions(tenant) == 1
        row = AuditEventRecord.query.filter_by(
            tenant_id=tenant, resource_type="SMBPSession",
            resource_id=sid).first()
        details = _audit_details(tenant)
    assert row is not None, "enroll must emit an AuditEvent"
    assert row.detail == "smbp enroll"
    assert all("zelda" not in d.lower() for d in details), details
