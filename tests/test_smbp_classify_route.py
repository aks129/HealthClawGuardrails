"""POST /r6/smbp/classify gives the triage band and stores nothing (#1345)."""

import pytest

from r6.models import AuditEventRecord, R6Resource
from r6.smbp.triage import classify

pytestmark = pytest.mark.extension

URL = '/r6/smbp/classify'


@pytest.mark.parametrize('body', [
    {'systolic': 200, 'diastolic': 130},
    {'systolic': 118, 'diastolic': 76},
    {'systolic': 118, 'diastolic': 76, 'symptoms': ['chest_pain']},
    {'systolic': '150', 'diastolic': '94', 'symptoms': None}])
def test_the_band_is_the_one_a_saved_reading_gets(
        client, auth_headers, body):
    resp = client.post(URL, headers=auth_headers, json=body)
    assert resp.status_code == 200
    assert resp.get_json() == {'triage': classify(
        int(body['systolic']), int(body['diastolic']), body.get('symptoms'))}


def test_nothing_is_stored(client, auth_headers):
    before = (R6Resource.query.count(), AuditEventRecord.query.count())
    client.post(URL, headers=auth_headers,
                json={'systolic': 200, 'diastolic': 130})
    assert (R6Resource.query.count(),
            AuditEventRecord.query.count()) == before


def test_it_needs_the_same_token_as_saving(client, tenant_headers,
                                           other_tenant_headers, tenant_id):
    body = {'systolic': 200, 'diastolic': 130}
    assert client.post(URL, json=body).status_code == 400
    assert client.post(URL, headers=tenant_headers,
                       json=body).status_code == 401
    crossed = {**other_tenant_headers, 'X-Tenant-Id': tenant_id}
    assert client.post(URL, headers=crossed, json=body).status_code == 401


@pytest.mark.parametrize('body', [
    None, [], 'x', {}, {'systolic': 200}, {'systolic': 'high',
                                           'diastolic': 90},
    {'systolic': 200, 'diastolic': 130, 'symptoms': 7},
    {'systolic': 1e999, 'diastolic': 90}])
def test_a_body_it_cannot_read_is_a_400(client, auth_headers, body):
    resp = client.post(URL, headers=auth_headers, json=body)
    assert resp.status_code == 400
    assert resp.get_json()['resourceType'] == 'OperationOutcome'
