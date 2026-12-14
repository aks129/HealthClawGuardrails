"""The signed voice webhook and the two call reads.

Every webhook is signed by the fake adapter, in either of its two shapes.
Rows of the delegated-call kind are made by widening VALID_KINDS for the
test, as in test_delegated_call_rail.

Mutations each test must catch (run with PYTHONDONTWRITEBYTECODE=1):
  skip verify_webhook                  -> ..._bad_signature_..., ..._stale_...
  drop the fake's timestamp tolerance  -> ..._stale_timestamp_is_refused
  drop the fake's empty-secret refusal -> ..._unset_signing_secret_fails_closed
  accept the secret as a query param   -> ..._secret_in_the_query_string_...
  parse the body before verifying it   -> ..._bad_signature_..., ..._consumes_the_stream_...
  verify re-serialized JSON            -> ..._checked_over_the_bytes_received
  refuse an empty body before verify   -> ..._consumes_the_stream_...
  put the body in the refusal audit    -> ..._bad_signature_...
  catch AttributeError as malformed    -> ..._adapter_bug_is_not_a_client_error
  drop the audit row on a 409          -> ..._empty_external_ref_changes_nothing
  legacy skip-when-empty ref check     -> ..._empty_external_ref_..., ..._empty_provider_ref_...
  drop the ref comparison              -> ..._mismatched_action_id_...
  map voicemail to failed              -> ..._disposition_sets_the_end_state
  bypass verdict_state                 -> ..._provider_completed_needs_review
  drop the unique constraint           -> ..._duplicate_terminal_webhook_...
  include extracted values in /outcome -> ..._outcome_carries_no_callee_string
  let an agent-turn quote confirm      -> ..._outcome_carries_no_callee_string
  drop the bool polarity check         -> ..._bool_quote_must_carry_the_value
  ignore the other polarity in the turn -> ..._bool_quote_must_carry_the_value
  drop the datetime day check          -> ..._datetime_quote_must_carry_the_value
  drop the datetime hour check         -> ..._datetime_quote_must_carry_the_value
  pass flags_json keys through         -> ..._flags_are_a_fixed_set
  drop the audit on /outcome           -> ..._outcome_carries_no_callee_string
  drop the audit on /call-record       -> ..._call_record_needs_the_internal_secret
  accept a tenant token on /call-record -> ..._call_record_needs_the_internal_secret
  write refusals unbounded              -> ..._audited_under_the_client_budget
  ignore transition_action's result     -> ..._settled_action_is_not_advanced, ..._duplicate_...
  accept a 12-hour hour without am/pm   -> ..._datetime_quote_must_carry_the_value
  treat 10 to 12 as 24-hour forms       -> ..._datetime_quote_must_carry_the_value
  drop the minute-token consumption     -> ..._datetime_quote_must_carry_the_value
  drop the minute comparison (on the hour and off it) -> ..._datetime_quote_must_carry_the_value
  drop the tenant filter in the reads   -> ..._both_reads_are_scoped_to_the_tenant
  read stored JSON without checking it  -> ..._unreadable_stored_record_fails_closed
  evaluate despite a playbook mismatch  -> ..._outcome_says_which_case_applies
  report no fields as evaluated         -> ..._outcome_says_which_case_applies
  drop the other-times check            -> ..._datetime_quote_must_carry_the_value
  skip the callee-zone normalisation    -> ..._aware_value_is_read_in_the_callee_zone
  take the tenant from the body, not the row -> ..._another_tenant_..., ..._no_tenant_...
  drop the tenant cross-check           -> ..._another_tenant_..., ..._no_tenant_..., ..._before_the_deferral
  cross-check the tenant after the deferral -> ..._mismatched_tenant_is_refused_before_the_deferral
  label the call-record read account-holder -> ..._call_record_needs_the_internal_secret
  leave the tenant out of place_call    -> test_delegated_call_rail ..._exactly_the_sealed_fields
  drop the refusal audit on /call-record -> ..._refused_call_record_read_...
  accept a negation as a no             -> ..._bool_quote_must_carry_the_value
  drop negations from the turn check    -> ..._bool_quote_must_carry_the_value
  drop the success-path audit row       -> ..._terminal_event_leaves_a_phi_free_audit_event
  stub COMMON_OUTCOME, change a copied type -> ..._common_types_agree_with_their_owner
  stub verdict_state, change NEVER_COMPLETES -> ..._verdict_state_agrees_with_its_owner
  define verdict_state in another module (the ast branch) -> ..._verdict_state_agrees_with_its_owner
Controls that must stay green: COMMON_OUTCOME or verdict_state stubbed in
with the copy unchanged, and "def verdict_state" only in a comment.
  move OWNERS_DUE into the past         -> both ..._agree_with_their_owner / its_owner
  drop a field from the copied types    -> ..._common_types_name_the_playbook_fields
  put the action id in the refusal detail -> ..._refused_call_record_read_...
"""
import ast
import json
import time
from datetime import date, timedelta
from pathlib import Path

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


