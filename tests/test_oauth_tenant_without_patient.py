"""An OAuth grant does not read imported records that belong to nobody.

An import can store records and no Patient. Nothing in such a tenant says
whose they are, and a client approved earlier went on reading them (#1335).
The read gate and introspection now refuse, through one shared question
(r6.oauth.grant_refusal). The grant is not revoked: it reads again once a
live Patient is stored.

Synthetic tenant ids and records only.
"""

from __future__ import annotations

import json
import secrets
import time

import pytest
from sqlalchemy.exc import OperationalError

from r6 import oauth
from tests.test_closed_tenant_connector_exploits import (
    _approved_code, _exchange, _introspect, _refresh)
from tests.test_oauth_consent_handoff import (  # noqa: F401  (fixture)
    _register, handoff)

TENANT = 'patientless-t1'
OTHER = 'patientless-t2'
PUBLIC = 'desktop-demo'
SENTINEL = 'ZZSENTINEL-condition-text'
CONDITION = {'resourceType': 'Condition', 'id': 'c-1',
             'code': {'text': SENTINEL},
             'subject': {'reference': 'Patient/p-missing'}}
REFUSAL = ('read', 'OAuth read refused at r6.search_resources: '
                   'imported records have no Patient')


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv('READ_AUTH_ENABLED', 'true')
    monkeypatch.setenv('PUBLIC_TENANTS', PUBLIC)
    monkeypatch.setenv('MCP_INTROSPECTION_CLIENT_ID', 'mcp-server')
    monkeypatch.setenv('MCP_INTROSPECTION_CLIENT_SECRET', 'intro-secret')


def _token(tenant_id):
    token = secrets.token_urlsafe(24)
    oauth._oauth_store_set('access-token', token, {
        'client_id': 'patientless-test', 'scopes': ['fhir.read'],
        'tenant_id': tenant_id, 'aud': 'http://localhost/r6/fhir',
        'exp': time.time() + 300}, ttl=300)
    return token


def _store(app, resource, tenant_id=TENANT, source='fasten'):
    """Store as each channel does; None is a direct write."""
    from models import db
    from r6.models import R6Resource
    with app.app_context():
        db.session.add(R6Resource(
            resource_type=resource['resourceType'],
            resource_json=json.dumps(resource), tenant_id=tenant_id,
            resource_id=resource['id'], source=source))
        db.session.commit()


def _patient(app, tenant_id=TENANT, **kw):
    _store(app, {'resourceType': 'Patient', 'id': 'p-1'}, tenant_id, **kw)


def _job(app, status, ingested, tenant_id=TENANT):
    from models import db
    from r6.fasten.models import FastenJob
    with app.app_context():
        db.session.add(FastenJob(
            task_id=f'task-{secrets.token_hex(4)}', org_connection_id='oc-1',
            tenant_id=tenant_id, status=status, ingested_resources=ingested))
        db.session.commit()


def _read(client, token, tenant_id=TENANT, path='Condition?_summary=count'):
    return client.get(f'/r6/fhir/{path}', headers={
        'X-Tenant-Id': tenant_id, 'Authorization': f'Bearer {token}'})


def _active(client, token):
    return client.post('/r6/fhir/oauth/introspect', data={
        'token': token, 'client_id': 'mcp-server',
        'client_secret': 'intro-secret'}).get_json()['active']


def _failures(app, tenant_id=TENANT):
    from r6.models import AuditEventRecord
    with app.app_context():
        return [(r.event_type, r.detail) for r in AuditEventRecord.query
                .filter_by(tenant_id=tenant_id, outcome='failure').all()]


@pytest.mark.parametrize('source', ['fasten', 'upload', 'connected-app'])
def test_a_grant_stops_until_the_import_has_a_patient(client, app, source):
    """The same token, before the import, without a Patient, and with one.

    MUTATION: drop the unowned check from r6.oauth.grant_refusal -> 200.
    MUTATION: drop the channel from r6/unowned_records.py IMPORTED -> 200.
    MUTATION: put the reason in the 401 body -> the two bodies differ."""
    token = _token(TENANT)
    assert _read(client, token).status_code == 200
    assert _active(client, token) is True

    _store(app, CONDITION, source=source)
    invalid = _read(client, 'not-a-token').get_data(as_text=True)
    for path in ('Condition?_summary=count', 'Condition/c-1',
                 'Patient?_summary=count'):
        refused = _read(client, token, path=path)
        assert refused.status_code == 401, path
        # Nothing tells the caller why: the body an invalid token gets.
        assert refused.get_data(as_text=True) == invalid
    assert _active(client, token) is False

    _patient(app, source=source)
    resp = _read(client, token)
    assert (resp.status_code, resp.get_json()['total']) == (200, 1)
    assert _active(client, token) is True


def test_every_channel_but_the_sample_is_an_import():
    """A tagged channel added later has to be decided here. A route that
    stores no tag is not seen (#1340).

    MUTATION: drop 'connected-app' from IMPORTED -> red."""
    from r6.record_source import RECORD_SOURCES
    from r6.unowned_records import IMPORTED
    assert set(IMPORTED) == RECORD_SOURCES - {'sample'}


@pytest.mark.usefixtures('handoff')
def test_the_approval_survives_the_refusal(client, app):
    """Exchange and refresh still answer, with tokens that read nothing.

    MUTATION: ask grant_refusal instead of tenant_closed at the code exchange
    or the refresh -> 400, and the approval is spent."""
    _store(app, CONDITION)
    reg = _register(client)
    code, verifier = _approved_code(client, reg, TENANT)
    tokens = _exchange(client, reg, code, verifier)
    renewed = _refresh(client, reg, tokens)
    assert renewed.status_code == 200, renewed.get_data(as_text=True)
    token = renewed.get_json()['access_token']
    assert _introspect(client, token)['active'] is False
    _patient(app)
    assert _introspect(client, token)['active'] is True


