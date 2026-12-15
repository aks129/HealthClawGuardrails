"""The kernel audits every refusal it renders, exactly once (#648).

Before this, `require_grant` raised StepUpDenied, `_render_step_up_denied`
turned it into an OperationOutcome, and nothing recorded that a write was
refused: a credential probe against any migrated site left no trace. The one
direct site that did audit its refusal ($ingest-context, pinned by
tests/test_ingest_auth.py) could not migrate without losing that row. Now the
renderer writes it, so the migration is a move (#648 PR 2).

THE PROPERTY, row by row over every require_grant site: a refused request
answers the status and body it answered before, and leaves exactly one new
AuditEvent — outcome 'failure', the tenant require_grant was handed, and a
detail line with no token, no path, and no header in it.

What this does NOT cover is a named list, `r6.access._UNAUDITED_REFUSALS`,
pinned below, so "every refusal is audited" cannot be read wider than it is.

MUTATIONS (commit first; PYTHONDONTWRITEBYTECODE=1; purge __pycache__):
  delete the `_audit_refusal(exc)` call      -> the census rows go red
  call `_audit_refusal(exc)` twice           -> the census rows go red (== 1)
  drop the leading rollback                  -> the staged-row test goes red
  widen the storage catch and drop the log   -> the storage tests go red
"""

import json
import logging
import re

import pytest
from sqlalchemy.exc import OperationalError

from models import db
from r6 import access
from r6.access import (Scope, StepUpDenied, TenantSource, audit,
                       decide_grant, has_grant, require_grant,
                       tenant_from_request)
from r6.models import AuditEventRecord
from tests.test_step_up_refuses_a_non_ascii_token import (
    ROWS, _SCAN_FLOOR, _call, _require_grant_sites)

_ABSENT_BODY = {'resourceType': 'OperationOutcome', 'issue': [
    {'severity': 'error', 'code': 'security',
     'diagnostics': 'Step-up token required'}]}
_REJECTED_BODY = {'resourceType': 'OperationOutcome', 'issue': [
    {'severity': 'error', 'code': 'security',
     'diagnostics': 'Invalid token signature'}]}

_DETAIL = re.compile(
    r'step-up refused \((absent|rejected)\) at [A-Za-z0-9_.]+: '
    r'(Step-up token required|Invalid token signature)')

_EVENT_TYPE = {'GET': 'read', 'POST': 'create', 'PUT': 'update'}


def _rows():
    db.session.expire_all()
    return AuditEventRecord.query.order_by(AuditEventRecord.recorded).all()


def _new_rows(before_ids):
    return [r for r in _rows() if r.id not in before_ids]


# ---------------------------------------------------------------------------
# The census: every require_grant site, both refusal kinds
# ---------------------------------------------------------------------------

def test_the_census_covers_every_require_grant_site():
    """The rows are the other census's rows, so a new gate without a row goes
    red there AND here — one list of surfaces, not two that can drift."""
    sites, scanned = _require_grant_sites()
    assert scanned >= _SCAN_FLOOR
    assert sites == {row.site for row in ROWS}


@pytest.mark.extension
@pytest.mark.parametrize('kind', ['absent', 'rejected'])
@pytest.mark.parametrize('row', ROWS, ids=lambda r: r.id)
def test_a_rendered_refusal_is_audited_exactly_once(
        client, tenant_id, step_up_token, row, kind, monkeypatch):
    """MUTATION: delete `_audit_refusal(exc)` -> 0 rows; call it twice -> 2."""
    row.apply_env(monkeypatch)
    if row.seed is not None:
        row.seed(client, tenant_id, step_up_token)
    before = {r.id for r in _rows()}

    token = '' if kind == 'absent' else step_up_token + 'x'
    resp = _call(client, row, tenant_id, token)

    # Unchanged answer: the status this site answered before, and the exact
    # wording — the kernel's, or the site's own sentence where it passes one.
    # A row refused earlier for another reason fails here rather than passing
    # on some other audit row.
    assert resp.status_code == row.status, resp.get_data(as_text=True)
    if row.denied_message is not None:
        expected = {'resourceType': 'OperationOutcome', 'issue': [
            {'severity': 'error', 'code': 'security',
             'diagnostics': row.denied_message}]}
    else:
        expected = _ABSENT_BODY if kind == 'absent' else _REJECTED_BODY
    assert resp.get_json() == expected

    new = _new_rows(before)
    assert len(new) == 1, (
        f'{row.id}: a {kind} refusal left {len(new)} audit rows, not 1: '
        f'{[(r.event_type, r.detail) for r in new]}')
    event = new[0]
    assert event.outcome == 'failure'
    assert event.tenant_id == tenant_id
    assert event.event_type == _EVENT_TYPE[row.method]
    assert _DETAIL.fullmatch(event.detail or ''), event.detail
    assert f'({kind})' in event.detail

    # PHI-free and credential-free: nothing the caller sent is stored but the
    # tenant id in its own column.
    stored = ' '.join(str(v) for v in (
        event.event_type, event.resource_type, event.resource_id,
        event.context_id, event.agent_id, event.detail))
    if token:
        assert step_up_token not in stored
    for segment in row.path.split('/'):
        if segment.startswith('no-such-'):
            assert segment not in stored, 'the path id reached the audit row'


