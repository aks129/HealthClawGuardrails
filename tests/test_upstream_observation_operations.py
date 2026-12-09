"""Observation $lastn and $stats in upstream-proxy mode.

Both read only HealthClaw's local store, so over a real FHIR server they
answered an empty Bundle and `count: 0` while the server held the readings.
They now go to the upstream (`$lastn` is forwarded, `$stats` is computed from
a bounded search) and the result passes the same guardrails as a search:
redaction, our own fullUrl, a PHI-free AuditEvent, a sanitized error.

A real FHIRUpstreamProxy runs against an httpx.MockTransport upstream; only
the HTTP peer is faked. Synthetic data. The behaviour against a real server
(WSO2 FHIR Server) is recorded in the PR description, not asserted here.
"""

import json
from unittest.mock import patch

import httpx
import pytest

from r6 import fhir_proxy
from r6.models import AuditEventRecord

UP_BASE = 'https://upstream-ops.example/fhir'
CANARY = 'Zebulon Quixote-Canary'
LOINC_HBA1C = '4548-4'
LOINC_BP = '85354-9'


@pytest.fixture(autouse=True)
def _reset():
    fhir_proxy.reset_proxy()
    yield
    fhir_proxy.reset_proxy()


def _obs(oid, code, value=None, patient='pat-1', when='2026-01-01'):
    obs = {
        'resourceType': 'Observation', 'id': oid, 'status': 'final',
        'code': {'coding': [{'system': 'http://loinc.org', 'code': code}]},
        'subject': {'reference': f'Patient/{patient}', 'display': CANARY},
        'effectiveDateTime': when,
        'performer': [{'display': CANARY}],
    }
    if value is not None:
        obs['valueQuantity'] = {'value': value, 'unit': '%'}
    return obs


def _bundle(*resources, total=None):
    return {
        'resourceType': 'Bundle', 'type': 'searchset',
        'total': len(resources) if total is None else total,
        'link': [{'relation': 'next', 'url': f'{UP_BASE}/page2'}],
        'entry': [{'fullUrl': f'{UP_BASE}/Observation/{r["id"]}', 'resource': r}
                  for r in resources],
    }


def _proxy(handler):
    proxy = fhir_proxy.FHIRUpstreamProxy(UP_BASE)
    proxy._client = httpx.Client(base_url=UP_BASE,
                                 transport=httpx.MockTransport(handler))
    return proxy


def _serve(body, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=body)
    return _proxy(handler)


def _get(client, path, headers, proxy):
    with patch('r6.routes.get_proxy_for_request', return_value=proxy):
        return client.get(path, headers=headers)


def _audits(app, tenant_id, **kw):
    with app.app_context():
        return [(r.detail, r.outcome) for r in
                AuditEventRecord.query.filter_by(
                    tenant_id=tenant_id, resource_type='Observation',
                    event_type='read', **kw).all()]


# --- $lastn -----------------------------------------------------------------

def test_lastn_is_forwarded_and_returns_upstream_observations(
        client, tenant_headers):
    """Protects: `$lastn` reads the upstream, not the local store.

    MUTATION: delete the `if proxy:` branch in observation_lastn (r6/routes.py); the Bundle
    comes back empty and this goes red.
    """
    seen = []
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.9),
                           _obs('o2', LOINC_BP, 130)), seen=seen)
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1'
                        f'&code={LOINC_HBA1C}&max=3', tenant_headers, proxy)

    assert resp.status_code == 200
    body = resp.get_json()
    assert body['resourceType'] == 'Bundle'
    assert [e['resource']['id'] for e in body['entry']] == ['o1', 'o2']
    assert body['total'] == 2
    assert body['_source'] == 'upstream'

    assert len(seen) == 1
    assert seen[0].url.path == '/fhir/Observation/$lastn'
    q = dict(seen[0].url.params)
    assert q == {'patient': 'Patient/pat-1', 'code': LOINC_HBA1C, 'max': '3'}


