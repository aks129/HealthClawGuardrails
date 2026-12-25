"""The signed voice webhook.

Every webhook is signed by the fake adapter, in either of its two shapes.

The mutations each test catches are the table in the description of #1249,
which added this file. They are not listed again here, so there is one list.

MUTATION, added by #1252, each run against the committed tree, then a
test that fails under it:
  route: id charset unchecked
      -> test_an_action_id_longer_than_its_column_is_unbound
  route: id charset allows anything
      -> test_an_action_id_no_database_reads_is_unbound
  route: ref comparison removed
      -> test_a_ref_that_is_not_the_stored_one_changes_nothing
  route: id cap raised past the column
      -> test_an_action_id_longer_than_its_column_is_unbound
  route: an unbound report counted as bound
      -> test_a_report_the_route_will_not_bind_releases_nothing
  route: a ref not yet stored counted as bound
      -> test_a_report_the_route_will_not_bind_releases_nothing
  route: another call's ref counted as bound
      -> test_a_report_the_route_will_not_bind_releases_nothing
  route: releases on a non-terminal report
      -> test_a_non_terminal_report_releases_nothing
"""
import dataclasses
import json
import time
from datetime import timedelta

import pytest
from flask import request as flask_request

from models import db
from r6.actions import call_routes, voice
from r6.actions.call_records import CallRecord
from r6.actions.events import ActionEvent
from r6.actions.models import ProposedAction
from r6.actions.voice.fake import FakeVoiceProvider
from r6.models import AuditEventRecord
from tests.actions.test_delegated_call_rail import (SENTINEL, TENANT,
                                                    _assert_call_text_stored,
                                                    _close_tenant, _row)

URL = '/r6/actions/voice-callback/fake'
MODES = ['timestamped-hmac', 'shared-secret']


def _provider(monkeypatch, mode='timestamped-hmac'):
    provider = FakeVoiceProvider(signature_mode=mode)
    monkeypatch.setenv('VOICE_PROVIDER', 'fake')
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    monkeypatch.setitem(voice.ADAPTERS, 'fake', lambda: provider)
    return provider


@pytest.fixture
def fake(monkeypatch):
    """`released` holds (release_ref, call records stored by then), so a
    test sees both what was released and when."""
    provider = _provider(monkeypatch)
    monkeypatch.setattr(provider, 'release', lambda ref: provider.released
                        .append((ref, CallRecord.query.count())))
    return provider


def _body(action_id, ref='fake_ref_1', terminal=True, disposition='human',
          tenant=TENANT, release_ref='script_1'):
    """Indented, so its bytes are not what json.dumps of the parsed body
    would give back: verification must run over what was received."""
    return json.dumps({
        'provider_ref': ref, 'action_id': action_id, 'terminal': terminal,
        'tenant_id': tenant,
        'release_ref': release_ref,
        'disposition': disposition,
        'turns': [['agent', 'Hi, this is an AI assistant. Open at 3pm?'],
                  ['callee', 'Yes, we are open today. ' + SENTINEL]],
        'extracted': {'answer_given': True, 'answer_given_quote': 'yes',
                      'notes': SENTINEL},
    }, indent=1).encode()


def _post(client, provider, raw, headers=None):
    headers = provider.sign(raw) if headers is None else headers
    return client.post(URL, data=raw, headers=dict(
        headers, **{'Content-Type': 'application/json'}))


def _unchanged(action_id):
    db.session.expire_all()
    assert db.session.get(ProposedAction, action_id).status == 'executing'
    assert CallRecord.query.count() == 0
    assert ActionEvent.query.filter_by(action_id=action_id).count() == 0


def _details():
    return [a.detail or '' for a in AuditEventRecord.query.all()]


# --- verification ----------------------------------------------------------