# ---------------------------------------------------------------------------
# Rollback first: the refusal row is the only thing the commit carries
# ---------------------------------------------------------------------------

def test_work_staged_before_the_gate_is_not_committed_by_the_audit(
        app, tenant_id):
    """The audit commits. Without the rollback before it, whatever the
    handler staged before its gate would commit too, behind a 401.

    MUTATION: drop the leading `db.session.rollback()` -> the staged row
    survives.
    """
    @app.route('/kernel/stage-then-refuse', methods=['POST'])
    def stage_then_refuse():
        tenant = tenant_from_request(sources=(TenantSource.HEADER,))
        audit(tenant=tenant, event_type='create',
              detail='staged by the handler before its gate')
        require_grant(scope=Scope.WRITE, tenant=tenant)
        return 'unreachable', 201

    before = {r.id for r in _rows()}
    resp = app.test_client().post('/kernel/stage-then-refuse',
                                  headers={'X-Tenant-Id': tenant_id})
    assert resp.status_code == 401
    new = _new_rows(before)
    assert [r.detail for r in new] == [
        'step-up refused (absent) at stage_then_refuse: '
        'Step-up token required']


# ---------------------------------------------------------------------------
# denied_message: a site's own sentence on the wire, the reason in the row
# ---------------------------------------------------------------------------

def test_a_denied_message_replaces_the_body_only(app, tenant_id,
                                                 step_up_token):
    """A site that passes denied_message shows that sentence for both
    refusal kinds, at the status its parameters name. The audit row still
    records the classified reason, so the row says why and the wire does not.
    Every other site is the census above, which pins the default wording.

    MUTATION: render `exc.reason` unconditionally -> the bodies go red;
    audit `denied_message` instead of the reason -> the details go red.
    """
    @app.route('/kernel/own-sentence', methods=['POST'])
    def own_sentence():
        tenant = tenant_from_request(sources=(TenantSource.HEADER,))
        require_grant(scope=Scope.WRITE, tenant=tenant, rejected_status=403,
                      denied_message='This site says its own sentence')
        return 'unreachable', 201

    before = {r.id for r in _rows()}
    client = app.test_client()
    absent = client.post('/kernel/own-sentence',
                         headers={'X-Tenant-Id': tenant_id})
    rejected = client.post('/kernel/own-sentence',
                           headers={'X-Tenant-Id': tenant_id,
                                    'X-Step-Up-Token': step_up_token + 'x'})

    body = {'resourceType': 'OperationOutcome', 'issue': [
        {'severity': 'error', 'code': 'security',
         'diagnostics': 'This site says its own sentence'}]}
    assert (absent.status_code, absent.get_json()) == (401, body)
    assert (rejected.status_code, rejected.get_json()) == (403, body)
    assert sorted(r.detail for r in _new_rows(before)) == [
        'step-up refused (absent) at own_sentence: Step-up token required',
        'step-up refused (rejected) at own_sentence: Invalid token signature',
    ]


# ---------------------------------------------------------------------------
# The bound: an anonymous flood cannot become unbounded storage
# ---------------------------------------------------------------------------