def test_lastn_response_is_redacted_and_carries_no_upstream_url(
        client, tenant_headers):
    """Protects: Observations from the upstream leave redacted, under our URL.

    MUTATION: in upstream_lastn (r6/upstream_observation_ops.py), pass `resource_data` to
    add_disclaimer without apply_redaction; the canary name appears and this
    goes red.
    """
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.9)))
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1',
                tenant_headers, proxy)
    blob = json.dumps(resp.get_json())

    assert resp.status_code == 200
    assert CANARY not in blob
    assert 'upstream-ops.example' not in blob
    assert resp.get_json()['entry'][0]['fullUrl'].endswith(
        '/r6/fhir/Observation/o1')


def test_lastn_upstream_read_is_audited_without_phi(
        client, tenant_headers, tenant_id, app):
    """Protects: an upstream `$lastn` read writes an AuditEvent.

    MUTATION: delete the success _audit call in upstream_lastn; no row, red.
    """
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.9)))
    _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1',
         tenant_headers, proxy)

    rows = _audits(app, tenant_id, outcome='success')
    assert any('$lastn (upstream)' in d and 'results=1' in d for d, _ in rows)
    assert CANARY not in json.dumps(rows)


def test_lastn_rejects_malformed_patient_before_any_upstream_call(
        client, tenant_headers):
    seen = []
    proxy = _serve(_bundle(), seen=seen)
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=http://evil/x',
                tenant_headers, proxy)
    assert resp.status_code == 400
    assert seen == []


def test_lastn_upstream_without_the_operation_is_not_an_empty_bundle(
        client, tenant_headers, tenant_id, app):
    proxy = _serve({'resourceType': 'OperationOutcome',
                    'issue': [{'severity': 'error', 'code': 'not-supported',
                               'diagnostics': CANARY}]}, status=404)
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1',
                tenant_headers, proxy)

    assert resp.status_code == 404
    body = resp.get_json()
    assert body['resourceType'] == 'OperationOutcome'
    assert CANARY not in json.dumps(body)
    rows = _audits(app, tenant_id, outcome='failure')
    assert any('$lastn (upstream): rejected HTTP 404' in d for d, _ in rows)


def test_lastn_non_bundle_upstream_body_is_refused(client, tenant_headers):
    proxy = _serve({'resourceType': 'Patient', 'id': 'x'})
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1',
                tenant_headers, proxy)
    assert resp.status_code == 502


def _private_tenant_headers(token_tenant=None):
    """Headers for a non-public tenant; the token may name another tenant."""
    from r6.stepup import generate_step_up_token
    headers = {'X-Tenant-Id': 'private-tenant'}
    if token_tenant:
        headers['X-Step-Up-Token'] = generate_step_up_token(token_tenant)
    return headers


@pytest.mark.parametrize('token_tenant', [None, 'other-tenant'])
def test_lastn_still_requires_a_tenant_bound_token_when_read_auth_is_on(
        client, monkeypatch, token_tenant):
    monkeypatch.setenv('READ_AUTH_ENABLED', 'true')
    seen = []
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.9)), seen=seen)
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1',
                _private_tenant_headers(token_tenant), proxy)
    assert resp.status_code == 401
    assert seen == []


def test_lastn_with_the_right_tenant_token_reaches_the_upstream(
        client, monkeypatch):
    monkeypatch.setenv('READ_AUTH_ENABLED', 'true')
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.9)))
    resp = _get(client, '/r6/fhir/Observation/$lastn?patient=pat-1',
                _private_tenant_headers('private-tenant'), proxy)
    assert resp.status_code == 200
    assert resp.get_json()['total'] == 1


# --- $stats -----------------------------------------------------------------

def _params(body):
    out = {}
    for p in body['parameter']:
        out[p['name']] = next(v for k, v in p.items() if k != 'name')
    return out


def test_stats_is_computed_from_the_upstream_observations(
        client, tenant_headers):
    seen = []
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.0),
                           _obs('o2', LOINC_HBA1C, 8.0),
                           _obs('o3', LOINC_HBA1C, 9.0)), seen=seen)
    resp = _get(client, f'/r6/fhir/Observation/$stats?code={LOINC_HBA1C}'
                        '&patient=pat-1', tenant_headers, proxy)

    assert resp.status_code == 200
    p = _params(resp.get_json())
    assert (p['count'], p['min'], p['max'], p['mean']) == (3, 7.0, 9.0, 8.0)
    assert p['unit'] == '%'

    q = dict(seen[0].url.params)
    assert seen[0].url.path == '/fhir/Observation'
    assert q['code'] == LOINC_HBA1C and q['patient'] == 'Patient/pat-1'
    assert int(q['_count']) > 0