@pytest.mark.parametrize('mode', MODES)
def test_bad_signature_is_refused_with_no_body_in_audit(client, monkeypatch,
                                                        mode):
    provider = _provider(monkeypatch, mode)
    parsed = []
    real_parse = provider.parse_event
    monkeypatch.setattr(provider, 'parse_event',
                        lambda raw: parsed.append(raw) or real_parse(raw))
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id)
    forged = dict(provider.sign(raw), **{'x-fake-signature': '0' * 64})
    resp = _post(client, provider, raw, headers=forged)
    assert resp.status_code == 401
    assert parsed == []          # nothing read the body it could not trust
    _unchanged(action_id)
    details = _details()
    assert any(d.startswith('voice webhook rejected: bad signature')
               for d in details)
    assert not any(SENTINEL in d or action_id in d for d in details)


def test_stale_timestamp_is_refused(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id)
    resp = _post(client, fake, raw,
                 headers=fake.sign(raw, timestamp=int(time.time()) - 301))
    assert resp.status_code == 401
    _unchanged(action_id)


def test_an_oversized_timestamp_is_refused(client, fake):
    """Correctly signed, so only the length can refuse it. Without the
    bound, the subtraction raises before anything is audited."""
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id)
    resp = _post(client, fake, raw, headers=fake.sign(raw, '9' * 400))
    assert resp.status_code == 401
    assert [d for d in _details() if d.startswith('voice webhook')] == [
        'voice webhook rejected: bad signature']
    _unchanged(action_id)


@pytest.mark.parametrize('mode', MODES)
def test_signature_is_checked_over_the_bytes_received(client, monkeypatch,
                                                      mode):
    provider = _provider(monkeypatch, mode)
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, provider, _body(action_id))
    assert resp.status_code == 200
    row = db.session.get(ProposedAction, action_id)
    assert row.status == 'needs_review'
    assert row.outcome_summary == json.dumps({'code': 'call_ended:human'})


def test_a_hook_that_consumes_the_stream_fails_verification(app, client,
                                                            fake, monkeypatch):
    """If anything above the handler ever reads the stream, the webhook
    must refuse rather than verify or parse what is left: the adapter is
    handed the empty remainder, and the refusal is the signature's."""
    seen = []
    real_verify = fake.verify_webhook
    monkeypatch.setattr(fake, 'verify_webhook', lambda headers, raw: (
        seen.append(raw) or real_verify(headers, raw)))

    def consume():
        flask_request.stream.read()
    hooks = app.before_request_funcs.setdefault(None, [])
    hooks.insert(0, consume)
    try:
        action_id = _row(age=timedelta(minutes=1))
        resp = _post(client, fake, _body(action_id))
    finally:
        hooks.remove(consume)
    assert resp.status_code == 401
    assert seen == [b'']
    assert any(d.startswith('voice webhook rejected: bad signature')
               for d in _details())
    _unchanged(action_id)


def test_unset_signing_secret_fails_closed(client, fake, monkeypatch):
    monkeypatch.setenv(fake.signing_secret_env, '')
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id)
    resp = _post(client, fake, raw)   # signed with the empty secret
    assert resp.status_code == 401
    _unchanged(action_id)


def test_a_fake_webhook_is_refused_in_production(client, fake, monkeypatch):
    """VOICE_PROVIDER=fake with a secret set in production: the rail places
    no fake call there, so no fake report may move an action."""
    monkeypatch.setenv('FLASK_ENV', 'production')
    action_id = _row(age=timedelta(minutes=1))
    assert _post(client, fake, _body(action_id)).status_code == 401
    _unchanged(action_id)