def test_refusal_audits_are_bounded_per_client(app, client, tenant_id,
                                                monkeypatch):
    """Past the budget the refusal still answers, byte for byte; one row
    says the budget was reached, and the rest are not stored. Another client
    has its own budget.

    MUTATION: skip the allowance check -> 6 refusal rows, no budget row.
    """
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    before = {r.id for r in _rows()}

    bodies = set()
    for _ in range(6):
        resp = client.post('/r6/fhir/$share-bundle', json={},
                           headers={'X-Tenant-Id': tenant_id})
        assert resp.status_code == 401
        bodies.add(resp.get_data())
    assert len(bodies) == 1, 'the refusal changed once the budget ran out'

    new = _new_rows(before)
    # Counted, not ordered: two rows can share a `recorded` timestamp.
    details = sorted(r.detail for r in new)
    assert details == sorted(
        ['step-up refused (absent) at r6.share_bundle: '
         'Step-up token required'] * 3 + [access._BUDGET_DETAIL]), details
    assert all(r.tenant_id == tenant_id and r.outcome == 'failure'
               for r in new)

    other = client.post('/r6/fhir/$share-bundle', json={},
                        headers={'X-Tenant-Id': tenant_id},
                        environ_base={'REMOTE_ADDR': '203.0.113.9'})
    assert other.status_code == 401
    assert len(_new_rows(before)) == 5, 'one client spent another\'s budget'


def test_an_unattributed_refusal_has_no_tenant_and_shares_the_budget(
        app, tenant_id, monkeypatch):
    """audit_unattributed_refusal writes a failure row with no tenant and
    the caller's fixed detail, under the same per-client budget as every
    other refusal: a step-up refusal and an unattributed one spend it
    together.

    MUTATION: give it a budget key of its own -> 4 refusal rows, no budget
    row.
    """
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    before = {r.id for r in _rows()}
    ip = {'REMOTE_ADDR': '198.51.100.23'}
    with app.test_request_context('/hook', method='POST', environ_base=ip):
        access.audit_unattributed_refusal(detail='hook refused: fixed')
        access.audit_unattributed_refusal(detail='hook refused: fixed')
    with app.test_client() as client:
        client.post('/r6/fhir/$share-bundle', json={},
                    headers={'X-Tenant-Id': tenant_id}, environ_base=ip)
    with app.test_request_context('/hook', method='POST', environ_base=ip):
        access.audit_unattributed_refusal(detail='hook refused: fixed')
        access.audit_unattributed_refusal(detail='hook refused: fixed')

    new = _new_rows(before)
    unattributed = [r for r in new if r.tenant_id is None]
    assert sorted(r.detail for r in new) == sorted(
        ['hook refused: fixed'] * 2
        + ['step-up refused (absent) at r6.share_bundle: '
           'Step-up token required', access._BUDGET_DETAIL]), [
        r.detail for r in new]
    assert all(r.outcome == 'failure' and r.event_type == 'create'
               for r in new)
    assert [r.detail for r in unattributed] == ['hook refused: fixed'] * 2 \
        + [access._BUDGET_DETAIL]


def test_an_unattributed_row_is_returned_to_no_tenant(
        app, client, tenant_id, tenant_headers, other_tenant_headers):
    """A refusal row with no tenant is in neither tenant's audit search nor
    export. A row of the tenant's own, written beside it, is, so the ids
    are in the bodies and their absence means something.

    MUTATION: let the search, or the export, also return rows with no
    tenant -> red.
    """
    with app.test_request_context('/hook', method='POST'):
        access.audit_unattributed_refusal(detail='hook refused: fixed')
        audit(tenant=tenant_id, event_type='read', detail='tenant row')
        db.session.commit()
    stray = AuditEventRecord.query.filter_by(tenant_id=None).one().id
    own = AuditEventRecord.query.filter_by(detail='tenant row').one().id

    for headers in (tenant_headers, other_tenant_headers):
        for path in ('/r6/fhir/AuditEvent?_count=200',
                     '/r6/fhir/AuditEvent/$export'):
            resp = client.get(path, headers=headers)
            assert resp.status_code == 200, (path, resp.status_code)
            body = resp.get_data(as_text=True)
            assert stray not in body, path
            if headers is tenant_headers:
                assert own in body, path


# ---------------------------------------------------------------------------
# A limiter outage is not an exhausted budget: the refusal is still audited
# ---------------------------------------------------------------------------

class _RedisDown:
    def eval(self, *_args):
        raise ConnectionError('redis://secret-host:6379 refused')


class _RedisCounter:
    """INCR with a fixed TTL: enough of the Lua script to spend a budget."""

    def __init__(self):
        self.counts = {}

    def eval(self, _script, _nkeys, key, _window):
        self.counts[key] = self.counts.get(key, 0) + 1
        return [self.counts[key], 60]


