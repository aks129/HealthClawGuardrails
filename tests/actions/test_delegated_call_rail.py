"""The delegated-call rail: the voice-provider adapter, its executor, the
call record and reconcile.

Every call goes through the fake adapter; no test can dial. Rows of this
kind are made by widening VALID_KINDS for the test, because the builder that
proposes them is a separate change.

Every test names the mutation that turns it red; the harness that ran them
asserts each replacement applies exactly once. Run with
PYTHONDONTWRITEBYTECODE=1 and a purged __pycache__.
  1  leave the tenant out of place_call's metadata -> ..._exactly_the_sealed_fields
     (This row was "add a tenant field": the pin once kept the tenant id from
     the provider. It moved on purpose when the webhook was added, which
     refuses a signed event whose tenant is not the action's. The tenant id
     is now sent, beside the sealed texts.)
  2  send '' instead of the voicemail message      -> ..._exactly_the_sealed_fields
  3  outcome = event.extracted in reconcile        -> ..._fixed_code_not_provider_text
  4  delete the call-ended audit write             -> ..._fixed_code_not_provider_text
  5  auto-fail a silent call in reconcile          -> ..._silent_call_past_limit_...
  6  drop the max_duration + grace gate            -> ..._inside_the_limit_is_left_alone
  7  default PUBLIC_BASE_URL to production         -> ..._without_public_base_url_...
  8  drop call_records from the purge list         -> ..._purge_removes_call_records
  9  register without checking VOICE_PROVIDER      -> ..._unregistered_without_a_provider
  10 drop the production refusal in fake preflight -> ..._fake_refuses_in_production
  11 drop the unique constraint on action_id       -> ..._duplicate_lookup_is_tenant_scoped
  12 drop the action-id term of the reconcile guard -> ..._another_action_is_not_recorded
  13 drop the provider-ref term                    -> ..._for_another_call_is_not_recorded
  14 drop the terminal term                        -> ..._non_terminal_event_after_grace_...
  15 report a transport error as never sent        -> ..._is_outcome_unknown
  16 hmac.compare_digest on the given signature    -> ..._its_own_signature_...
  17 drop the fixed code from a failed reconcile   -> ..._no_answer_reconciles_to_failed
  18 drop the fake's timestamp tolerance           -> ..._refuses_a_stale_timestamp
  19 isdigit() without isascii() in the fake       -> ..._non_ascii_timestamp
  20 map 'human' to completed                      -> ..._no_disposition_ends_completed
  21 an unknown disposition keeps its own text     -> ..._unknown_disposition_is_unknown
  22 redial from reconcile                         -> ..._never_redials
  23 swallow an IntegrityError                     -> ..._an_integrity_error_raises
  24 filter the duplicate lookup by action only    -> ..._duplicate_lookup_is_tenant_scoped
  25 accept a bool duration limit                  -> ..._validate_rejects[limit_bool]
  26 accept an empty provider_ref                  -> ..._empty_provider_ref_...
  27 one reason code for every unconfigured cause  -> ..._each_unconfigured_cause_is_logged
  28 skip the adapter check in reconcile           -> ..._reconcile_without_an_adapter_...
  29 keep an aware datetime from parse_event       -> ..._parse_event_stores_naive_utc
  30 auto-name the unique constraint in the model  -> ..._constraint_matches_the_migration
  31 rebuild the schema from field names           -> ..._exactly_the_sealed_fields
  32 drop the outcome_schema check from validate    -> ..._validate_rejects[no_schema]
  33 drop the value-type clause                    -> ..._validate_rejects[schema_field_unknown_type]
  34 drop the enum-values clause                   -> ..._validate_rejects[schema_enum_empty_values]
  35 drop the names-agree check                    -> ..._validate_rejects[schema_pair_renamed]
  36 drop the str check on the paired name         -> ..._validate_rejects[schema_pair_name_not_text]
     (red by TypeError: every clause runs, so each must be total)
  37 accept any text as a value type               -> ..._validate_rejects[schema_field_unknown_type]
  38 accept non-text enum values                   -> ..._validate_rejects[schema_enum_value_not_text]
  39 compare value names as sets, not in order     -> ..._validate_rejects[schema_pairs_reordered]
  40 allow 'string' on a value field               -> ..._validate_rejects[schema_bool_typed_string]
  41 drop the pairing check                        -> ..._validate_rejects[schema_quote_misplaced]
  42 drop the quote's string-type clause           -> ..._validate_rejects[schema_quote_not_string]
  43 drop the length check                         -> ..._validate_rejects[schema_last_quote_missing]
  44 key-set helper always passes                  -> ..._validate_rejects[schema_values_on_bool]
  45 drop the quote's key-set check                -> ..._validate_rejects[schema_quote_unknown_key]
  46 drop the closed-tenant check                  -> ..._no_call_text_in_a_closed_tenant[True]
"""
import json
import logging
import time
import types
from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from models import db
from tests.call_playbook_helpers import person_office_info
from r6.actions import errors, models as action_models, voice
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.models import ProposedAction, _utcnow
from r6.actions.playbooks import load_all, outcome_schema
from r6.actions.playbooks.render import render_call_script
from r6.actions.rails import delegated_call, register_all
from r6.actions.registry import _REGISTRY, get_executor
from r6.actions.voice import CallEvent
from r6.actions.voice.fake import FakeVoiceProvider
from r6.fasten.models import TenantClosure