def _body(action_id, ref='fake_ref_1', terminal=True, disposition='human',
          tenant=TENANT):
    """Indented, so its bytes are not what json.dumps of the parsed body
    would give back: verification must run over what was received."""
    return json.dumps({
        'provider_ref': ref, 'action_id': action_id, 'terminal': terminal,
        'tenant_id': tenant,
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
                           'duration_s=unknown')]
    assert not any(SENTINEL in d for d in _details())


# --- the two reads ---------------------------------------------------------

def _recorded(client, fake, extracted, turns):
    action_id = _row(age=timedelta(minutes=1))
    raw = json.dumps({'provider_ref': 'fake_ref_1', 'action_id': action_id,
                      'tenant_id': TENANT,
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
        'answer_time': '2026-12-15T15:00:00',
        'answer_time_quote': 'Tuesday at 3pm',
        'business_confirmed': True,
        'business_confirmed_quote': 'the clinic, yes',   # the agent said it
        'reached': SENTINEL, 'reached_quote': SENTINEL,
        'notes': SENTINEL, SENTINEL: True,
    }, turns=[['agent', 'Hi, this is an AI assistant. Am I speaking with '
                        'the clinic, yes?'],
              ['callee', 'Yes, we are open! Come by Tuesday at 3pm. '
               + SENTINEL]])
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 200
    assert SENTINEL not in resp.get_data(as_text=True)
    body = resp.get_json()
    assert body['disposition'] == 'human'
    assert body['confirmed'] == {'answer_given': True,
                                 'answer_time': '2026-12-15T15:00:00'}
    assert set(body['unconfirmed']) == {
        'business_confirmed', 'reached', 'callee_advised_urgent_care',
        'follow_up'}
    assert any(d == 'call outcome read' for d in _details())


def _outcome(client, fake, extracted, callee):
    action_id = _recorded(client, fake, extracted=extracted,
                          turns=[['callee', text] for text in callee])
    return client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()


@pytest.mark.parametrize('value,quote,turn,confirmed', [
    (True, 'yes', 'Yes, we are open today.', True),
    (False, 'no', 'No, we are closed today.', True),
    (True, 'we', 'No, we are closed today.', False),       # no polarity
    (True, 'we', 'We are open today.', False),             # no polarity
    (True, 'no', 'No, we are closed today.', False),       # contradicts
    (True, 'yes', 'Yes. Actually no, we are closed.', False),  # both said
    (False, 'nope', 'Nope, we are closed today.', True),
    (False, 'nah', 'Nah, not today.', True),
    # A negation is not an answer: "don't know" and "can't say" say neither.
    (False, "don't know", "I don't know if we can advise that.", False),
    (False, "can't say", "I can't say, you would need to ask.", False),
    (False, 'not', 'We are not sure.', False),
    (True, 'yes', "Yes, but we can't today.", False),  # negation in the turn
])
def test_bool_quote_must_carry_the_value(client, fake, value, quote, turn,
                                         confirmed):
    body = _outcome(client, fake, {'answer_given': value,
                                   'answer_given_quote': quote}, [turn])
    assert ('answer_given' in body['confirmed']) is confirmed
    if confirmed:
        assert body['confirmed']['answer_given'] is value


