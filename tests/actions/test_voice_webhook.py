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
  write refusals unbounded              -> ..._audited_under_the_client_budget
  ignore transition_action's result     -> ..._settled_action_is_not_advanced, ..._duplicate_...
  accept a 12-hour hour without am/pm   -> ..._datetime_quote_must_carry_the_value
  treat 10 to 12 as 24-hour forms       -> ..._datetime_quote_must_carry_the_value
  drop the minute-token consumption     -> ..._datetime_quote_must_carry_the_value
  drop the minute comparison (on the hour and off it) -> ..._datetime_quote_must_carry_the_value
  drop the tenant filter in the reads   -> ..._outcome_read_is_scoped_to_the_tenant
  read stored JSON without checking it  -> ..._unreadable_stored_record_fails_closed
  evaluate despite a playbook mismatch  -> ..._outcome_says_which_case_applies
  report no fields as evaluated         -> ..._outcome_says_which_case_applies
  drop the other-times check            -> ..._datetime_quote_must_carry_the_value
  skip the callee-zone normalisation    -> ..._aware_value_is_read_in_the_callee_zone
  take the tenant from the body, not the row -> ..._another_tenant_..., ..._no_tenant_...
  drop the tenant cross-check           -> ..._another_tenant_..., ..._no_tenant_..., ..._before_the_deferral
  cross-check the tenant after the deferral -> ..._mismatched_tenant_is_refused_before_the_deferral
  leave the tenant out of place_call    -> test_delegated_call_rail ..._exactly_the_sealed_fields
  accept a negation as a no             -> ..._bool_quote_must_carry_the_value
  drop negations from the turn check    -> ..._bool_quote_must_carry_the_value
  drop the success-path audit row       -> ..._terminal_event_leaves_a_phi_free_audit_event
  audit the 404 miss                    -> ..._a_miss_is_unaudited_and_names_nothing
  echo the action id in the 404         -> ..._a_miss_is_unaudited_and_names_nothing
  land COMMON_OUTCOME beside the copy   -> ..._common_types_copy_does_not_outlive_its_owner
  define the common types again elsewhere -> ..._common_types_copy_does_not_outlive_its_owner
  land state.verdict_state beside the copy -> ..._verdict_state_copy_does_not_outlive_its_owner
  define verdict_state in another module -> ..._verdict_state_copy_does_not_outlive_its_owner
  point the scan at an empty directory  -> both ..._does_not_outlive_its_owner
  drop the issue number from a copy     -> ..._each_copy_names_the_issue_that_folds_it
  drop a field from the copied types    -> ..._common_types_name_the_playbook_fields
  check times and days in the quote only -> ..._datetime_quote_must_carry_the_value
  write the provider's disposition as is -> ..._disposition_reaches_audit_only_as_a_fixed_word