TENANT = 'test-tenant'
OPS_SECRET = 'delegated-call-ops-secret'
SENTINEL = 'ZQSENTINEL take two tablets'
PHONE = '+14125550177'


def _sealed_payload():
    """A payload in the sealed shape, built from the real renderer."""
    script = render_call_script(
        person_office_info(), contact_label='Northside Family Practice',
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
        'outcome_schema': outcome_schema(load_all()['office-info']),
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
        'outcome_schema': payload['outcome_schema'],
        'max_duration_s': 600,
        'metadata': {'action_id': 'act-1', 'attempt_id': 'attempt-1',
                     'tenant_id': TENANT},
        'idempotency_key': 'attempt-1',
    }
    # The full sealed schema: types, enum values and quote siblings.
    by_name = {f['name']: f for f in sent['outcome_schema']['fields']}
    assert by_name['reached'] == {
        'name': 'reached', 'type': 'enum',
        'values': ['human', 'voicemail', 'ivr', 'none']}
    assert by_name['answer_time'] == {'name': 'answer_time',
                                      'type': 'datetime'}
    assert by_name['answer_time_quote'] == {'name': 'answer_time_quote',
                                            'type': 'string'}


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


def _close_tenant():
    db.session.add(TenantClosure(tenant_id=TENANT))
    db.session.commit()


def _assert_call_text_stored(action_id, stored):
    """The call's record exists with its disposition. What was said is in it
    only when `stored`; otherwise in no column of the record, the action or
    the audit trail."""
    from r6.models import AuditEventRecord
    record = CallRecord.query.filter_by(action_id=action_id).one()
    assert (record.tenant_id, record.disposition) == (TENANT, 'human')
    assert db.session.get(ProposedAction, action_id).status == 'needs_review'
    audits = AuditEventRecord.query.filter_by(resource_id=action_id).all()
    assert sum((a.detail or '').startswith('call ended; disposition=human')
               for a in audits) == 1
    if stored:
        assert SENTINEL in record.transcript_json
        assert SENTINEL in record.outcome_json
        return
    assert (record.transcript_json, record.outcome_json) == ('[]', '{}')
    for row in [record, db.session.get(ProposedAction, action_id), *audits]:
        for column in row.__table__.columns:
            assert SENTINEL not in str(getattr(row, column.key)), column.key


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
    # Stored here; see test_only_two_modules_touch_the_call_text.
    assert SENTINEL in record.transcript_json
    ended = AuditEventRecord.query.filter(
        AuditEventRecord.resource_id == action_id,
        AuditEventRecord.detail.like('call ended;%')).all()
    assert len(ended) == 1
    assert 'disposition=human' in ended[0].detail
    details = [a.detail or '' for a in AuditEventRecord.query.all()]
    assert details and not any(SENTINEL in d for d in details)
    assert fake.placed == []   # reconcile never redials


