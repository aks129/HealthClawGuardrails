"""Audit detail stays PHI-free: no SMBP triage band reaches an AuditEvent.

The band is a clinical classification of the reading, so it belongs in the
response to the caller, never in the audit trail.

MUTATION: restore `detail="smbp reading band=%s" % triage["band"]` in
r6/smbp/routes.py reading() -> this test goes red.
"""
from r6.models import AuditEventRecord
import pytest

pytestmark = pytest.mark.extension

BANDS = ("at_goal", "stage1", "stage2", "crisis", "emergency")

# One unambiguous reading per band (thresholds in r6/smbp/triage.py).
READINGS = [
    ("at_goal", {"systolic": 118, "diastolic": 76}),
    ("stage1", {"systolic": 134, "diastolic": 84}),
    ("stage2", {"systolic": 150, "diastolic": 95}),
    ("crisis", {"systolic": 185, "diastolic": 121}),
    ("emergency", {"systolic": 120, "diastolic": 76,
                   "symptoms": ["chest_pain"]}),
]


def test_no_band_name_in_any_audit_detail(client, auth_headers, tenant_id, app):
    for band, values in READINGS:
        resp = client.post("/r6/smbp/reading", headers=auth_headers,
                           json={"patient_ref": "Patient/p1",
                                 "effective": "2026-06-01T08:00:00Z",
                                 **values})
        assert resp.status_code == 201, resp.get_json()
        # Each band is really exercised, so the sweep below is not vacuous.
        assert resp.get_json()["triage"]["band"] == band

    with app.app_context():
        details = [e.detail or "" for e in AuditEventRecord.query.filter_by(
            tenant_id=tenant_id).all()]
    assert details.count("smbp reading recorded") == len(READINGS), details
    for detail in details:
        for band in BANDS:
            assert band not in detail, (band, detail)
