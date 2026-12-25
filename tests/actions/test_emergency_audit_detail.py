"""The red-flag refusal at propose audits a fixed detail (#1239).

Audit detail carries no value, band, symptom, code or reference; counts are
allowed. The matched lexicon phrase is a symptom, so it stays out of the
audit row even though the free text already did.
"""
import pytest

from r6.actions import errors
from r6.actions.safety import screen_text
from tests.approval_helpers import propose_headers


@pytest.mark.parametrize('body', [
    'Patient reports crushing chest pain since 2am',
    'She says her throat closing after the new pill',
    'He has slurred speech this morning',
])
def test_emergency_refusal_audit_detail_is_fixed(client, tenant_headers, app,
                                                 body):
    matched = (screen_text(body) or {}).get('matched')
    assert matched, 'test body must hit the lexicon'

    resp = client.post('/r6/actions/propose', json={
        'kind': 'sms',
        'payload': {'to': 'Dr. Smith', 'phone': '617-555-0100', 'body': body},
    }, headers=propose_headers(tenant_headers))
    assert resp.status_code == 422
    assert resp.get_json()['error_code'] == errors.EMERGENCY_INDICATED

    with app.app_context():
        from r6.models import AuditEventRecord
        events = AuditEventRecord.query.filter_by(
            tenant_id=tenant_headers['X-Tenant-Id'],
            resource_type='ProposedAction', outcome='failure').all()
        assert [e.detail for e in events] == ['emergency_indicated']
        assert matched not in events[0].detail