def test_the_refusal_writes_one_audit_row_without_health_details(client, app):
    """MUTATION: drop the audit call from the refusal -> no row."""
    token = _token(TENANT)
    _store(app, CONDITION)
    assert _read(client, token).status_code == 401
    assert _failures(app) == [REFUSAL]


@pytest.mark.parametrize('status', [
    'pending', 'downloading', 'ingesting', 'complete', 'failed'])
def test_a_new_or_retried_import_does_not_open_the_records(
        client, app, status):
    """A retry sets its job back to pending with zero records, and the
    records an earlier run stored are still there. So the records are asked,
    not only the job.

    MUTATION: ask the job alone in r6/unowned_records.py -> 200."""
    _store(app, CONDITION)
    _job(app, status, 0)
    assert _read(client, _token(TENANT)).status_code == 401
    assert _failures(app) == [REFUSAL]


def test_an_import_from_before_records_were_tagged_is_refused(client, app):
    """Those rows have no channel, so the job answers for them.

    MUTATION: drop the job from r6/unowned_records.py -> 200."""
    _store(app, CONDITION, source=None)
    _job(app, 'complete', 1)
    assert _read(client, _token(TENANT)).status_code == 401
    assert _failures(app) == [REFUSAL]


def test_a_deleted_patient_is_no_patient(client, app):
    """MUTATION: count deleted Patients -> 200."""
    from models import db
    from r6.models import R6Resource
    _store(app, CONDITION)
    _patient(app)
    token = _token(TENANT)
    assert _read(client, token).status_code == 200
    with app.app_context():
        R6Resource.query.filter_by(
            tenant_id=TENANT, resource_type='Patient').one().is_deleted = True
        db.session.commit()
    assert _read(client, token).status_code == 401
    assert _failures(app) == [REFUSAL]


@pytest.mark.parametrize('source', [None, 'sample'])
def test_direct_writes_and_the_sample_are_left_alone(client, app, source):
    """No import wrote here. An import that stored nothing is no import.

    MUTATION: refuse any tenant with records and no Patient -> 401.
    MUTATION: count a job that stored nothing -> 401."""
    _store(app, CONDITION, source=source)
    _job(app, 'complete', 0)
    token = _token(TENANT)
    assert _read(client, token).status_code == 200
    assert _active(client, token) is True
    assert _failures(app) == []


def test_a_public_tenant_is_left_alone(client, app):
    """Its reads need no grant, and introspection agrees.

    MUTATION: drop the public tenant from r6/unowned_records.py -> the token
    is inactive."""
    _store(app, CONDITION, PUBLIC)
    token = _token(PUBLIC)
    assert _read(client, token, PUBLIC).status_code == 200
    assert _active(client, token) is True


def test_the_account_holders_own_credential_is_left_alone(client, app):
    """Their app has to see the state to explain it.

    MUTATION: ask before the step-up branch of authorize_tenant_read -> 401."""
    from r6.stepup import generate_step_up_token
    _store(app, CONDITION)
    resp = client.get('/r6/fhir/Condition?_summary=count', headers={
        'X-Tenant-Id': TENANT,
        'X-Step-Up-Token': generate_step_up_token(TENANT)})
    assert (resp.status_code, resp.get_json()['total']) == (200, 1)


def test_another_tenants_patient_and_records_do_not_count(client, app):
    """MUTATION: drop the tenant from either query -> red."""
    _store(app, CONDITION)
    _job(app, 'complete', 1)
    # OTHER has nothing of its own yet, so only TENANT's rows could refuse it.
    assert _read(client, _token(OTHER), OTHER).status_code == 200
    _patient(app, OTHER)
    assert _read(client, _token(TENANT)).status_code == 401
    assert _failures(app) == [REFUSAL]
    assert _read(client, _token(OTHER), OTHER).status_code == 200


def test_an_invalid_token_learns_nothing(client, app):
    """MUTATION: ask before the token is validated -> the tenant gains the
    refusal row the empty one does not have."""
    _store(app, CONDITION)
    refused = _read(client, 'not-a-token')
    empty = _read(client, 'not-a-token', OTHER)
    assert refused.status_code == empty.status_code == 401
    assert (refused.get_data(as_text=True).replace(TENANT, 'T')
            == empty.get_data(as_text=True).replace(OTHER, 'T'))
    assert REFUSAL not in _failures(app)


def test_a_failed_lookup_serves_nothing(client, app, monkeypatch):
    """Fail closed: a 500 with no Bundle, and no active token.

    MUTATION: catch the error and answer "not refused" -> 200."""
    from r6 import unowned_records
    asked = []

    def broken(tenant_id):
        asked.append(tenant_id)
        raise OperationalError('SELECT', {}, Exception('store down'))
    _store(app, CONDITION)
    monkeypatch.setattr(unowned_records, 'imported_without_patient', broken)
    monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)
    token = _token(TENANT)
    resp = _read(client, token)
    assert (resp.status_code, resp.get_json(silent=True)) == (500, None)
    resp = client.post('/r6/fhir/oauth/introspect', data={
        'token': token, 'client_id': 'mcp-server',
        'client_secret': 'intro-secret'})
    assert (resp.status_code, resp.get_json(silent=True)) == (500, None)
    assert asked == [TENANT, TENANT]