def test_secret_in_the_query_string_is_not_a_signature(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    resp = client.post(URL + '?secret=fake-signing-secret',
                       data=_body(action_id),
                       headers={'Content-Type': 'application/json'})
    assert resp.status_code == 401
    _unchanged(action_id)


def test_adapter_bug_is_not_a_client_error(client, fake, monkeypatch):
    """parse_event raises ValueError for a malformed body. Anything else
    is a bug in the adapter, and is not reported as the provider's."""
    def broken(raw):
        raise AttributeError('adapter bug')
    monkeypatch.setattr(fake, 'parse_event', broken)
    action_id = _row(age=timedelta(minutes=1))
    with pytest.raises(AttributeError):
        _post(client, fake, _body(action_id))


@pytest.mark.parametrize('raw', [
    b'[1, 2]',
    b'{"turns": 5}',
    b'{"started_at": 5}',
    # An offset that puts the time before year 1.
    b'{"started_at": "0001-01-01T00:00:00+05:00"}',
])
def test_signed_but_malformed_body_is_a_client_error(client, fake, raw):
    resp = _post(client, fake, raw)
    assert resp.status_code == 400
    assert [d for d in _details() if d.startswith('voice webhook')] == [
        'voice webhook rejected: malformed body']


def test_provider_other_than_the_configured_one_is_unknown(client, fake,
                                                           monkeypatch):
    raw = _body('x')
    resp = client.post('/r6/actions/voice-callback/other', data=raw,
                       headers=fake.sign(raw))
    assert resp.status_code == 404
    refused = 'voice webhook rejected: unknown provider'
    assert _details().count(refused) == 1   # the path is not in the detail
    monkeypatch.delenv('VOICE_PROVIDER')
    assert _post(client, fake, raw).status_code == 404
    assert _details().count(refused) == 2


# --- binding ---------------------------------------------------------------

def test_a_ref_that_is_not_the_stored_one_changes_nothing(client, fake):
    """The signed action id names a real action, but the provider's ref is
    another call's. Nothing changes on either action."""
    action_id = _row(age=timedelta(minutes=1))
    other_id = _row(age=timedelta(minutes=1), ref='fake_ref_2')
    resp = _post(client, fake, _body(other_id, ref='fake_ref_1'))
    assert resp.status_code == 404
    assert [d for d in _details() if d.startswith('voice webhook')] == [
        'voice webhook rejected: unbound']
    _unchanged(action_id)
    _unchanged(other_id)


def test_an_action_of_another_kind_changes_nothing(client, fake):
    """A text with the same ref, id and tenant as the signed event: only
    its kind is wrong, so the kind filter is what refuses it."""
    action = ProposedAction(tenant_id=TENANT, kind='sms', payload={})
    db.session.add(action)
    db.session.commit()
    ProposedAction.query.filter_by(id=action.id).update(
        {'status': 'executing', 'external_ref': 'fake_ref_1'},
        synchronize_session=False)
    db.session.commit()
    resp = _post(client, fake, _body(action.id))
    assert resp.status_code == 404
    assert _details().count('voice webhook rejected: unbound') == 1
    _unchanged(action.id)


def test_empty_external_ref_changes_nothing(client, fake):
    """The ref is not stored yet: the provider is told to retry."""
    action_id = _row(age=timedelta(minutes=1), ref='')
    resp = _post(client, fake, _body(action_id, ref='fake_ref_1'))
    assert resp.status_code == 409
    _unchanged(action_id)
    # A provider retrying forever leaves a trace on the action.
    deferred = AuditEventRecord.query.filter_by(
        detail='voice webhook deferred: ref not stored').all()
    assert [(a.tenant_id, a.resource_id) for a in deferred] == [
        (TENANT, action_id)]


def test_empty_provider_ref_changes_nothing(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, ref=''))
    assert resp.status_code == 404
    _unchanged(action_id)


def test_non_terminal_event_is_acknowledged_and_ignored(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, terminal=False))
    assert resp.status_code == 200
    _unchanged(action_id)


def _after_the_record(monkeypatch, change):
    """Run `change` once the record is stored, before the UPDATE."""
    real = call_routes.record_terminal_event

    def wrapped(*args):
        result = real(*args)
        change()
        db.session.commit()
        return result
    monkeypatch.setattr(call_routes, 'record_terminal_event', wrapped)


