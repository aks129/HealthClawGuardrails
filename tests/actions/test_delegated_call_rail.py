"""The delegated-call rail: the voice-provider adapter, its executor, the
call record and reconcile.

Every call goes through the fake adapter; no test can dial. Rows of this
kind are made by widening VALID_KINDS for the test, because the builder that
proposes them is a separate change.

Mutations each test must catch (run with PYTHONDONTWRITEBYTECODE=1):
  add a tenant field to place_call's metadata   -> ..._exactly_the_sealed_fields
  outcome = event.extracted in reconcile         -> ..._fixed_code_not_provider_text
  auto-fail a silent call in reconcile           -> ..._silent_call_past_limit_...
  drop the max_duration + grace gate             -> ..._inside_the_limit_is_left_alone
  default PUBLIC_BASE_URL to production          -> ..._without_public_base_url_...
  drop call_records from the purge list          -> ..._purge_removes_call_records
  register without checking VOICE_PROVIDER       -> ..._unregistered_without_a_provider
  drop the production refusal in fake preflight  -> ..._fake_refuses_in_production
  drop the unique constraint on action_id        -> ..._terminal_event_is_recorded_once
  drop the action-id binding in reconcile        -> ..._another_action_is_not_recorded
  report a transport error as never sent         -> ..._is_outcome_unknown
  hmac.compare_digest on the given signature     -> ..._its_own_signature_...
  drop the fixed code from a failed reconcile    -> ..._no_answer_reconciles_to_failed
  drop the fake's timestamp tolerance            -> ..._refuses_a_stale_timestamp
"""
import json
import time
import types
from datetime import timedelta

import pytest

from models import db
from r6.actions import errors, models as action_models, voice
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.models import ProposedAction, _utcnow
from r6.actions.playbooks import load_all
from r6.actions.playbooks.render import render_call_script
from r6.actions.rails import delegated_call, register_all
from r6.actions.registry import _REGISTRY, get_executor
from r6.actions.voice import CallEvent
from r6.actions.voice.fake import FakeVoiceProvider

TENANT = 'test-tenant'
OPS_SECRET = 'delegated-call-ops-secret'
SENTINEL = 'ZQSENTINEL take two tablets'
PHONE = '+14125550177'


def _sealed_payload():
    """A payload in the sealed shape, built from the real renderer."""
    script = render_call_script(
        load_all()['office-info'], contact_label='Northside Family Practice',
        callee_kind='clinic',
        facts={'preferred_name': 'Sunny', 'callback_phone': '+14125550100'},
        stated={'topic': 'hours'})
    return {
        'plan_version': 1,
        'playbook': {'id': script.playbook_id,
                     'version': script.playbook_version},
        'contact': {'id': 'c_test', 'label': 'Northside Family Practice',
                    'phone_e164': PHONE, 'callee_kind': 'clinic',
                    'tz': 'America/New_York', 'attested_at': '2026-12-01'},
        'disclosures': [{'slot': d.slot, 'label': d.label, 'value': d.value,
                         'source': d.source} for d in script.disclosures],
        'commitments': [],
        'outcome_fields': list(script.outcome_fields),
        'first_message': script.first_message,
        'agent_prompt': script.agent_prompt,
        'voicemail_message': script.voicemail_message,
        'limits': {'max_duration_s': 600},
    }


@pytest.fixture
def fake(monkeypatch):
    provider = FakeVoiceProvider()
    monkeypatch.setenv('VOICE_PROVIDER', 'fake')
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://staging.example.test')
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    monkeypatch.setitem(voice.ADAPTERS, 'fake', lambda: provider)
    return provider


@pytest.fixture
def rail(fake, monkeypatch):
    """The executor registered, and rows of its kind constructible."""
    monkeypatch.setattr(action_models, 'VALID_KINDS',
                        action_models.VALID_KINDS + ('delegated-call',))
    _REGISTRY.pop('delegated-call', None)
    delegated_call.register()
    yield get_executor('delegated-call')
    _REGISTRY.pop('delegated-call', None)


def _action(**over):
    fields = dict(id='act-1', tenant_id=TENANT, attempt_id='attempt-1',
                  payload=_sealed_payload())
    fields.update(over)
    return types.SimpleNamespace(**fields)


def _row(age, ref='fake_ref_1'):
    """An executing call whose provider request went out `age` ago."""
    action = ProposedAction(tenant_id=TENANT, kind='delegated-call',
                            payload=_sealed_payload())
    db.session.add(action)
    db.session.commit()
    then = _utcnow() - age
    ProposedAction.query.filter_by(id=action.id).update(
        {'status': 'executing', 'external_ref': ref, 'attempt_id': 'a-1',
         'claimed_at': then, 'provider_request_at': then, 'updated_at': then},
        synchronize_session=False)
    db.session.commit()
    return action.id