PM = '2026-12-15T15:00:00'
AM = '2026-12-15T03:00:00'
T10 = '2026-12-15T10:00:00'
T11 = '2026-12-15T11:00:00'
T12 = '2026-12-15T12:00:00'
M15 = '2026-12-15T15:15:00'
T3 = '2026-12-03T15:00:00'


@pytest.mark.parametrize('value,quote,confirmed', [
    (PM, 'Tuesday at 3pm', True),
    (PM, 'Tuesday at 3 p.m.', True),
    (PM, 'Tuesday at 3 in the afternoon', True),
    (PM, 'Tuesday at 15:00', True),             # 24-hour, unambiguous
    (PM, 'the 15th at 3:00 pm', True),
    (AM, 'Tuesday at 3am', True),
    (AM, 'Tuesday at 3 in the morning', True),
    (PM, 'Tuesday at 3', False),                # am or pm unsaid
    (AM, 'Tuesday at 3', False),
    (PM, 'Tuesday at 3am', False),              # the other half of the day
    (AM, 'Tuesday at 3pm', False),
    (PM, 'the 15th at 3:00', False),
    (PM, 'come by at three', False),      # no number the value can be read in
    (PM, 'Wednesday at 3pm', False),      # another day
    (PM, 'Tuesday at 4pm', False),        # another hour
    (PM, 'at 3pm', False),                # no day at all
    # 10, 11 and 12 are 12-hour forms too: they need am or pm.
    (T10, 'Tuesday at 10 am', True),
    (T10, 'Tuesday at 10 pm', False),
    (T10, 'Tuesday at 10', False),
    (T11, 'Tuesday at 11 am', True),
    (T11, 'Tuesday at 11 pm', False),
    (T11, 'Tuesday at 11', False),
    (T12, 'Tuesday at 12 noon', True),
    (T12, 'Tuesday at 12 pm', True),
    (T12, 'Tuesday at 12 am', False),
    (T12, 'Tuesday at 12', False),
    # One number is the minute or the day, never both.
    (M15, 'the 15th at 3:15 pm', True),
    (M15, 'Tuesday at 15:15', True),
    (M15, '3:15 pm', False),
    (M15, 'at 15:15', False),
    # On the hour, a quote that names another minute does not state it.
    (PM, 'Tuesday at 3:00 pm', True),
    (PM, 'Tuesday at 3:30 pm', False),
    (PM, 'Tuesday at 15:30', False),
    # A quote that names two different times states neither.
    (PM, 'Tuesday at 3 pm, actually 4 pm', False),
    (PM, 'Tuesday at 4 pm, no, 3 pm', False),
    (PM, 'Tuesday at 3:00, sorry, 3:30 pm', False),
    (AM, 'Tuesday at 3 am, I mean 4 am', False),
    (PM, 'Tuesday at 3 pm, yes, 3 pm', True),
    (AM, 'Tuesday at 3:15 am', False),          # 3:15 is not 3:00
    (M15, 'Tuesday at 3:20 pm', False),         # 3:20 is not 3:15
    (PM, 'Tuesday at 4 in the afternoon', False),
    # Known limit, pinned so it stays visible: any number that equals the
    # day of the month reads as the day, whatever it counts.
    (PM, '3 pm, we have 15 people', True),
    (T3, '3 pm, 3 pm', True),             # the repeated 3 reads as the 3rd
])
def test_datetime_quote_must_carry_the_value(client, fake, value, quote,
                                             confirmed):
    body = _outcome(client, fake, {'answer_time': value,
                                   'answer_time_quote': quote},
                    ['Sure, ' + quote + ', see you then.'])
    assert ('answer_time' in body['confirmed']) is confirmed
    assert body['evaluation'] == 'evaluated'


