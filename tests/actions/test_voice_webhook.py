"""The signed voice webhook and the two call reads.

Every webhook is signed by the fake adapter, in either of its two shapes.
Rows of the delegated-call kind are made by widening VALID_KINDS for the
test, as in test_delegated_call_rail.

Mutations each test must catch (run with PYTHONDONTWRITEBYTECODE=1):
  skip verify_webhook                         -> ..._bad_signature_..., ..._stale_...
  drop the fake's timestamp tolerance         -> ..._stale_timestamp_is_refused
  parse the body before verifying it          -> ..._bad_signature_..., ..._consumes_the_stream_...
  restore the legacy skip-when-empty ref check -> ..._empty_external_ref_..., ..._empty_provider_ref_...
  drop the ref comparison                     -> ..._mismatched_action_id_...
  map voicemail to failed                     -> ..._disposition_sets_the_end_state
  bypass verdict_state                        -> ..._provider_completed_needs_review
  drop the unique constraint on action_id     -> ..._duplicate_terminal_webhook_...
  include extracted values or quotes in /outcome -> ..._outcome_carries_no_callee_string
  accept a tenant token on /call-record       -> ..._call_record_needs_the_internal_secret
"""
import json
import time
from datetime import timedelta

import pytest
from flask import request as flask_request

from models import db
from r6.actions import models as action_models, voice
from r6.actions.call_records import CallRecord
from r6.actions.events import ActionEvent
from r6.actions.models import ProposedAction
from r6.actions.voice.fake import FakeVoiceProvider
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token
from tests.actions.test_delegated_call_rail import SENTINEL, TENANT, _row

URL = '/r6/actions/voice-callback/fake'
INTERNAL = 'voice-webhook-internal-secret'
MODES = ['timestamped-hmac', 'shared-secret']


def _provider(monkeypatch, mode='timestamped-hmac'):
    provider = FakeVoiceProvider(signature_mode=mode)
    monkeypatch.setenv('VOICE_PROVIDER', 'fake')
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    monkeypatch.setitem(voice.ADAPTERS, 'fake', lambda: provider)
    monkeypatch.setattr(action_models, 'VALID_KINDS',
                        action_models.VALID_KINDS + ('delegated-call',))
    return provider


@pytest.fixture
def fake(monkeypatch):
    return _provider(monkeypatch)


def _body(action_id, ref='fake_ref_1', terminal=True, disposition='human'):
    """Indented, so its bytes are not what json.dumps of the parsed body
    would give back: verification must run over what was received."""
    return json.dumps({
        'provider_ref': ref, 'action_id': action_id, 'terminal': terminal,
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
                                                            fake):
    """If anything above the handler ever reads the stream, the webhook
    must refuse rather than verify or parse what is left."""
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
    _unchanged(action_id)


def test_signed_but_malformed_body_is_a_client_error(client, fake):
    resp = _post(client, fake, b'[1, 2]')
    assert resp.status_code == 400


def test_provider_other_than_the_configured_one_is_unknown(client, fake,
                                                           monkeypatch):
    raw = _body('x')
    resp = client.post('/r6/actions/voice-callback/other', data=raw,
                       headers=fake.sign(raw))
    assert resp.status_code == 404
    monkeypatch.delenv('VOICE_PROVIDER')
    assert _post(client, fake, raw).status_code == 404


# --- binding ---------------------------------------------------------------

def test_mismatched_action_id_changes_nothing(client, fake):
    action_id = _row(age=timedelta(minutes=1))
    other_id = _row(age=timedelta(minutes=1), ref='fake_ref_2')
    resp = _post(client, fake, _body(other_id, ref='fake_ref_1'))
    assert resp.status_code == 404
    _unchanged(action_id)
    _unchanged(other_id)


def test_empty_external_ref_changes_nothing(client, fake):
    """The ref is not stored yet: the provider is told to retry."""
    action_id = _row(age=timedelta(minutes=1), ref='')
    resp = _post(client, fake, _body(action_id, ref='fake_ref_1'))
    assert resp.status_code == 409
    _unchanged(action_id)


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
    assert _post(client, fake, raw).status_code == 200
    assert _post(client, fake, raw).status_code == 200
    assert CallRecord.query.filter_by(action_id=action_id).count() == 1
    assert ActionEvent.query.filter_by(
        action_id=action_id, to_status='needs_review').count() == 1


# --- the two reads ---------------------------------------------------------

def _recorded(client, fake, extracted, turns):
    action_id = _row(age=timedelta(minutes=1))
    raw = json.dumps({'provider_ref': 'fake_ref_1', 'action_id': action_id,
                      'terminal': True, 'disposition': 'human',
                      'turns': turns, 'extracted': extracted}).encode()
    assert _post(client, fake, raw).status_code == 200
    return action_id


def _tenant_token():
    return {'X-Tenant-Id': TENANT,
            'X-Step-Up-Token': generate_step_up_token(TENANT)}


def test_outcome_carries_no_callee_string(client, fake):
    action_id = _recorded(client, fake, extracted={
        'answer_given': True, 'answer_given_quote': 'yes we are open',
        'answer_time': '2026-12-14T15:00:00',
        'answer_time_quote': 'come by at three',
        'business_confirmed': True,
        'business_confirmed_quote': 'Open at 3pm',   # the agent said it
        'reached': SENTINEL, 'reached_quote': SENTINEL,
        'notes': SENTINEL, SENTINEL: True,
    }, turns=[['agent', 'Hi, this is an AI assistant. Open at 3pm?'],
              ['callee', 'Yes, we are open! Come by at three. ' + SENTINEL]])
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 200
    assert SENTINEL not in resp.get_data(as_text=True)
    body = resp.get_json()
    assert body['disposition'] == 'human'
    assert body['confirmed'] == {'answer_given': True,
                                 'answer_time': '2026-12-14T15:00:00'}
    assert set(body['unconfirmed']) == {
        'business_confirmed', 'reached', 'callee_advised_urgent_care',
        'follow_up'}
    assert any(d == 'call outcome read' for d in _details())


def test_outcome_needs_a_tenant_token(client, fake):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers={'X-Tenant-Id': TENANT})
    assert resp.status_code == 401


def test_call_record_needs_the_internal_secret(client, fake, monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', INTERNAL)
    action_id = _recorded(client, fake, extracted={'notes': SENTINEL},
                          turns=[['callee', SENTINEL]])
    path = '/r6/actions/%s/call-record' % action_id
    assert client.get(path, headers=_tenant_token()).status_code == 403
    resp = client.get(path, headers={'X-Tenant-Id': TENANT,
                                     'X-Internal-Secret': INTERNAL})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['untrusted'] is True
    assert body['transcript'] == [{'role': 'callee', 'text': SENTINEL}]
    assert any(d == 'call record read' for d in _details())
    assert not any(SENTINEL in d for d in _details())