def _production_redis(app, monkeypatch, fake):
    """Redis configured, production semantics, and a route the request
    limiter does not mount — so the only limiter call is the audit budget's.
    """
    from r6 import rate_limit
    monkeypatch.setenv('REDIS_URL', 'redis://example.invalid/0')
    monkeypatch.setattr(rate_limit, '_redis_client', fake, raising=False)
    monkeypatch.setattr(rate_limit, '_is_production', lambda: True)

    @app.route('/kernel/refuse', methods=['POST'])
    def refuse():
        tenant = tenant_from_request(sources=(TenantSource.HEADER,))
        require_grant(scope=Scope.WRITE, tenant=tenant)
        return 'unreachable', 201

    return app.test_client()


def test_a_limiter_outage_still_audits_the_refusal(app, tenant_id,
                                                   step_up_token,
                                                   monkeypatch, caplog):
    """Before, check_rate_limit answered a production Redis outage as "over
    budget", so while Redis was down no refusal was audited at all.

    MUTATION: answer RateLimitUnavailable with None (not audited) -> 0 rows.
    """
    client = _production_redis(app, monkeypatch, _RedisDown())
    before = {r.id for r in _rows()}

    with caplog.at_level(logging.DEBUG):
        resp = client.post('/kernel/refuse',
                           headers={'X-Tenant-Id': tenant_id,
                                    'X-Step-Up-Token': step_up_token + 'x'})

    assert resp.status_code == 401
    assert resp.get_json() == _REJECTED_BODY
    new = _new_rows(before)
    assert [(r.tenant_id, r.outcome, r.event_type, r.detail) for r in new] == [
        (tenant_id, 'failure', 'create',
         'step-up refused (rejected) at refuse: Invalid token signature')]

    # Logged once per occurrence, by type name: no host, no token.
    outage = [r.getMessage() for r in caplog.records
              if 'unavailable' in r.getMessage()
              or 'Redis' in r.getMessage()]
    assert outage == ['step-up refusal audit budget kept in process: limiter '
                      'store unavailable (ConnectionError)'], outage
    assert 'secret-host' not in caplog.text
    assert step_up_token not in caplog.text


def test_a_limiter_outage_keeps_the_budget_in_process(app, tenant_id,
                                                      monkeypatch, caplog):
    """Failing open must not mean unbounded: during the outage the same
    per-client budget is kept in process memory — refusal rows up to it, the
    one budget row, then nothing — and each refusal still answers.

    MUTATION: drop the in-process fallback (treat the outage as allowed)
    -> 6 refusal rows, no budget row.
    """
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    client = _production_redis(app, monkeypatch, _RedisDown())
    before = {r.id for r in _rows()}

    with caplog.at_level(logging.WARNING, logger='r6.access'):
        for _ in range(6):
            resp = client.post('/kernel/refuse',
                               headers={'X-Tenant-Id': tenant_id})
            assert resp.status_code == 401
            assert resp.get_json() == _ABSENT_BODY

    details = sorted(r.detail for r in _new_rows(before))
    assert details == sorted(
        ['step-up refused (absent) at refuse: Step-up token required'] * 3
        + [access._BUDGET_DETAIL]), details
    outage = [r for r in caplog.records if 'kept in process' in r.getMessage()]
    assert len(outage) == 6, 'the outage is logged once per occurrence'


def test_over_budget_is_still_capped_with_redis_in_production(
        app, tenant_id, monkeypatch):
    """Telling the two apart must not open the budget: a healthy Redis that
    says "over" still stops the rows.

    MUTATION: treat None (over budget) like 'unavailable' -> 6 refusal rows.
    """
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    client = _production_redis(app, monkeypatch, _RedisCounter())
    before = {r.id for r in _rows()}

    for _ in range(6):
        resp = client.post('/kernel/refuse',
                           headers={'X-Tenant-Id': tenant_id})
        assert resp.status_code == 401
        assert resp.get_json() == _ABSENT_BODY

    details = sorted(r.detail for r in _new_rows(before))
    assert details == sorted(
        ['step-up refused (absent) at refuse: Step-up token required'] * 3
        + [access._BUDGET_DETAIL]), details


# ---------------------------------------------------------------------------
# Audit storage failure: the refusal still answers, nothing leaks
# ---------------------------------------------------------------------------

