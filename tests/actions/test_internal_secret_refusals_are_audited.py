"""A call refused for lacking the internal secret leaves one AuditEvent (#1131).

Five routes take the server-to-server secret and nothing else: the two
contact writes, the facts write and read, and the approval-credential mint.
A tenant token sent to one of them is an event an operator wants to see, so
the refusal writes a row through the kernel's bounded refusal audit
(`r6.access.audit_refusal`).

The secret is checked before any credential is proved, so the row is
written for an unauthenticated caller. Two things keep that safe, and each
has a test here: the per-client budget caps the rows whatever tenant ids
the caller names, and a tenant id that fails the format gets no row at all.

The row carries a fixed detail and nothing from the request: no body
value, no path id, no token and no agent header.

MUTATIONS (commit first; PYTHONDONTWRITEBYTECODE=1; purge __pycache__):
  delete the audit_refusal call in internal_only_preamble
                                  -> ..._leaves_one_audit_event (4 rows)
  delete the audit_refusal call in the mint
                                  -> ..._leaves_one_audit_event (mint row)
  put request.path in the refusal detail
                                  -> ..._leaves_one_audit_event
  forward X-Agent-Id as the row's agent_id
                                  -> ..._leaves_one_audit_event
  skip the allowance check in _bounded_refusal_audit
                                  -> ..._caps_the_rows_for_any_tenant_named
  key the budget by tenant as well as client
                                  -> ..._caps_the_rows_for_any_tenant_named
  give secret refusals their own budget key
                                  -> ..._share_one_budget
  drop the Tenant type check in audit_refusal
                                  -> ..._takes_a_validated_tenant_only
"""

import pytest

from models import db
from r6 import access
from r6.access import Tenant, TenantSource, audit_refusal
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token

SECRET = 'refusal-secret-not-real'
TENANT = 'refusal-tenant-a'
TOKEN = generate_step_up_token(TENANT)
AGENT = 'agent-sentinel-77'
# Request values a refusal row must not carry. Synthetic.
SENTINELS = ('Sentinel Refusal Pharmacy', '+14125550163', 'c_sentinel9081',
             'act_sentinel4417', 'SENTINEL-MEMBER-3', TOKEN, AGENT)
BODY = {'label': SENTINELS[0], 'phone_e164': SENTINELS[1],
        'callee_kind': 'pharmacy', 'tz': 'America/New_York',
        'business_line': True, 'attested': True,
        'facts': {'member_id': SENTINELS[4]}}

ROUTES = [
    ('post', '/r6/actions/contacts', 'create',
     'contact write refused; reason=no-secret'),
    ('put', '/r6/actions/contacts/c_sentinel9081', 'update',
     'contact write refused; reason=no-secret'),
    ('put', '/r6/actions/facts', 'update',
     'facts write refused; reason=no-secret'),
    ('get', '/r6/actions/facts', 'read',
     'facts read refused; reason=no-secret'),
    ('post', '/r6/actions/act_sentinel4417/approval-token', 'create',
     'approval credential refused; reason=no-secret'),
]


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)


def _rows():
    db.session.expire_all()
    return AuditEventRecord.query.all()


def _refuse(client, method, path, tenant=TENANT, **kwargs):
    headers = {'X-Tenant-Id': tenant, 'X-Step-Up-Token': TOKEN,
               'Authorization': 'Bearer ' + TOKEN, 'X-Agent-Id': AGENT}
    kwargs.setdefault('json', None if method == 'get' else BODY)
    return getattr(client, method)(path, headers=headers, **kwargs)


@pytest.mark.parametrize('method,path,event_type,detail', ROUTES,
                         ids=[r[0] + ' ' + r[1] for r in ROUTES])
def test_a_refused_call_leaves_one_audit_event(app, client, method, path,
                                               event_type, detail):
    """Condition (e) of standard 4's exception names this test: it fails
    when a call refused for lacking the internal secret leaves no
    AuditEvent."""
    before = {r.id for r in _rows()}
    resp = _refuse(client, method, path)
    assert resp.status_code == 403
    assert resp.get_json() == {'error': 'Forbidden'}
    new = [r for r in _rows() if r.id not in before]
    assert len(new) == 1, [r.detail for r in new]
    row = new[0]
    assert (row.tenant_id, row.event_type, row.outcome, row.detail) == (
        TENANT, event_type, 'failure', detail)
    assert row.resource_id is None
    stored = ' '.join(str(value) for value in vars(row).values())
    assert not [s for s in SENTINELS if s in stored]


def test_the_budget_caps_the_rows_for_any_tenant_named(app, client,
                                                       monkeypatch):
    """One client naming a new tenant on every call still spends one
    budget: three refusal rows and the one budget row, then nothing. The
    refusal answers the same throughout. Another client has its own."""
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    before = {r.id for r in _rows()}
    bodies = set()
    for n in range(6):
        resp = _refuse(client, 'put', '/r6/actions/facts',
                       tenant='refusal-named-%d' % n)
        assert resp.status_code == 403
        bodies.add(resp.get_data())
    assert len(bodies) == 1, 'the refusal changed once the budget ran out'
    details = sorted(r.detail for r in _rows() if r.id not in before)
    assert details == sorted(['facts write refused; reason=no-secret'] * 3
                             + [access._BUDGET_DETAIL]), details

    other = _refuse(client, 'put', '/r6/actions/facts',
                    environ_base={'REMOTE_ADDR': '203.0.113.9'})
    assert other.status_code == 403
    assert len([r for r in _rows() if r.id not in before]) == 5


def test_secret_and_step_up_refusals_share_one_budget(app, client,
                                                      monkeypatch):
    """Two kinds of refusal do not buy a client two budgets."""
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    before = {r.id for r in _rows()}
    for _ in range(2):
        assert client.post('/r6/fhir/$share-bundle', json={},
                           headers={'X-Tenant-Id': TENANT}).status_code == 401
    for _ in range(4):
        assert _refuse(client, 'get', '/r6/actions/facts').status_code == 403
    new = [r for r in _rows() if r.id not in before]
    assert len(new) == 4, sorted(r.detail for r in new)
    assert sum(r.detail == access._BUDGET_DETAIL for r in new) == 1


@pytest.mark.parametrize('tenant,status', [('', 400), ('bad tenant!', 400)])
def test_a_malformed_or_absent_tenant_gets_no_row(app, client, tenant,
                                                  status):
    """No validated tenant exists to attribute a row to, and recording the
    header would store untrusted input as identity."""
    before = {r.id for r in _rows()}
    for method, path, _event, _detail in ROUTES:
        assert _refuse(client, method, path,
                       tenant=tenant).status_code == status
    assert [r for r in _rows() if r.id not in before] == []


def test_audit_refusal_takes_a_validated_tenant_only(app):
    """A bare string could be any header value; only a Tenant proves the
    format, so only a Tenant gets a row."""
    with app.test_request_context('/probe', method='POST'):
        with pytest.raises(TypeError):
            audit_refusal(tenant=TENANT, detail='probe refused')
        audit_refusal(tenant=Tenant(id=TENANT, source=TenantSource.HEADER),
                      detail='probe refused')
    assert [r.detail for r in _rows()] == ['probe refused']