@pytest.mark.parametrize('closed', [True, False])
def test_reconcile_keeps_no_call_text_in_a_closed_tenant(
        client, rail, fake, monkeypatch, closed):
    """The person disconnects while the call is out (#1264)."""
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended(action_id)
    if closed:
        _close_tenant()
    _reap(client, monkeypatch)
    _assert_call_text_stored(action_id, stored=not closed)


def test_no_answer_reconciles_to_failed(client, rail, fake, monkeypatch):
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended(action_id, disposition='no_answer')
    _reap(client, monkeypatch)
    row = db.session.get(ProposedAction, action_id)
    assert (row.status, row.outcome_summary) == ('failed', 'no_answer')


def test_silent_call_past_limit_and_grace_needs_review_and_never_redials(client, rail, fake,
                                                       monkeypatch):
    action_id = _row(age=timedelta(seconds=600) + timedelta(minutes=11))
    _reap(client, monkeypatch)   # fake.calls is empty: the provider is silent
    row = db.session.get(ProposedAction, action_id)
    assert row.status == 'needs_review'
    assert json.loads(row.outcome_summary) == {'reason': 'reconcile_unreachable'}
    assert fake.placed == []   # never redialled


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
    from r6.models import AuditEventRecord
    assert AuditEventRecord.query.filter(
        AuditEventRecord.resource_id == action_id,
        AuditEventRecord.detail.like('call ended;%')).count() == 1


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


# --- each branch on its own -----------------------------------------------

def _without(path):
    def edit(payload):
        *parents, leaf = path
        target = payload
        for key in parents:
            target = target[key]
        target.pop(leaf)
    return edit


def _setting(path, value):
    def edit(payload):
        *parents, leaf = path
        target = payload
        for key in parents:
            target = target[key]
        target[leaf] = value
    return edit


def _schema_field(name, change):
    """Change one field of the sealed schema, found by name, leaving every
    other check passing."""
    def edit(payload):
        field = next(f for f in payload['outcome_schema']['fields']
                     if f['name'] == name)
        change(field)
    return edit


def _drop_schema_pair(name):
    """Remove a field and its quote from the schema only, so the schema's
    names disagree with outcome_fields while every field stays well typed."""
    def edit(payload):
        schema = payload['outcome_schema']
        schema['fields'] = [f for f in schema['fields']
                            if f['name'] not in (name, name + '_quote')]
    return edit


def _schema_fields(change):
    """Rewrite the sealed schema's field list, leaving every other check
    passing."""
    def edit(payload):
        schema = payload['outcome_schema']
        schema['fields'] = change(schema['fields'])
    return edit


def _named(fields, name):
    return next(i for i, f in enumerate(fields) if f['name'] == name)


def _swap(fields, a, b):
    """Swap the fields at two positions."""
    fields = list(fields)
    fields[a], fields[b] = fields[b], fields[a]
    return fields


def _set_pair(name, value, quote):
    """Replace the field `name` and its quote, keeping the length."""
    def change(fields):
        i = _named(fields, name)
        return fields[:i] + [value, quote] + fields[i + 2:]
    return _schema_fields(change)


def _swap_pairs(fields):
    """The first two value-and-quote pairs in the other order: every quote
    still follows its own field, but the names are out of plan order."""
    return fields[2:4] + fields[0:2] + fields[4:]