Control that must stay green: "def verdict_state" only in a comment.
"""
import ast
import json
import time
from datetime import timedelta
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


def test_a_provider_disposition_reaches_audit_only_as_a_fixed_word(client,
                                                                     fake):
    """The disposition in the audit detail is one of the fixed set. Free
    text from the provider is written as the fallback word, never as is."""
    action_id = _row(age=timedelta(minutes=1))
    raw = _body(action_id, disposition='Spoke to Jane Roe; ' + SENTINEL)
    assert _post(client, fake, raw).status_code == 200
    row = AuditEventRecord.query.filter_by(resource_id=action_id,
                                           outcome='success').one()
    assert row.detail == 'call ended; disposition=unknown; duration_s=unknown'
    assert not any(SENTINEL in d or 'Jane' in d for d in _details())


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


DATETIME_ROWS = [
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
    # The turn, not only the quote: an extractor that quotes the first half
    # of a correction does not get it confirmed.
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, actually 4 pm.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm. Sorry, 3:30 pm.'),
    (PM, 'Tuesday at 3 pm', False, 'Tuesday at 3 pm, no wait, Wednesday.'),
    (PM, '3 pm on the 15th', False, 'Wednesday, 3 pm on the 15th.'),
    (PM, 'Tuesday at 3 pm', True, 'Yes, Tuesday at 3 pm works, see you.'),
]


@pytest.mark.parametrize('value,quote,confirmed,turn', [
    row if len(row) == 4 else row + (None,) for row in DATETIME_ROWS])
def test_datetime_quote_must_carry_the_value(client, fake, value, quote,
                                             confirmed, turn):
    """turn None wraps the quote in words that state no time or day."""
    if turn is None:
        turn = 'Sure, ' + quote + ', see you then.'
    body = _outcome(client, fake, {'answer_time': value,
                                   'answer_time_quote': quote}, [turn])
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


def test_the_outcome_read_is_scoped_to_the_tenant(client, fake):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    outcome = client.get('/r6/actions/%s/outcome' % action_id, headers={
        'X-Tenant-Id': OTHER,
        'X-Step-Up-Token': generate_step_up_token(OTHER)})
    assert outcome.status_code == 404


@pytest.mark.parametrize('which', ['other-tenant', 'no-such-action'])
def test_a_miss_is_unaudited_and_names_nothing(client, fake, which):
    """The 404 is deliberately unaudited: it writes no row, and its body
    carries nothing stored, neither the action id nor any call text."""
    action_id = _recorded(client, fake,
                          extracted={'notes': SENTINEL},
                          turns=[['callee', SENTINEL]])
    tenant, path_id = ((OTHER, action_id) if which == 'other-tenant'
                       else (TENANT, 'act-missing'))
    before = AuditEventRecord.query.count()
    resp = client.get('/r6/actions/%s/outcome' % path_id, headers={
        'X-Tenant-Id': tenant,
        'X-Step-Up-Token': generate_step_up_token(tenant)})
    assert resp.status_code == 404
    db.session.expire_all()
    assert AuditEventRecord.query.count() == before
    text = resp.get_data(as_text=True)
    assert SENTINEL not in text and action_id not in text


def test_unreadable_stored_record_fails_closed(client, fake):
    action_id = _recorded(client, fake, extracted={}, turns=[])
    CallRecord.query.filter_by(action_id=action_id).update(
        {'transcript_json': '[["callee"]]', 'outcome_json': '[1]'})
    db.session.commit()
    resp = client.get('/r6/actions/%s/outcome' % action_id,
                      headers=_tenant_token())
    assert resp.status_code == 422
    assert resp.get_json() == {'error': 'The call record could not be read'}
    assert 'call outcome read refused; reason=unreadable' in _details()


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


#: The scan below reads every module under r6/. Fewer than this many parsed
#: means it read the wrong place, and a scan of nothing finds no owner.
SCAN_FLOOR = 100
R6 = Path(__file__).resolve().parents[2] / 'r6'


def _defining(root, match):
    """(paths parsed, paths with a node `match` accepts), by an ast walk."""
    parsed, found = [], set()
    for path in sorted(root.rglob('*.py')):
        tree = ast.parse(path.read_text())
        parsed.append(path.resolve())
        if any(match(node) for node in ast.walk(tree)):
            found.add(path.resolve())
    return parsed, found


def _common_types_dict(node):
    return isinstance(node, ast.Dict) and any(
        isinstance(k, ast.Constant) and k.value == 'callee_advised_urgent_care'
        for k in node.keys)


def _verdict_state_def(node):
    return isinstance(node, ast.FunctionDef) and node.name == 'verdict_state'


# The copies below are temporary. These guards are a ratchet, not a clock:
# each passes while its copy is the only definition in r6/, and fails as
# soon as the owner lands, under its expected name or any other, so the
# copy is folded in rather than left beside it.

def test_each_copy_names_the_issue_that_folds_it():
    from r6.actions import call_routes, verdicts
    lines = Path(call_routes.__file__).read_text().splitlines()
    at = next(i for i, line in enumerate(lines)
              if line.startswith('_COMMON_TYPES = '))
    assert '#1258' in lines[at - 1]
    assert '#1251' in verdicts.__doc__ and '#1256' in verdicts.__doc__


def test_copied_common_types_name_the_playbook_fields():
    """Live today: the copy's field names are the playbook module's."""
    from r6.actions import playbooks
    from r6.actions.call_routes import _COMMON_TYPES
    assert tuple(_COMMON_TYPES) == playbooks.COMMON_OUTCOME_FIELDS


def test_the_common_types_copy_does_not_outlive_its_owner():
    """#1258: once the playbook module owns the types, fold this copy in."""
    from r6.actions import call_routes, playbooks
    assert not hasattr(playbooks, 'COMMON_OUTCOME'), (
        '#1258 landed: replace _COMMON_TYPES with playbooks.COMMON_OUTCOME '
        'and delete this guard')
    copy = Path(call_routes.__file__).resolve()
    parsed, found = _defining(R6, _common_types_dict)
    assert len(parsed) > SCAN_FLOOR and copy in found, (len(parsed), found)
    assert found == {copy}, (
        'the common outcome types are defined again; fold the copy into '
        'the owner (#1258): %s' % sorted(map(str, found - {copy})))


def test_the_verdict_state_copy_does_not_outlive_its_owner():
    """#1256: once r6.actions.state owns verdict_state, fold this copy in."""
    from r6.actions import state, verdicts
    assert not hasattr(state, 'verdict_state'), (
        '#1251 landed: use state.verdict_state, delete r6/actions/verdicts.py '
        'and this guard (#1256)')
    copy = Path(verdicts.__file__).resolve()
    parsed, found = _defining(R6, _verdict_state_def)
    assert len(parsed) > SCAN_FLOOR and copy in found, (len(parsed), found)
    assert found == {copy}, (
        'verdict_state is defined again; fold the copy into it (#1256): %s'
        % sorted(map(str, found - {copy})))