def test_stats_does_not_trust_the_upstream_to_apply_the_filters(
        client, tenant_headers):
    """Protects: `code` and `patient` are applied to what the upstream returns.

    MUTATION: delete the patient re-filter in
    upstream_stats (patient case), or the `if code:` filter in
    stats_result (code case); count rises above 1 and this goes red.
    """
    # An upstream that ignores `code` and `patient` returns everything.
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.0),
                           _obs('o2', LOINC_BP, 130),
                           _obs('o3', LOINC_HBA1C, 99, patient='pat-2')))
    resp = _get(client, f'/r6/fhir/Observation/$stats?code={LOINC_HBA1C}'
                        '&patient=pat-1', tenant_headers, proxy)

    p = _params(resp.get_json())
    assert (p['count'], p['max']) == (1, 7.0)


def test_stats_response_has_no_resource_content(client, tenant_headers):
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.0)))
    resp = _get(client, '/r6/fhir/Observation/$stats', tenant_headers, proxy)
    blob = json.dumps(resp.get_json())
    assert CANARY not in blob and 'upstream-ops.example' not in blob


def test_stats_refuses_rather_than_summarise_a_partial_result(
        client, tenant_headers, tenant_id, app):
    """Protects: no statistic over a truncated page.

    MUTATION: delete the `total > len(entries)` refusal; a mean over one
    Observation of 5000 is returned with 200 and this goes red.
    """
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.0), total=5000))
    resp = _get(client, f'/r6/fhir/Observation/$stats?code={LOINC_HBA1C}',
                tenant_headers, proxy)

    assert resp.status_code == 422
    body = resp.get_json()
    assert body['resourceType'] == 'OperationOutcome'
    assert body['issue'][0]['code'] == 'too-costly'
    rows = _audits(app, tenant_id, outcome='failure')
    assert any('$stats (upstream)' in d for d, _ in rows)


def test_stats_upstream_error_surfaces_and_is_audited(
        client, tenant_headers, tenant_id, app):
    proxy = _serve({'resourceType': 'OperationOutcome',
                    'issue': [{'severity': 'error', 'code': 'processing',
                               'diagnostics': CANARY}]}, status=500)
    resp = _get(client, '/r6/fhir/Observation/$stats', tenant_headers, proxy)

    assert resp.status_code == 502
    assert CANARY not in json.dumps(resp.get_json())
    rows = _audits(app, tenant_id, outcome='failure')
    assert any('$stats (upstream): rejected HTTP 502' in d for d, _ in rows)


def test_stats_upstream_read_is_audited_without_phi(
        client, tenant_headers, tenant_id, app):
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.0)))
    _get(client, f'/r6/fhir/Observation/$stats?code={LOINC_HBA1C}',
         tenant_headers, proxy)
    rows = _audits(app, tenant_id, outcome='success')
    assert any('$stats (upstream)' in d and 'count=1' in d for d, _ in rows)
    assert CANARY not in json.dumps(rows)


@pytest.mark.parametrize('token_tenant', [None, 'other-tenant'])
def test_stats_still_requires_a_tenant_bound_token_when_read_auth_is_on(
        client, monkeypatch, token_tenant):
    monkeypatch.setenv('READ_AUTH_ENABLED', 'true')
    seen = []
    proxy = _serve(_bundle(_obs('o1', LOINC_HBA1C, 7.0)), seen=seen)
    resp = _get(client, '/r6/fhir/Observation/$stats',
                _private_tenant_headers(token_tenant), proxy)
    assert resp.status_code == 401
    assert seen == []


def test_local_mode_is_unchanged(client, tenant_headers):
    with patch('r6.routes.get_proxy_for_request', return_value=None):
        lastn = client.get('/r6/fhir/Observation/$lastn', headers=tenant_headers)
        stats = client.get('/r6/fhir/Observation/$stats', headers=tenant_headers)
    assert lastn.get_json()['total'] == 0
    assert _params(stats.get_json())['count'] == 0