@pytest.mark.parametrize('edit', [
    _setting(('plan_version',), 2),
    _without(('contact',)),
    _setting(('contact', 'phone_e164'), ''),
    _setting(('first_message',), ''),
    _setting(('agent_prompt',), ''),
    _setting(('voicemail_message',), ''),
    _setting(('outcome_fields',), 'reached'),
    _setting(('outcome_fields',), ['reached', 3]),
    _without(('outcome_schema',)),
    _setting(('outcome_schema', 'fields'), ['reached']),
    _schema_field('answer_given', lambda f: f.pop('type')),
    _schema_field('answer_given', lambda f: f.update(type='banana')),
    _schema_field('answer_given', lambda f: f.update(name='')),
    _schema_field('answer_given_quote', lambda f: f.pop('name')),
    _schema_field('reached', lambda f: f.pop('values')),
    _schema_field('reached', lambda f: f.update(values=[])),
    _schema_field('reached', lambda f: f.update(values=['human', ''])),
    _schema_field('reached', lambda f: f.update(values=['human', 3])),
    _drop_schema_pair('answer_time'),
    _schema_field('reached', lambda f: f.update(type='string')),
    _schema_field('answer_given', lambda f: f.update(type='string')),
    _schema_field('answer_given_quote', lambda f: f.update(type='bool')),
    _schema_fields(lambda fs: [f for f in fs
                               if not f['name'].endswith('_quote')]),
    _schema_fields(lambda fs: fs[:-1]),
    _schema_fields(lambda fs: _swap(fs, _named(fs, 'answer_given_quote'),
                                    _named(fs, 'answer_time_quote'))),
    _schema_fields(lambda fs: fs + [{'name': 'follow_up_quote',
                                     'type': 'string'}]),
    _schema_fields(_swap_pairs),
    _schema_field('answer_given', lambda f: f.update(name=3)),
    _set_pair('answer_given', {'name': 3, 'type': 'bool'},
              {'name': '3_quote', 'type': 'string'}),
    _set_pair('answer_given', None, None),
    _set_pair('answer_given', {'name': 'renamed', 'type': 'bool'},
              {'name': 'renamed_quote', 'type': 'string'}),
    _schema_field('business_confirmed', lambda f: f.update(values=['yes'])),
    _schema_field('answer_given', lambda f: f.update(note='x')),
    _schema_field('answer_given_quote', lambda f: f.update(note='x')),
    _setting(('outcome_schema', 'fields'), []),
    _setting(('limits', 'max_duration_s'), True),
    _setting(('limits', 'max_duration_s'), 0),
    _setting(('limits', 'max_duration_s'), '600'),
    _without(('limits',)),
], ids=['plan_version', 'no_contact', 'no_number', 'no_first_message',
        'no_prompt', 'no_voicemail', 'fields_not_list', 'field_not_text',
        'no_schema', 'schema_field_not_object', 'schema_field_untyped',
        'schema_field_unknown_type', 'schema_field_unnamed',
        'schema_field_no_name', 'schema_enum_no_values',
        'schema_enum_empty_values', 'schema_enum_blank_value',
        'schema_enum_value_not_text',
        'schema_names_disagree', 'schema_value_typed_string',
        'schema_bool_typed_string',
        'schema_quote_not_string', 'schema_quotes_missing',
        'schema_last_quote_missing', 'schema_quote_misplaced',
        'schema_extra_quote', 'schema_pairs_reordered',
        'schema_name_not_text', 'schema_pair_name_not_text',
        'schema_pair_not_objects', 'schema_pair_renamed',
        'schema_values_on_bool', 'schema_value_unknown_key',
        'schema_quote_unknown_key', 'schema_empty',
        'limit_bool', 'limit_zero', 'limit_text', 'no_limits'])
def test_validate_rejects(rail, fake, edit):
    payload = _sealed_payload()
    assert rail.validate(payload) == []
    edit(payload)
    assert rail.validate(payload) == [errors.PAYLOAD_INVALID]
    result = rail.execute(_action(payload=payload))
    assert result.error == errors.PAYLOAD_INVALID
    assert fake.placed == []


def test_empty_provider_ref_is_failed_and_outcome_unknown(rail, fake):
    fake.next_ref = ''
    result = rail.execute(_action())
    assert (result.status, result.error, result.outcome_unknown) == (
        'failed', errors.PROVIDER_ERROR, True)


@pytest.mark.parametrize('setup, reason', [
    (lambda mp: mp.delenv('PUBLIC_BASE_URL'), 'no_public_base_url'),
    (lambda mp: mp.setenv('VOICE_PROVIDER', 'no-such-provider'),
     'unknown_provider'),
    (lambda mp: mp.setenv('FLASK_ENV', 'production'), 'preflight_failed'),
])
def test_each_unconfigured_cause_is_logged(rail, fake, monkeypatch, caplog,
                                           setup, reason):
    setup(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=delegated_call.__name__):
        result = rail.execute(_action())
    assert result.error == errors.PROVIDER_NOT_CONFIGURED
    assert fake.placed == []
    assert [r.getMessage() for r in caplog.records] == [
        'delegated-call act-1 not placed: %s' % reason]