def test_flags_are_a_fixed_set(client, fake):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    CallRecord.query.filter_by(action_id=action_id).update({'flags_json': json.dumps(
        {'disclosed_on_voicemail': True, 'injected_key': True,
         'keypad_matches_disclosure': 'yes'})})
    db.session.commit()
    body = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()
    assert body['flags'] == {'disclosed_on_voicemail': True}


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
    # What was observed is the internal secret, not who presented it.
    read = AuditEventRecord.query.filter_by(detail='call record read').one()
    assert read.agent_id == 'internal-secret'


def test_a_refused_call_record_read_leaves_one_audit_event(client, fake,
                                                           monkeypatch):
    """A tenant token sent to the secret-only read is refused and leaves
    one row: outcome failure, a fixed detail, nothing from the request."""
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', INTERNAL)
    action_id = _recorded(client, fake, extracted={}, turns=[])
    token = generate_step_up_token(TENANT)
    agent = 'agent-sentinel-5150'
    before = {r.id for r in AuditEventRecord.query.all()}
    resp = client.get('/r6/actions/%s/call-record' % action_id, headers={
        'X-Tenant-Id': TENANT, 'X-Step-Up-Token': token,
        'Authorization': 'Bearer ' + token, 'X-Agent-Id': agent})
    assert resp.status_code == 403
    db.session.expire_all()
    new = [r for r in AuditEventRecord.query.all() if r.id not in before]
    assert len(new) == 1, [r.detail for r in new]
    row = new[0]
    assert (row.tenant_id, row.event_type, row.outcome, row.detail) == (
        TENANT, 'read', 'failure', 'call record read refused; reason=no-secret')
    assert row.resource_id is None
    stored = ' '.join(str(value) for value in vars(row).values())
    assert not [s for s in (action_id, token, agent) if s in stored]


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


OTHER = 'voice-other-tenant'