def _reap(client, monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', OPS_SECRET)
    resp = client.post('/r6/ops/reap', headers={'X-Internal-Secret': OPS_SECRET})
    assert resp.status_code == 200
    db.session.expire_all()


def _ended(action_id, disposition='human', ref='fake_ref_1'):
    return CallEvent(
        provider_ref=ref, metadata_action_id=action_id, terminal=True,
        disposition=disposition,
        turns=(('agent', 'Hi, this is an AI assistant.'), ('callee', SENTINEL)),
        extracted={'summary': SENTINEL, 'answer_given': True})


# --- execute -------------------------------------------------------------

def test_executor_hands_the_adapter_exactly_the_sealed_fields(rail, fake):
    payload = _sealed_payload()
    result = rail.execute(_action(payload=payload))
    assert result.status == 'executing'
    assert result.provider_ref == fake.placed[0]['provider_ref']
    sent = dict(fake.placed[0])
    sent.pop('provider_ref')
    assert sent == {
        'to_e164': PHONE,
        'first_message': payload['first_message'],
        'agent_prompt': payload['agent_prompt'],
        'voicemail_message': payload['voicemail_message'],
        'outcome_schema': {'fields': payload['outcome_fields']},
        'max_duration_s': 600,
        'metadata': {'action_id': 'act-1', 'attempt_id': 'attempt-1'},
        'idempotency_key': 'attempt-1',
    }


def test_without_public_base_url_the_call_is_not_configured(rail, fake,
                                                            monkeypatch):
    monkeypatch.delenv('PUBLIC_BASE_URL')
    result = rail.execute(_action())
    assert result.status == 'failed'
    assert result.error == errors.PROVIDER_NOT_CONFIGURED
    assert fake.placed == []


def test_fake_refuses_in_production(rail, fake, monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'production')
    result = rail.execute(_action())
    assert result.error == errors.PROVIDER_NOT_CONFIGURED
    assert fake.placed == []


def test_transport_error_after_send_is_outcome_unknown(rail, fake):
    fake.transport_error = True
    result = rail.execute(_action())
    assert (result.status, result.error, result.outcome_unknown) == (
        'failed', errors.PROVIDER_ERROR, True)


def test_rail_unregistered_without_a_provider(fake, monkeypatch):
    monkeypatch.delenv('VOICE_PROVIDER')
    _REGISTRY.pop('delegated-call', None)
    register_all()
    assert get_executor('delegated-call') is None


# --- reconcile through the reaper ----------------------------------------

def test_reconcile_stores_a_fixed_code_not_provider_text(client, rail, fake,
                                                         monkeypatch):
    from r6.models import AuditEventRecord
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended(action_id)
    _reap(client, monkeypatch)
    row = db.session.get(ProposedAction, action_id)
    assert row.status == 'needs_review'
    assert row.outcome_summary == json.dumps({'code': 'call_ended:human'})
    record = CallRecord.query.filter_by(action_id=action_id).one()
    assert record.disposition == 'human'
    assert SENTINEL in record.transcript_json   # the human-only store has it
    details = [a.detail or '' for a in AuditEventRecord.query.all()]
    assert not any(SENTINEL in d for d in details)


def test_no_answer_reconciles_to_failed(client, rail, fake, monkeypatch):
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended(action_id, disposition='no_answer')
    _reap(client, monkeypatch)
    row = db.session.get(ProposedAction, action_id)
    assert (row.status, row.outcome_summary) == ('failed', 'no_answer')


def test_silent_call_past_limit_and_grace_needs_review(client, rail, fake,
                                                       monkeypatch):
    action_id = _row(age=timedelta(seconds=600) + timedelta(minutes=11))
    _reap(client, monkeypatch)   # fake.calls is empty: the provider is silent
    row = db.session.get(ProposedAction, action_id)
    assert row.status == 'needs_review'
    assert json.loads(row.outcome_summary) == {'reason': 'reconcile_unreachable'}


def test_call_inside_the_limit_is_left_alone(client, rail, fake, monkeypatch):
    action_id = _row(age=timedelta(seconds=600) + timedelta(minutes=9))
    _reap(client, monkeypatch)
    assert db.session.get(ProposedAction, action_id).status == 'executing'
    assert fake.fetched == []


def test_event_for_another_action_is_not_recorded(client, rail, fake,
                                                  monkeypatch):
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended('some-other-action')
    _reap(client, monkeypatch)
    assert db.session.get(ProposedAction, action_id).status == 'needs_review'
    assert CallRecord.query.count() == 0


# --- the call record -----------------------------------------------------

def test_terminal_event_is_recorded_once(app, rail):
    action_id = _row(age=timedelta(minutes=30))
    action = db.session.get(ProposedAction, action_id)
    first = record_terminal_event(action, _ended(action_id), 'fake')
    second = record_terminal_event(action, _ended(action_id), 'fake')
    assert first == second == ('needs_review', 'call_ended:human')
    assert CallRecord.query.filter_by(action_id=action_id).count() == 1


def test_purge_removes_call_records(app, rail):
    from r6.purge import purge_tenant
    action_id = _row(age=timedelta(minutes=30))
    action = db.session.get(ProposedAction, action_id)
    record_terminal_event(action, _ended(action_id), 'fake')
    db.session.add(CallRecord(action_id='other-act', tenant_id='other-tenant',
                              provider='fake', disposition='human'))
    db.session.commit()
    deleted = purge_tenant(TENANT)
    db.session.commit()
    assert deleted['call_records'] == 1
    assert CallRecord.query.filter_by(tenant_id=TENANT).count() == 0
    assert CallRecord.query.filter_by(tenant_id='other-tenant').count() == 1


# --- the fake's two webhook signature shapes -----------------------------

@pytest.mark.parametrize('mode', ['timestamped-hmac', 'shared-secret'])
def test_fake_verifies_its_own_signature_and_nothing_else(mode, monkeypatch):
    provider = FakeVoiceProvider(signature_mode=mode)
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    body = b'{"provider_ref": "fake_1", "terminal": true}'
    headers = provider.sign(body)
    assert provider.verify_webhook(headers, body)
    assert not provider.verify_webhook(headers, body + b' ')
    forged = dict(headers, **{'x-fake-signature': '\u00e9' * 64})
    assert not provider.verify_webhook(forged, body)   # refused, not raised
    monkeypatch.setenv(provider.signing_secret_env, '')
    assert not provider.verify_webhook(headers, body)


def test_fake_refuses_a_stale_timestamp(monkeypatch):
    provider = FakeVoiceProvider()
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    body = b'{}'
    stale = provider.sign(body, timestamp=int(time.time()) - 301)
    assert not provider.verify_webhook(stale, body)