def test_reconcile_without_an_adapter_needs_review(client, rail, fake,
                                                   monkeypatch):
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended(action_id)
    monkeypatch.setenv('VOICE_PROVIDER', 'no-such-provider')
    _reap(client, monkeypatch)
    row = db.session.get(ProposedAction, action_id)
    assert json.loads(row.outcome_summary) == {'reason': 'reconcile_unreachable'}
    assert fake.fetched == []


def test_event_for_another_call_is_not_recorded(client, rail, fake,
                                                monkeypatch):
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = _ended(action_id, ref='fake_ref_other')
    _reap(client, monkeypatch)
    row = db.session.get(ProposedAction, action_id)
    assert json.loads(row.outcome_summary) == {'reason': 'reconcile_unreachable'}
    assert CallRecord.query.count() == 0


def test_non_terminal_event_after_grace_needs_review(client, rail, fake,
                                                     monkeypatch):
    action_id = _row(age=timedelta(minutes=30))
    fake.calls['fake_ref_1'] = CallEvent(
        provider_ref='fake_ref_1', metadata_action_id=action_id,
        terminal=False, disposition='human')
    _reap(client, monkeypatch)
    row = db.session.get(ProposedAction, action_id)
    assert json.loads(row.outcome_summary) == {'reason': 'reconcile_unreachable'}
    assert CallRecord.query.count() == 0


def test_no_disposition_ends_completed():
    states = {state for state, _code in voice.DISPOSITIONS.values()}
    assert states == {'needs_review', 'failed'}


def test_unknown_disposition_is_unknown(app, rail):
    assert voice.verdict('Connected; caller said X') == (
        'needs_review', 'call_ended:unknown')
    action_id = _row(age=timedelta(minutes=30))
    action = db.session.get(ProposedAction, action_id)
    event = CallEvent(provider_ref='fake_ref_1', metadata_action_id=action_id,
                      terminal=True, disposition='Connected; caller said X')
    record_terminal_event(action, event, 'fake')
    assert CallRecord.query.one().disposition == 'unknown'


def test_an_integrity_error_raises(app, rail):
    action = db.session.get(ProposedAction, _row(age=timedelta(minutes=30)))
    with pytest.raises(IntegrityError):   # provider is not nullable
        record_terminal_event(action, _ended(action.id), None)


def test_duplicate_lookup_is_tenant_scoped(app, rail):
    """A row for the same action id under another tenant is not this
    tenant's record: the lookup finds nothing of its own and the insert
    collides, so it raises rather than adopt that verdict."""
    action_id = _row(age=timedelta(minutes=30))
    db.session.add(CallRecord(action_id=action_id, tenant_id='other-tenant',
                              provider='fake', disposition='no_answer'))
    db.session.commit()
    with pytest.raises(IntegrityError):
        record_terminal_event(db.session.get(ProposedAction, action_id),
                              _ended(action_id), 'fake')


def test_parse_event_stores_naive_utc():
    body = json.dumps({
        'provider_ref': 'fake_1', 'action_id': 'act-1', 'terminal': True,
        'disposition': 'human', 'started_at': '2026-12-01T10:00:00+02:00',
        'ended_at': '2026-12-01T08:03:04'}).encode()
    event = FakeVoiceProvider().parse_event(body)
    assert event.started_at == datetime(2026, 12, 1, 8, 0, 0)
    assert event.started_at.tzinfo is None
    assert (event.ended_at - event.started_at).total_seconds() == 184


def test_fake_refuses_a_non_ascii_timestamp(monkeypatch):
    provider = FakeVoiceProvider()
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    headers = provider.sign(b'{}')
    headers['x-fake-timestamp'] = '\u00b2'
    assert provider.verify_webhook(headers, b'{}') is False


def test_unique_constraint_matches_the_migration():
    import pathlib
    names = {c.name for c in CallRecord.__table__.constraints
             if c.__class__.__name__ == 'UniqueConstraint'}
    assert names == {'uq_call_records_action_id'}
    migration = pathlib.Path(__file__).resolve().parents[2] / (
        'migrations/versions/0015_call_records.py')
    assert '"uq_call_records_action_id"' in migration.read_text()