def test_both_reads_are_scoped_to_the_tenant(client, fake, monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', INTERNAL)
    action_id = _recorded(client, fake, extracted={}, turns=[])
    outcome = client.get('/r6/actions/%s/outcome' % action_id, headers={
        'X-Tenant-Id': OTHER,
        'X-Step-Up-Token': generate_step_up_token(OTHER)})
    record = client.get('/r6/actions/%s/call-record' % action_id, headers={
        'X-Tenant-Id': OTHER, 'X-Internal-Secret': INTERNAL})
    assert (outcome.status_code, record.status_code) == (404, 404)


def test_unreadable_stored_record_fails_closed(client, fake, monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', INTERNAL)
    action_id = _recorded(client, fake, extracted={}, turns=[])
    CallRecord.query.filter_by(action_id=action_id).update(
        {'transcript_json': '[["callee"]]', 'outcome_json': '[1]'})
    db.session.commit()
    outcome = client.get('/r6/actions/%s/outcome' % action_id,
                         headers=_tenant_token())
    record = client.get('/r6/actions/%s/call-record' % action_id, headers={
        'X-Tenant-Id': TENANT, 'X-Internal-Secret': INTERNAL})
    for resp in (outcome, record):
        assert resp.status_code == 422
        assert resp.get_json() == {
            'error': 'The call record could not be read'}


def _row_with(payload):
    """An executing call with its own sealed payload."""
    action = ProposedAction(tenant_id=TENANT, kind='delegated-call',
                            payload=payload)
    db.session.add(action)
    db.session.commit()
    ProposedAction.query.filter_by(id=action.id).update(
        {'status': 'executing', 'external_ref': 'fake_ref_1',
         'attempt_id': 'a-1'}, synchronize_session=False)
    db.session.commit()
    return action.id


@pytest.mark.parametrize('change,evaluation', [
    ({'outcome_fields': []}, 'no_fields_declared'),
    ({'playbook': {'id': 'office-info', 'version': 99}},
     'playbook_version_mismatch'),
    ({}, 'evaluated'),
])
def test_outcome_says_which_case_applies(client, fake, change, evaluation):
    from tests.actions.test_delegated_call_rail import _sealed_payload
    action_id = _row_with(dict(_sealed_payload(), **change))
    raw = json.dumps({'provider_ref': 'fake_ref_1', 'action_id': action_id,
                      'tenant_id': TENANT,
                      'terminal': True, 'disposition': 'human',
                      'turns': [['callee', 'Yes, we are open.']],
                      'extracted': {'answer_given': True,
                                    'answer_given_quote': 'yes'}}).encode()
    assert _post(client, fake, raw).status_code == 200
    body = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token()).get_json()
    assert body['evaluation'] == evaluation
    assert ('answer_given' in body['confirmed']) is (evaluation == 'evaluated')


# --- the signed tenant binds; the callee's zone; copies agree with owners --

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


def test_aware_value_is_read_in_the_callee_zone(client, fake):
    """20:00 UTC is 15:00 in the contact's zone (America/New_York): the
    callee's "3 pm" states it, and the value comes back in that zone."""
    body = _outcome(client, fake, {'answer_time': '2026-12-15T20:00:00+00:00',
                                   'answer_time_quote': 'Tuesday at 3 pm'},
                    ['Sure, Tuesday at 3 pm, see you then.'])
    assert body['confirmed'] == {'answer_time': '2026-12-15T15:00:00-05:00'}


#: The owners of the two copies below are due by this day. Past it, a guard
#: whose owner is still missing fails rather than skips, so a copy cannot
#: outlive its owner landing under another name.
OWNERS_DUE = date(2027, 2, 15)


def _owner_missing(issue):
    if date.today() > OWNERS_DUE:
        pytest.fail('%s: the owner has not landed by %s. Point this guard at '
                    'it, or move OWNERS_DUE with a reason.' % (issue, OWNERS_DUE))
    pytest.skip('owner has not landed (%s)' % issue)


def test_copied_common_types_name_the_playbook_fields():
    """Live today: the copy's field names are the playbook module's."""
    from r6.actions import playbooks
    from r6.actions.call_routes import _COMMON_TYPES
    assert tuple(_COMMON_TYPES) == playbooks.COMMON_OUTCOME_FIELDS


def test_copied_common_types_agree_with_their_owner():
    """#1258: the playbook module will own these types."""
    from r6.actions import playbooks
    from r6.actions.call_routes import _COMMON_TYPES
    owner = getattr(playbooks, 'COMMON_OUTCOME', None)
    if owner is None:
        _owner_missing('#1258')
    assert _COMMON_TYPES == {name: kind for name, (kind, _values)
                             in owner.items()}


def test_copied_verdict_state_agrees_with_its_owner():
    """#1256: the state module will own verdict_state. A definition anywhere
    else in r6/ means it landed under another name, which fails at once."""
    from r6.actions import state, verdicts
    if not hasattr(state, 'verdict_state'):
        root = Path(verdicts.__file__).resolve().parents[1]
        elsewhere = [str(p) for p in root.rglob('*.py')
                     if p.name != 'verdicts.py' and any(
                         isinstance(node, ast.FunctionDef)
                         and node.name == 'verdict_state'
                         for node in ast.walk(ast.parse(p.read_text())))]
        assert not elsewhere, ('verdict_state landed outside r6.actions.state;'
                               ' point this guard at it: %s' % elsewhere)
        _owner_missing('#1256')
    assert state.NEVER_COMPLETES == verdicts.NEVER_COMPLETES
    for kind in ('delegated-call', 'sms'):
        for status in ('completed', 'needs_review', 'failed'):
            assert (state.verdict_state(kind, status)
                    == verdicts.verdict_state(kind, status))