def test_the_move_is_scoped_to_the_bound_tenant(client, fake, monkeypatch):
    """The UPDATE carries the bound row's tenant, not only its id. No code
    path moves an action between tenants, so the test does it by hand, after
    the binding checks and before the UPDATE. The row is then another
    tenant's: it must not move, the report is refused, and the record this
    request stored is not left behind. Another call's record is."""
    action_id = _row(age=timedelta(minutes=1))
    db.session.add(CallRecord(action_id='other-act', tenant_id=TENANT,
                              provider='fake', disposition='human'))
    db.session.commit()
    _after_the_record(monkeypatch, lambda: ProposedAction.query.filter_by(
        id=action_id).update({'tenant_id': 'voice-tenant-b'},
                             synchronize_session=False))
    resp = _post(client, fake, _body(action_id))
    db.session.expire_all()
    assert db.session.get(ProposedAction, action_id).status == 'executing'
    assert ActionEvent.query.filter_by(action_id=action_id).count() == 0
    assert resp.status_code == 404
    assert _details().count('voice webhook rejected: unbound') == 1
    assert not AuditEventRecord.query.filter_by(
        tenant_id='voice-tenant-b').count()
    assert [r.action_id for r in CallRecord.query.all()] == ['other-act']


def test_the_cleanup_leaves_another_tenants_record(client, fake, monkeypatch):
    """As above, but the record is moved by hand too, so it carries the
    action id and another tenant. The delete must not reach it."""
    action_id = _row(age=timedelta(minutes=1))

    def change():
        for model, key in ((ProposedAction, 'id'), (CallRecord, 'action_id')):
            model.query.filter_by(**{key: action_id}).update(
                {'tenant_id': 'voice-tenant-b'}, synchronize_session=False)
    _after_the_record(monkeypatch, change)
    assert _post(client, fake, _body(action_id)).status_code == 404
    assert CallRecord.query.filter_by(
        action_id=action_id, tenant_id='voice-tenant-b').count() == 1


@pytest.mark.parametrize('closed', [True, False])
def test_webhook_keeps_no_call_text_in_a_closed_tenant(client, fake, closed):
    """The person disconnects while the call is out (#1264)."""
    action_id = _row(age=timedelta(minutes=1))
    if closed:
        _close_tenant()
    assert _post(client, fake, _body(action_id)).get_json() == {
        'ok': True, 'advanced': True}
    db.session.expire_all()
    _assert_call_text_stored(action_id, stored=not closed)


# --- the verdict -----------------------------------------------------------

@pytest.mark.parametrize('disposition,state,summary', [
    ('human', 'needs_review', json.dumps({'code': 'call_ended:human'})),
    ('voicemail', 'needs_review',
     json.dumps({'code': 'call_ended:voicemail'})),
    ('no_answer', 'failed', 'no_answer'),
])
def test_disposition_sets_the_end_state(client, fake, disposition, state,
                                        summary):
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, disposition=disposition))
    assert resp.status_code == 200
    row = db.session.get(ProposedAction, action_id)
    assert (row.status, row.outcome_summary) == (state, summary)


def test_provider_completed_needs_review(client, fake, monkeypatch):
    """A disposition table that ever said 'completed' is caught by
    verdict_state before the transition."""
    monkeypatch.setitem(voice.DISPOSITIONS, 'completed',
                        ('completed', 'call_ended:human'))
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, disposition='completed'))
    assert resp.status_code == 200
    assert db.session.get(ProposedAction, action_id).status == 'needs_review'


def test_duplicate_terminal_webhook_records_and_moves_once(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id)
    assert _post(client, fake, raw).get_json() == {'ok': True,
                                                   'advanced': True}
    again = _post(client, fake, raw)
    assert again.status_code == 200
    assert again.get_json() == {'ok': True, 'advanced': False,
                                'status': 'needs_review'}
    assert CallRecord.query.filter_by(action_id=action_id).count() == 1
    assert ActionEvent.query.filter_by(
        action_id=action_id, to_status='needs_review').count() == 1


