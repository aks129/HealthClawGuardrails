"""An individual NQF 0018 evaluation audits no per-patient result (#1239).

Audit detail carries no value, band, symptom, code or reference; counts are
allowed. Whether one patient's blood pressure is controlled is a clinical
fact about that person, so a controlled and an uncontrolled patient must
leave the same detail.
"""
import pytest

from r6.models import AuditEventRecord
from tests.test_quality_routes import _seed_controlled_patient

pytestmark = pytest.mark.extension

_URL = ("/r6/fhir/Measure/nqf0018-controlling-high-bp/$evaluate-measure"
        "?subject=Patient/p1&periodStart=2026-01-01&periodEnd=2026-12-31")


def _individual_detail(client, app, tenant_id, tenant_headers, sys_v, dia_v):
    _seed_controlled_patient(app, tenant_id, sys_v=sys_v, dia_v=dia_v)
    resp = client.get(_URL, headers=tenant_headers)
    assert resp.status_code == 200
    with app.app_context():
        events = AuditEventRecord.query.filter_by(
            tenant_id=tenant_id, resource_type="Measure").all()
        return [e.detail for e in events]


def test_controlled_patient_audit_detail_is_fixed(client, app, tenant_id,
                                                  tenant_headers):
    details = _individual_detail(client, app, tenant_id, tenant_headers,
                                 128, 78)
    assert details == ["nqf0018 individual"]


def test_uncontrolled_patient_audit_detail_is_fixed(client, app, tenant_id,
                                                    tenant_headers):
    details = _individual_detail(client, app, tenant_id, tenant_headers,
                                 150, 95)
    assert details == ["nqf0018 individual"]
    assert "numerator" not in details[0]