def _storage_down(*_args, **_kwargs):
    raise OperationalError('INSERT INTO audit_events', {},
                           Exception('driver text that must not leak'))


def _assert_refusal_survives(client, tenant_id, step_up_token, caplog):
    before = {r.id for r in _rows()}
    healthy_body = json.dumps(_REJECTED_BODY)
    with caplog.at_level(logging.ERROR, logger='r6.access'):
        resp = client.post('/r6/fhir/$share-bundle', json={},
                           headers={'X-Tenant-Id': tenant_id,
                                    'X-Step-Up-Token': step_up_token + 'x'})
    assert resp.status_code == 401
    assert resp.get_json() == json.loads(healthy_body)
    assert 'driver text' not in resp.get_data(as_text=True)
    assert _new_rows(before) == []
    logged = caplog.text
    assert 'step-up refusal audit write failed: OperationalError' in logged
    assert 'driver text' not in logged
    assert step_up_token not in logged


def test_a_failed_audit_insert_still_answers_the_refusal(
        client, tenant_id, step_up_token, caplog, monkeypatch):
    """Fail closed means the refusal, not a 500: a refusal withholds
    everything already, and a 500 would tell a prober the store is down.

    MUTATION: re-raise in the storage except -> OperationalError escapes.
    """
    from r6 import audit as audit_mod
    monkeypatch.setattr(audit_mod, 'add_audit_event', _storage_down)
    _assert_refusal_survives(client, tenant_id, step_up_token, caplog)


def test_a_failed_audit_commit_leaves_no_row_and_answers_the_refusal(
        client, tenant_id, step_up_token, caplog, monkeypatch):
    """The row flushed, then the commit failed: it must be rolled back, not
    left pending (install_audit_assertions would fail the request)."""
    monkeypatch.setattr(db.session, 'commit', _storage_down)
    _assert_refusal_survives(client, tenant_id, step_up_token, caplog)


# ---------------------------------------------------------------------------
# The exclusions are named, and each one that can be driven writes nothing
# ---------------------------------------------------------------------------

def test_the_exclusions_are_a_decision():
    """Adding an exclusion is a two-file change a reviewer sees."""
    assert set(access._UNAUDITED_REFUSALS) == {
        'has_grant',
        'decide_grant',
        'unchecked StepUpDenied',
        'validator exception',
        'TenantRejected',
        'direct validate_step_up_token sites',
        'over the refusal-audit budget',
        'audit storage failure',
    }
    assert all(reason.strip() for reason in access._UNAUDITED_REFUSALS.values())


def test_a_has_grant_or_decide_grant_refusal_writes_no_row(
        app, tenant_id, step_up_token):
    """The caller renders these, so the kernel records nothing — the rate
    limiter asks has_grant on every request."""
    before = {r.id for r in _rows()}
    headers = {'X-Tenant-Id': tenant_id,
               'X-Step-Up-Token': step_up_token + 'x'}
    with app.test_request_context('/probe', method='POST', headers=headers):
        tenant = tenant_from_request(sources=(TenantSource.HEADER,))
        assert has_grant(scope=Scope.WRITE, tenant=tenant) is None
        assert not decide_grant(scope=Scope.WRITE, tenant=tenant).granted
    assert _new_rows(before) == []


def test_a_tenant_rejection_writes_no_row(app):
    """No validated tenant exists to attribute a row to."""
    @app.route('/kernel/no-tenant', methods=['POST'])
    def no_tenant():
        tenant_from_request(sources=(TenantSource.HEADER,))
        raise AssertionError('unreachable')

    before = {r.id for r in _rows()}
    client = app.test_client()
    assert client.post('/kernel/no-tenant').status_code == 400
    assert client.post('/kernel/no-tenant',
                       headers={'X-Tenant-Id': 'bad tenant!'}).status_code == 400
    assert _new_rows(before) == []


def test_an_unchecked_denial_is_a_500_and_writes_no_row(app, tenant_id):
    app.config['PROPAGATE_EXCEPTIONS'] = False

    @app.route('/kernel/stray-denial')
    def stray_denial():
        raise StepUpDenied('raised by a helper', http_status=401,
                           tenant_id=tenant_id)

    before = {r.id for r in _rows()}
    assert app.test_client().get('/kernel/stray-denial').status_code == 500
    assert _new_rows(before) == []