def test_terminal_event_leaves_a_phi_free_audit_event(client, fake):
    """The success path is audited: one AuditEvent on the action, in its
    tenant, whose detail names the disposition and nothing the call said."""
    action_id = _row(age=timedelta(minutes=1))
    assert _post(client, fake, _body(action_id)).get_json() == {
        'ok': True, 'advanced': True}
    rows = AuditEventRecord.query.filter_by(resource_id=action_id,
                                            outcome='success').all()
    assert [(r.tenant_id, r.event_type, r.detail) for r in rows] == [
        (TENANT, 'create', 'call ended; disposition=human; '
                           'duration_s=unknown; keys_reported=False; '
                           'notice_unconfirmed=True')]
    assert not any(SENTINEL in d for d in _details())


def test_a_provider_disposition_reaches_audit_only_as_a_fixed_word(client,
                                                                     fake):
    """The disposition in the audit detail is one of the fixed set. Free
    text from the provider is written as the fallback word, never as is."""
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id, disposition='Spoke to Jane Roe; ' + SENTINEL)
    assert _post(client, fake, raw).status_code == 200
    row = AuditEventRecord.query.filter_by(resource_id=action_id,
                                           outcome='success').one()
    assert row.detail == ('call ended; disposition=unknown; '
                          'duration_s=unknown; keys_reported=False; '
                          'notice_unconfirmed=True')
    assert not any(SENTINEL in d or 'Jane' in d for d in _details())


# --- refusals are bounded; a settled action is not moved -------------------

def test_refused_webhooks_are_audited_under_the_client_budget(client, fake,
                                                              monkeypatch):
    """A caller with no secret posting bad signatures in a loop writes at
    most the kernel's per-client budget of rows, then one budget row."""
    from r6 import access
    monkeypatch.setattr(access, '_REFUSAL_AUDIT_BUDGET', 3)
    raw = _body('act-none')
    forged = dict(fake.sign(raw), **{'x-fake-signature': '0' * 64})
    before = {r.id for r in AuditEventRecord.query.all()}
    for _ in range(8):
        assert _post(client, fake, raw, headers=forged).status_code == 401
    db.session.expire_all()
    details = sorted(r.detail for r in AuditEventRecord.query.all()
                     if r.id not in before)
    assert details == sorted(['voice webhook rejected: bad signature'] * 3
                             + [access._BUDGET_DETAIL]), details


def test_terminal_event_for_a_settled_action_is_not_advanced(client, fake):
    """The action already left executing (here, reconcile settled it). The
    record is kept, the state does not move, and the answer says so."""
    action_id = _row(age=timedelta(minutes=1))
    ProposedAction.query.filter_by(id=action_id).update(
        {'status': 'failed'}, synchronize_session=False)
    db.session.commit()
    resp = _post(client, fake, _body(action_id))
    assert resp.status_code == 200
    assert resp.get_json() == {'ok': True, 'advanced': False,
                               'status': 'failed'}
    db.session.expire_all()
    assert db.session.get(ProposedAction, action_id).status == 'failed'
    assert CallRecord.query.filter_by(action_id=action_id).count() == 1
    rows = AuditEventRecord.query.filter_by(
        detail='voice webhook not advanced; status=failed').all()
    assert [(r.tenant_id, r.resource_id) for r in rows] == [
        (TENANT, action_id)]


# --- the stored row's tenant; the signed one is a cross-check --------------

def test_event_naming_another_tenant_changes_nothing(client, fake):
    """The action is found by id and ref, and its tenant is the stored row's.
    The tenant in the signed body is only a cross-check: one that names
    another tenant is refused with a fixed detail, and nothing changes."""
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, tenant='voice-tenant-b'))
    assert resp.status_code == 404
    _unchanged(action_id)
    assert _details().count('voice webhook rejected: tenant mismatch') == 1
    assert not any('voice-tenant-b' in d for d in _details())


def test_event_naming_no_tenant_changes_nothing(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, tenant=''))
    assert resp.status_code == 404
    _unchanged(action_id)
    assert _details().count('voice webhook rejected: tenant mismatch') == 1


def test_a_mismatched_tenant_is_refused_before_the_deferral(client, fake):
    """A row whose ref is not stored yet answers 409 and audits on the row.
    An event naming another tenant must not reach that branch, or it could
    write rows onto someone else's action."""
    action_id = _row(age=timedelta(minutes=1), ref='')
    resp = _post(client, fake, _body(action_id, tenant='voice-tenant-b'))
    assert resp.status_code == 404
    assert not AuditEventRecord.query.filter_by(resource_id=action_id).count()


# --- what the provider still holds ----------------------------------------

def test_the_script_is_released_after_the_call_is_recorded(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    assert _post(client, fake, _body(action_id)).status_code == 200
    assert fake.released == [('script_1', 1)]


def test_a_non_terminal_report_releases_nothing(client, fake, monkeypatch):
    """The route's own rule, not the adapter's: even a non-terminal event
    that names a script is bound but asks for nothing."""
    real_parse = fake.parse_event
    monkeypatch.setattr(fake, 'parse_event', lambda raw: dataclasses.replace(
        real_parse(raw), release_ref='script_1'))
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id, terminal=False))
    assert resp.status_code == 200 and fake.released == []


def test_a_repeated_report_releases_again(client, fake):
    """Bound both times, so both ask: the second delete fails at the provider
    and is logged, which is harmless."""
    action_id = _row(age=timedelta(minutes=1))
    _post(client, fake, _body(action_id))
    assert _post(client, fake, _body(action_id)).status_code == 200
    assert fake.released == [('script_1', 1)] * 2


@pytest.mark.parametrize('case', ['unbound', 'purged', 'ref_not_stored',
                                  'other_tenant', 'other_ref'])
def test_a_report_the_route_will_not_bind_releases_nothing(client, fake,
                                                            case):
    """Signed, but the cross-checks refused it, so nothing is asked of the
    provider on its say-so. A purged tenant's report included: the body's
    tenant decides nothing, so its script is left for the sweep."""
    action_id = _row(age=timedelta(minutes=1),
                     ref='' if case == 'ref_not_stored' else 'fake_ref_1')
    if case == 'purged':
        ProposedAction.query.filter_by(id=action_id).delete()
        db.session.commit()
        _close_tenant()
    raw = _body('no-such-action' if case == 'unbound' else action_id,
                tenant='other' if case == 'other_tenant' else TENANT,
                ref='fake_ref_other' if case == 'other_ref' else 'fake_ref_1')
    resp = _post(client, fake, raw)
    assert resp.status_code == (409 if case == 'ref_not_stored' else 404)
    assert fake.released == []


class _NoLookup:
    """Stands in for ProposedAction in the route: reaching the lookup is
    the failure."""
    class query:   # noqa: N801 - the attribute the route reads
        @staticmethod
        def filter_by(**kw):
            raise AssertionError('the action lookup was reached')


def test_an_action_id_longer_than_its_column_is_unbound(client, fake,
                                                        monkeypatch):
    """The id column is String(64): a longer id is refused before the
    lookup, so nothing here depends on what a database does with it."""
    monkeypatch.setattr(call_routes, 'ProposedAction', _NoLookup)
    resp = _post(client, fake, _body('a' * 65))
    assert resp.status_code == 404 and fake.released == []
    assert 'voice webhook rejected: unbound' in _details()


def test_an_unsigned_report_releases_nothing(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id), headers={})
    assert resp.status_code == 401 and fake.released == []


def test_a_failed_release_keeps_the_answer_and_the_verdict(client, fake,
                                                         monkeypatch):
    def broken(ref):
        raise RuntimeError('provider down')

    monkeypatch.setattr(fake, 'release', broken)
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id))
    assert resp.get_json() == {'ok': True, 'advanced': True}
    db.session.expire_all()
    assert db.session.get(ProposedAction, action_id).status == 'needs_review'


@pytest.mark.parametrize('bad', ['\ud800', '\x00'])
def test_an_action_id_no_database_reads_is_unbound(client, fake, bad):
    """A lone surrogate made the lookup raise: a 500 for a client error."""
    action_id = _row(age=timedelta(minutes=1))
    resp = _post(client, fake, _body(action_id + bad))
    assert resp.status_code == 404
    assert 'voice webhook rejected: unbound' in _details()
    _unchanged(action_id)
