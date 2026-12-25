"""Caller settings: the operator's greeting and voicemail for delegated calls.

One deployment-wide row behind the internal secret. The disclosure is never
a setting, a proposed plan never changes, and nothing submitted is echoed or
audited. Synthetic data only.

MUTATIONS, one per line, each run and caught by the test named (the first
test that goes red under -x; tests/actions/test_caller_settings.py unless
another file is named). 70 run, all caught; 1 control green.

The guard code:
  greeting placed before the disclosure        -> ..._defaults_render_byte_identical_to_the_constants
  propose stops reading the settings           -> ..._a_proposed_plan_keeps_its_words
  a save rewrites proposed plans' payloads     -> ..._a_proposed_plan_keeps_its_words
  placeholder count `!= 1` -> `< 1`            -> test_greeting_rules
  drop the no-other-braces check               -> test_greeting_rules
  isnumeric -> ASCII digits only               -> test_voicemail_rules
  let `true` pass as a version                 -> test_request_rules
  skip the early version compare               -> ..._a_stale_version_is_a_conflict
  CAS update without the version filter        -> ..._lost_the_race
  accept unknown setting keys                  -> ..._unknown_keys_are_refused_unnamed
  drop the no-secret refusal audit             -> ..._refusals_are_audited_without_a_tenant
  open the gate when no secret is set          -> ..._refusals_are_audited_without_a_tenant
  accept a tenant step-up token at the gate    -> ..._a_tenant_token_of_any_scope_is_refused
  put the text in the save's audit detail      -> ..._a_save_is_audited_by_field_and_version
  audit the save under the operator's id       -> ..._a_save_is_audited_by_field_and_version
  drop the updated_by charset check            -> test_request_rules
  preview stores a row                         -> ..._preview_stores_nothing (run alone;
                                                  under -x the console-headers test goes
                                                  red first, through the row it leaves)
  substitute twice (re-expand a value)         -> ..._substitution_is_literal
  opening_line skips the greeting check        -> ..._render_refuses_a_bad_setting_handed_in
  render skips the voicemail check             -> ..._render_refuses_a_bad_setting_handed_in
  allow separator and control categories       -> test_greeting_rules
  drop the blank-symbol refusal                -> test_greeting_rules
  drop the surrounding-space rule              -> test_greeting_rules
  limit `>` -> `>=`                            -> ..._a_greeting_of_exactly_the_limit_is_saved
  disclosure hand-copied, drifted from OPENING -> ..._shapes_and_texts_are_the_shipped_ones
  propose skips the stored-settings check      -> ..._a_stored_setting_that_fails_is_refused_by_name
  drop the save-history row                    -> ..._each_save_is_recorded_without_its_text
  drop caller_settings from
    register_model_metadata                    -> ..._a_fresh_process_registers_the_tables
  migration width drifts from the constant     -> ..._the_columns_are_as_wide_as_the_limits
  greeting skips the denies_ai check           -> ..._a_greeting_that_denies_being_an_ai_is_refused
  voicemail skips the denies_ai check          -> ..._a_voicemail_that_denies_being_an_ai_is_refused
  match without the end-of-phrase break        -> ..._a_phrase_inside_a_longer_word_is_not_a_denial
  match without the start-of-phrase break      -> ..._a_phrase_inside_a_longer_word_is_not_a_denial
  no NFKC fold                                 -> ..._a_greeting_that_denies_being_an_ai_is_refused
  no case fold                                 -> ..._a_greeting_that_denies_being_an_ai_is_refused
  combining marks kept                         -> ..._a_phrase_inside_a_longer_word_is_not_a_denial
  punctuation kept in the letter run           -> ..._a_greeting_that_denies_being_an_ai_is_refused
  voicemail line without the prefix            -> ..._defaults_render_byte_identical_to_the_constants
  voicemail prefix hand-copied, drifted        -> ..._shapes_and_texts_are_the_shipped_ones
  GET drops voicemail_prefix from `fixed`      -> ..._shapes_and_texts_are_the_shipped_ones
  a 400 refusal leaves no audit row            -> ..._every_refusal_with_the_secret_is_audited_once
  a 422 refusal leaves no audit row            -> ..._every_refusal_with_the_secret_is_audited_once
  a 409 refusal leaves no audit row            -> ..._a_stale_version_is_a_conflict
  drop the red-flag screen at save             -> ..._the_red_flag_screen_runs_at_save
  drop the red-flag screen from the
    stored-settings check                      -> ..._a_stored_text_the_screen_refuses_is_the_operators
  use stored values without checking them      -> ..._a_bad_stored_text_is_named_not_used
  TENANT_SOURCE_KINDS loses an entry           -> ..._every_tenant_source_the_kernel_knows_is_classified
  TenantSource gains a member (r6/access.py)   -> ..._every_tenant_source_the_kernel_knows_is_classified
  the secret check accepts any value           -> tests/test_write_guard_matrix.py
                                                  (the wrong-secret probe's audit detail)
  drop the history-conflict log line           -> ..._a_history_that_outlived_its_row_says_so
  the card drops the voicemail line            -> ..._the_card_shows_the_operator_words_verbatim
  drop the tenant-credential check at the gate -> ..._a_tenant_credential_is_refused_even_with_the_secret
  a tenant-credential refusal leaves no row    -> ..._a_tenant_credential_is_refused_even_with_the_secret
  X-Step-Up-Token left out of the header list  -> ..._a_tenant_credential_is_refused_even_with_the_secret
  Authorization left out of the header list    -> ..._a_tenant_credential_is_refused_even_with_the_secret
  X-Tenant-Id left out of the header list      -> ..._a_tenant_credential_is_refused_even_with_the_secret
  the SHARP header left out of the header list -> ..._a_tenant_credential_is_refused_even_with_the_secret
  the session tenant not checked               -> ..._a_tenant_credential_is_refused_even_with_the_secret
  the query keys not checked                   -> ..._a_tenant_credential_is_refused_even_with_the_secret
  the body keys not checked                    -> ..._a_tenant_credential_is_refused_even_with_the_secret

The standards text (.github/REVIEW_STANDARDS.md), restored after each:
  reword condition (a) of the third exception  -> tests/test_standard_4_exception_is_pinned.py
  reword condition (c)                         -> tests/test_standard_4_exception_is_pinned.py
  reword condition (d)                         -> tests/test_standard_4_exception_is_pinned.py
  reword the third exception's heading         -> tests/test_standard_4_exception_is_pinned.py
  add a condition (f)                          -> tests/test_standard_4_exception_is_pinned.py
  delete standard 6's caller-settings note     -> tests/test_standard_4_exception_is_pinned.py

The guides:
  CONTRIBUTING.md "Three" -> "Two"             -> tests/test_standard_4_exception_is_pinned.py
  CONTRIBUTING.md drops the caller settings    -> tests/test_standard_4_exception_is_pinned.py
  development.md replaces the third bullet     -> tests/test_standard_4_exception_is_pinned.py
  development.md drops the standard 4 pointer  -> tests/test_standard_4_exception_is_pinned.py

GREEN, by construction: a disclosure hand-copied identically to today's
OPENING. It is the same value, so no test can see it today. The guard is
the import-time check that OPENING ends with the greeting, plus the test
that OPENING == DISCLOSURE + ' ' + greeting: an OPENING edit that leaves a
hand copy behind turns that red.
"""

import json
import logging
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from models import db
from r6.actions import calls
from r6.actions import caller_settings as cs
from r6.actions.contacts import DelegationContact
from r6.actions.facts import DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.playbooks.render import (CALL_RULES, SERVICE_CALL_RULES,
                                         DEFAULT_GREETING_BODY,
                                         DEFAULT_VOICEMAIL_BODY, DISCLOSURE,
                                         OPENING, VOICEMAIL_MESSAGE,
                                         VOICEMAIL_PREFIX, RenderError,
                                         opening_line, render_call_script)
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token
from tests.call_playbook_helpers import (person_office_info,
                                         playbooks_with_person_office_info)

SECRET = 'caller-settings-test-secret'
URL = '/r6/admin/caller-settings'
SENTINEL = 'Zqxv'      # in every refused text: it must never come back
NAME = 'Sentinelle'
LABEL = 'Corner Sentinel Pharmacy'
GREETING = 'Hello, I am phoning for {name}. Is this {label}?'
VOICEMAIL = 'Sorry to miss you. Goodbye for now.'
FIXED = {'disclosure': DISCLOSURE, 'voicemail_prefix': VOICEMAIL_PREFIX,
         'call_rules': CALL_RULES,
         'service_call_rules': SERVICE_CALL_RULES}
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    # office-info ships service-identified; these tests cover the
    # person-identified path (tests/call_playbook_helpers.py).
    monkeypatch.setattr(calls, 'PLAYBOOKS',
                        playbooks_with_person_office_info())


H = {'X-Internal-Secret': SECRET}


def _put(client, settings, version=0, **extra):
    body = dict({'version': version, 'settings': settings,
                 'updated_by': 'op-7'}, **extra)
    return client.put(URL, headers=H, json=body)


def _audit_rows(app):
    with app.app_context():
        return [(r.tenant_id, r.outcome, r.detail, r.agent_id) for r in
                AuditEventRecord.query.filter_by(tenant_id=None)
                .order_by(AuditEventRecord.recorded.asc()).all()]


# --- defaults and the fixed disclosure ------------------------------------

def test_with_nothing_saved_the_shapes_and_texts_are_the_shipped_ones(client):
    body = client.get(URL, headers=H).get_json()
    assert body == {
        'settings': {'greeting_body': DEFAULT_GREETING_BODY,
                     'voicemail_message': DEFAULT_VOICEMAIL_BODY},
        'defaults': {'greeting_body': DEFAULT_GREETING_BODY,
                     'voicemail_message': DEFAULT_VOICEMAIL_BODY},
        'fixed': FIXED,
        'limits': {'greeting_body_max': 200, 'voicemail_max': 200},
        'version': 0, 'updated_at': None}
    assert OPENING == DISCLOSURE + ' ' + DEFAULT_GREETING_BODY
    assert VOICEMAIL_MESSAGE == VOICEMAIL_PREFIX + ' ' + DEFAULT_VOICEMAIL_BODY
    assert VOICEMAIL_PREFIX == 'Hello, this is an AI assistant.'
    assert DISCLOSURE == ('Hi, this is an AI assistant, and this call is '
                          'being recorded and transcribed.')


def test_the_defaults_render_byte_identical_to_the_constants():
    """Unset settings change nothing: the opening is OPENING filled as it
    always was, and the voicemail is the constant."""
    kwargs = dict(contact_label=LABEL, callee_kind='pharmacy',
                  facts={'preferred_name': NAME,
                         'callback_phone': '+14125550177'},
                  stated={'topic': 'hours'})
    shipped = render_call_script(person_office_info(), **kwargs)
    explicit = render_call_script(person_office_info(),
                                  greeting_body=DEFAULT_GREETING_BODY,
                                  voicemail_message=DEFAULT_VOICEMAIL_BODY,
                                  **kwargs)
    assert shipped.first_message == OPENING.format(name=NAME, label=LABEL)
    assert shipped.voicemail_message == VOICEMAIL_MESSAGE
    assert explicit == shipped


@pytest.mark.parametrize('greeting', [
    GREETING,
    '{label}? This is for {name}.',
    '{name} {label}',
])
def test_the_disclosure_is_first_whatever_the_greeting(client, greeting):
    """No field reaches the disclosure: it opens every first message, once,
    unedited, and the greeting follows after one space."""
    preview = client.post(URL + '/preview', headers=H,
                          json={'settings': {'greeting_body': greeting}})
    first = preview.get_json()['first_message']
    filled = greeting.replace('{name}', cs.SAMPLE_NAME).replace(
        '{label}', cs.SAMPLE_LABEL)
    assert first == DISCLOSURE + ' ' + filled
    assert first.index(DISCLOSURE) == 0
    assert opening_line(greeting, name=NAME, label=LABEL).startswith(
        DISCLOSURE + ' ')


@pytest.mark.parametrize('settings', [
    {'disclosure': 'Hello.'}, {'call_rules': 'None.'},
    {'opening': 'Hello {name} {label}'}, {'first_message': 'Hi.'}])
def test_unknown_keys_are_refused_unnamed(client, settings):
    """Nothing but the two texts is settable, and a refused key is not
    repeated back."""
    for resp in (_put(client, settings),
                 client.post(URL + '/preview', headers=H,
                             json={'settings': settings})):
        assert resp.status_code == 422
        assert resp.get_json() == {'errors': [{
            'field': None, 'code': 'unknown_field',
            'message': cs.MESSAGES['unknown_field']}]}
    fixed = client.get(URL, headers=H).get_json()['fixed']
    assert fixed == FIXED


# --- validation -----------------------------------------------------------

def _refused(client, settings, field, code):
    resp = _put(client, settings)
    assert resp.status_code == 422, resp.get_data(as_text=True)
    assert resp.get_json() == {'errors': [{
        'field': field, 'code': code, 'message': cs.MESSAGES[code]}]}
    assert SENTINEL not in resp.get_data(as_text=True)
    assert client.get(URL, headers=H).get_json()['version'] == 0


@pytest.mark.parametrize('value, code', [
    (SENTINEL + ' for {name}.', 'placeholders'),
    (SENTINEL + ' at {label}.', 'placeholders'),
    (SENTINEL + ' {name} {name} {label}', 'placeholders'),
    (SENTINEL + ' {name} {label} {label}', 'placeholders'),
    (SENTINEL + ' {name} {label} {x}', 'placeholders'),
    (SENTINEL + ' {name} {label} }', 'placeholders'),
    (SENTINEL + ' {{name}} {label}', 'placeholders'),
    (SENTINEL + ' {name!r} {label}', 'placeholders'),
    (SENTINEL + ' {name.__class__} {name} {label}', 'placeholders'),
    (SENTINEL + ' {name} {label}' + 'a' * 200, 'too_long'),
    (SENTINEL + ' {name}\n{label}', 'invalid_characters'),
    (SENTINEL + ' {name}\t{label}', 'invalid_characters'),
    (SENTINEL + ' {name}\u200b {label}', 'invalid_characters'),
    (SENTINEL + ' {name}\u202e {label}', 'invalid_characters'),
    (SENTINEL + ' {name}\u3164 {label}', 'invalid_characters'),
    (SENTINEL + ' {name}\u2028{label}', 'invalid_characters'),
    (SENTINEL + ' {name}\u2800 {label}', 'invalid_characters'),
    (SENTINEL + ' {name}\U0001d159 {label}', 'invalid_characters'),
    (' ' + SENTINEL + ' {name} {label}', 'surrounding_space'),
    ('', 'required'), ('   ', 'required'), (7, 'required'),
])
def test_greeting_rules(client, value, code):
    _refused(client, {'greeting_body': value}, 'greeting_body', code)


def test_a_greeting_of_exactly_the_limit_is_saved(client):
    value = '{name} {label} ' + 'a' * (200 - 15)
    assert len(value) == 200
    assert _put(client, {'greeting_body': value}).status_code == 200


@pytest.mark.parametrize('value, code', [
    (SENTINEL + ' call 5.', 'digits'),
    (SENTINEL + ' call \u0665.', 'digits'),       # Arabic-Indic five
    (SENTINEL + ' call \uff15.', 'digits'),       # fullwidth five
    (SENTINEL + ' call \u00b2.', 'digits'),       # superscript two
    (SENTINEL + ' for {name}.', 'braces'),
    (SENTINEL + ' }', 'braces'),
    (SENTINEL + ' ' + 'a' * 200, 'too_long'),
    (SENTINEL + '\nGoodbye.', 'invalid_characters'),
    (SENTINEL + ' \u200bGoodbye.', 'invalid_characters'),
    (SENTINEL + ' ', 'surrounding_space'),
    ('', 'required'), (5, 'required'),
])
def test_voicemail_rules(client, value, code):
    _refused(client, {'voicemail_message': value}, 'voicemail_message', code)


@pytest.mark.parametrize('body, field, code', [
    ({'version': True}, None, 'invalid_version'),
    ({'version': -1}, None, 'invalid_version'),
    ({'version': '0'}, None, 'invalid_version'),
    ({'version': None}, None, 'invalid_version'),
    ({'updated_by': ''}, None, 'invalid_updated_by'),
    ({'updated_by': None}, None, 'invalid_updated_by'),
    ({'updated_by': 7}, None, 'invalid_updated_by'),
    ({'updated_by': 'a' * 65}, None, 'invalid_updated_by'),
    ({'updated_by': SENTINEL + '@example.test'}, None, 'invalid_updated_by'),
    ({'updated_by': SENTINEL + ' Sample'}, None, 'invalid_updated_by'),
    ({'updated_by': SENTINEL + '\u200b'}, None, 'invalid_updated_by'),
    ({'settings': [SENTINEL]}, None, 'invalid_settings'),
    ({'settings': None}, None, 'invalid_settings'),
    ({SENTINEL: 1}, None, 'unknown_field'),
])
def test_request_rules(client, body, field, code):
    full = dict({'version': 0, 'settings': {}, 'updated_by': 'op-7'}, **body)
    resp = client.put(URL, headers=H, json=full)
    assert resp.status_code == 422
    assert resp.get_json() == {'errors': [{
        'field': field, 'code': code, 'message': cs.MESSAGES[code]}]}
    assert SENTINEL not in resp.get_data(as_text=True)


@pytest.mark.parametrize('updated_by', [
    'op-7', 'acct_9f2c4e1ab07d', 'a' * 64])
def test_an_opaque_operator_id_is_taken(client, updated_by):
    assert _put(client, {}, updated_by=updated_by).status_code == 200


def test_the_console_headers_are_accepted(client):
    """The console sends X-Agent-Id beside the secret on every internal
    call; it is neither required nor refused."""
    headers = dict(H, **{'X-Agent-Id': 'careagents-worker'})
    assert client.get(URL, headers=headers).status_code == 200
    assert client.put(URL, headers=headers, json={
        'version': 0, 'settings': {'greeting_body': GREETING},
        'updated_by': 'acct_9f2c4e1ab07d'}).status_code == 200
    assert client.post(URL + '/preview', headers=headers,
                       json={'settings': {}}).status_code == 200


def test_every_error_is_reported_at_once(client):
    resp = _put(client, {'greeting_body': SENTINEL,
                         'voicemail_message': SENTINEL + ' 5'}, version=True)
    assert [(e['field'], e['code']) for e in resp.get_json()['errors']] == [
        (None, 'invalid_version'), ('greeting_body', 'placeholders'),
        ('voicemail_message', 'digits')]


def test_a_non_object_body_is_a_400(client):
    resp = client.put(URL, headers=H, data=b'[1]',
                      content_type='application/json')
    assert resp.status_code == 400


# --- save, version, audit -------------------------------------------------

def test_a_save_is_audited_by_field_and_version(client, app):
    resp = _put(client, {'greeting_body': GREETING})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['version'] == 1 and body['updated_at']
    assert body['settings'] == {'greeting_body': GREETING,
                                'voicemail_message': DEFAULT_VOICEMAIL_BODY}
    assert body == client.get(URL, headers=H).get_json()
    assert set(body) == {'settings', 'defaults', 'fixed', 'limits',
                         'version', 'updated_at'}

    resp = _put(client, {'voicemail_message': VOICEMAIL,
                         'greeting_body': GREETING}, version=1)
    assert resp.get_json()['settings'] == {'greeting_body': GREETING,
                                           'voicemail_message': VOICEMAIL}
    assert _audit_rows(app) == [
        (None, 'success',
         'caller settings saved; changed=greeting_body; version=1',
         'operator'),
        (None, 'success',
         'caller settings saved; changed=voicemail_message; version=2',
         'operator')]
    with app.app_context():
        every = ' '.join('%s %s' % (r.detail, r.agent_id)
                         for r in AuditEventRecord.query.all())
    for text in ('phoning', 'Goodbye', 'op-7'):
        assert text not in every


def test_null_restores_the_default(client):
    _put(client, {'greeting_body': GREETING, 'voicemail_message': VOICEMAIL})
    resp = _put(client, {'greeting_body': None}, version=1)
    assert resp.get_json()['settings'] == {
        'greeting_body': DEFAULT_GREETING_BODY,
        'voicemail_message': VOICEMAIL}


def _refusals(app):
    """The details of the untenanted refusal rows, oldest first."""
    return [detail for _tenant, outcome, detail, _agent in _audit_rows(app)
            if outcome == 'failure']


def test_a_stale_version_is_a_conflict(client, app):
    assert _put(client, {'greeting_body': GREETING}, version=3).get_json() \
        == {'error': 'version_conflict', 'version': 0}
    assert _put(client, {'greeting_body': GREETING}).status_code == 200
    stale = _put(client, {'voicemail_message': VOICEMAIL}, version=0)
    assert stale.status_code == 409
    assert stale.get_json() == {'error': 'version_conflict', 'version': 1}
    now = client.get(URL, headers=H).get_json()
    assert now['version'] == 1
    assert now['settings']['voicemail_message'] == DEFAULT_VOICEMAIL_BODY
    assert _refusals(app) == ['caller settings save refused; reason=version_conflict'] * 2


def test_the_compare_and_swap_refuses_a_save_that_lost_the_race(client, app,
                                                                 monkeypatch):
    """Two saves read version 1; the second to write matches no row."""
    _put(client, {'greeting_body': GREETING})
    real = cs._row

    def raced():
        row = real()
        db.session.execute(db.text('UPDATE caller_settings SET version = 2'))
        return row
    monkeypatch.setattr(cs, '_row', raced)
    resp = _put(client, {'voicemail_message': VOICEMAIL}, version=1)
    monkeypatch.setattr(cs, '_row', real)
    assert resp.status_code == 409
    assert _refusals(app) == ['caller settings save refused; reason=version_conflict']


@pytest.mark.parametrize('method, path', [
    ('GET', URL), ('PUT', URL), ('POST', URL + '/preview')])
def test_refusals_are_audited_without_a_tenant(client, app, monkeypatch,
                                               method, path):
    """No secret, a wrong one, and a server with none set: each is a 403
    with one fixed row, no tenant, and nothing stored."""
    body = {'version': 0, 'settings': {'greeting_body': GREETING},
            'updated_by': 'op-7'}
    for headers in ({}, {'X-Internal-Secret': 'wrong'},
                    {'X-Tenant-Id': 'test-tenant'}):
        resp = client.open(path, method=method, headers=headers, json=body)
        assert resp.status_code == 403
    monkeypatch.delenv('INTERNAL_TOKEN_MINT_SECRET')
    assert client.open(path, method=method, headers=H,
                       json=body).status_code == 403
    assert [row[:3] for row in _audit_rows(app)] == [
        (None, 'failure', cs.REFUSED)] * 4
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    assert client.get(URL, headers=H).get_json()['version'] == 0


# --- preview --------------------------------------------------------------

def test_preview_stores_nothing(client, app):
    resp = client.post(URL + '/preview', headers=H, json={'settings': {
        'greeting_body': GREETING, 'voicemail_message': VOICEMAIL}})
    assert resp.get_json() == {
        'first_message': DISCLOSURE + ' Hello, I am phoning for Sam Sample. '
                                      'Is this Example Street Pharmacy?',
        'voicemail_message': VOICEMAIL_PREFIX + ' ' + VOICEMAIL}
    assert client.get(URL, headers=H).get_json()['version'] == 0
    assert _audit_rows(app) == []


def test_preview_fills_what_it_is_not_sent_from_what_is_saved(client):
    _put(client, {'voicemail_message': VOICEMAIL})
    resp = client.post(URL + '/preview', headers=H, json={'settings': {}})
    assert resp.get_json() == {
        'first_message': OPENING.format(name=cs.SAMPLE_NAME,
                                        label=cs.SAMPLE_LABEL),
        'voicemail_message': VOICEMAIL_PREFIX + ' ' + VOICEMAIL}
    bad = client.post(URL + '/preview', headers=H, json={'settings': {
        'greeting_body': SENTINEL}})
    assert bad.status_code == 422
    assert SENTINEL not in bad.get_data(as_text=True)


# --- render -----------------------------------------------------------------

def test_substitution_is_literal():
    """A value that looks like a placeholder or a format field stays text."""
    first = opening_line('For {name} at {label}.', name='{label}',
                         label='{name.__class__}')
    assert first == DISCLOSURE + ' For {label} at {name.__class__}.'


@pytest.mark.parametrize('kwargs', [
    {'greeting_body': 'Hello {name}.'},
    {'greeting_body': 'Hi {name} {label} {0}'},
    {'voicemail_message': 'Call 412.'},
    {'voicemail_message': 'Hi {name}.'},
])
def test_render_refuses_a_bad_setting_handed_in(kwargs):
    with pytest.raises(RenderError):
        render_call_script(
            person_office_info(), contact_label=LABEL,
            callee_kind='pharmacy',
            facts={'preferred_name': NAME, 'callback_phone': '+14125550177'},
            stated={'topic': 'hours'}, **kwargs)


# --- sealing ----------------------------------------------------------------

@pytest.fixture
def builder(monkeypatch, app, tenant_id):
    monkeypatch.setattr(calls, 'CARD_READY', True)
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', tenant_id)
    monkeypatch.delenv('DELEGATED_CALLS_NUMBERS', raising=False)
    monkeypatch.setattr(calls, '_now', lambda: TUESDAY)
    with app.app_context():
        contact = DelegationContact(
            tenant_id=tenant_id, label=LABEL, phone_e164='+14125550142',
            callee_kind='pharmacy', tz='America/New_York', status='active')
        db.session.add(contact)
        for key, value in (('preferred_name', NAME),
                           ('callback_phone', '+14125550177')):
            db.session.merge(DelegationFact(tenant_id=tenant_id, key=key,
                                            value=value))
        db.session.commit()
        return contact.id


def _propose(client, headers, contact_id):
    resp = client.post('/r6/actions/calls/propose', headers=headers, json={
        'playbook_id': 'office-info', 'contact_id': contact_id,
        'stated': {'topic': 'hours'}})
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return resp.get_json()['id']


def _payload(app, action_id):
    with app.app_context():
        db.session.expire_all()
        return db.session.get(ProposedAction, action_id).payload_json


def test_a_proposed_plan_keeps_its_words(client, app, auth_headers, builder):
    """The settings are read at propose and sealed. A save afterwards leaves
    the proposed plan's bytes as they were; the next plan gets the new
    words."""
    before = _propose(client, auth_headers, builder)
    sealed = _payload(app, before)
    assert json.loads(sealed)['first_message'] == OPENING.format(
        name=NAME, label=LABEL)

    assert _put(client, {'greeting_body': GREETING,
                         'voicemail_message': VOICEMAIL}).status_code == 200
    assert _payload(app, before) == sealed

    after = _propose(client, auth_headers, builder)
    with app.app_context():
        plan = db.session.get(ProposedAction, after).payload
    assert plan['first_message'] == DISCLOSURE + ' ' + GREETING.format(
        name=NAME, label=LABEL)
    assert plan['voicemail_message'] == VOICEMAIL_PREFIX + ' ' + VOICEMAIL


def test_a_stored_setting_that_fails_is_refused_by_name(client, app,
                                                        auth_headers, builder,
                                                        tenant_id, caplog):
    """A stored row that skipped the rule refuses every propose with a
    reason of its own and a log line naming the field, never the text, and
    never blames the caller."""
    with app.app_context():
        db.session.add(cs.CallerSettings(
            id=1, version=1, greeting_body=SENTINEL + ' Hello.',
            updated_at=TUESDAY.replace(tzinfo=None), updated_by='op-7'))
        db.session.commit()
    with caplog.at_level(logging.ERROR, logger='r6.actions.calls'):
        resp = client.post('/r6/actions/calls/propose', headers=auth_headers,
                           json={'playbook_id': 'office-info',
                                 'contact_id': builder,
                                 'stated': {'topic': 'hours'}})
    assert resp.status_code == 503
    assert resp.get_json()['error_code'] == 'calls_not_enabled'
    assert SENTINEL not in resp.get_data(as_text=True)
    assert 'stored caller settings fail the render check: greeting_body' \
        in caplog.text
    assert SENTINEL not in caplog.text
    with app.app_context():
        details = [r.detail for r in AuditEventRecord.query.filter_by(
            tenant_id=tenant_id)]
        assert ProposedAction.query.filter_by(tenant_id=tenant_id).count() == 0
    assert 'call plan refused; reason=caller_settings_invalid' in details


@pytest.mark.parametrize('scope', [None, 'write', 'read'])
def test_a_tenant_token_of_any_scope_is_refused(client, app, tenant_id,
                                                scope):
    """A tenant's step-up token, sent every way a tenant can send one,
    reaches nothing here: 403, one refusal row, nothing stored."""
    token = generate_step_up_token(tenant_id, scope=scope)
    headers = {'X-Tenant-Id': tenant_id, 'X-Step-Up-Token': token,
               'Authorization': 'Bearer ' + token}
    resp = client.put(URL, headers=headers, json={
        'version': 0, 'settings': {'greeting_body': GREETING},
        'updated_by': 'op-7'})
    assert resp.status_code == 403
    assert [row[:3] for row in _audit_rows(app)] == [
        (None, 'failure', cs.REFUSED)]
    with app.app_context():
        assert db.session.get(cs.CallerSettings, 1) is None
        assert cs.CallerSettingsSave.query.count() == 0


def test_an_unchanged_save_still_bumps_the_version(client, app):
    assert _put(client, {}).get_json()['version'] == 1
    assert _put(client, {'greeting_body': DEFAULT_GREETING_BODY},
                version=1).get_json()['version'] == 2
    assert [row[2] for row in _audit_rows(app)] == [
        'caller settings saved; changed=none; version=1',
        'caller settings saved; changed=none; version=2']


def test_each_save_is_recorded_without_its_text(client, app):
    _put(client, {'greeting_body': GREETING}, updated_by='acct_01')
    _put(client, {'voicemail_message': VOICEMAIL}, version=1,
         updated_by='acct_02')
    with app.app_context():
        saves = [(r.version, r.updated_by, r.changed) for r in
                 cs.CallerSettingsSave.query.order_by(
                     cs.CallerSettingsSave.version)]
    assert saves == [(1, 'acct_01', 'greeting_body'),
                     (2, 'acct_02', 'voicemail_message')]


def test_a_first_save_that_lost_the_race_is_a_conflict(client, app,
                                                       monkeypatch):
    """Two first saves both read no row; the second insert hits the primary
    key and answers 409 with the winner's version."""
    with app.app_context():
        db.session.add(cs.CallerSettings(
            id=1, version=1, updated_at=TUESDAY.replace(tzinfo=None),
            updated_by='op-1'))
        db.session.commit()
    real, reads = cs._row, []

    def first_read_sees_nothing():
        reads.append(1)
        return None if len(reads) == 1 else real()
    monkeypatch.setattr(cs, '_row', first_read_sees_nothing)
    resp = _put(client, {'greeting_body': GREETING}, version=0)
    assert resp.status_code == 409
    assert resp.get_json() == {'error': 'version_conflict', 'version': 1}
    with app.app_context():
        assert db.session.get(cs.CallerSettings, 1).greeting_body is None
    assert _refusals(app) == ['caller settings save refused; reason=version_conflict']


_METADATA_PROBE = """
from r6.database_migrations import register_model_metadata
register_model_metadata()
from models import db
print(sorted(t for t in db.metadata.tables if t.startswith('caller_')))
"""


def test_a_fresh_process_registers_the_tables():
    """Alembic's env imports register_model_metadata and nothing else. In
    this process main.py has already imported the module, so only a fresh
    one shows the registry itself is complete."""
    root = pathlib.Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-c', _METADATA_PROBE],
                            cwd=root, env=env, text=True,
                            capture_output=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == str(
        ['caller_settings', 'caller_settings_saves'])


def test_the_columns_are_as_wide_as_the_limits(tmp_path):
    """The migration writes the widths as literals and the model reads the
    constants: both must equal the limits."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    root = pathlib.Path(__file__).resolve().parents[2]
    url = 'sqlite:///%s' % (tmp_path / 'widths.db')
    config = Config(str(root / 'alembic.ini'))
    config.set_main_option('script_location', str(root / 'migrations'))
    config.set_main_option('sqlalchemy.url', url)
    config.attributes['database_url'] = url
    command.upgrade(config, 'head')
    engine = create_engine(url)
    schema = inspect(engine)
    widths = {(table, c['name']): getattr(c['type'], 'length', None)
              for table in ('caller_settings', 'caller_settings_saves')
              for c in schema.get_columns(table)}
    engine.dispose()
    expected = {
        ('caller_settings', 'greeting_body'): cs.GREETING_MAX,
        ('caller_settings', 'voicemail_message'): cs.VOICEMAIL_MAX,
        ('caller_settings', 'updated_by'): cs.UPDATED_BY_MAX,
        ('caller_settings_saves', 'updated_by'): cs.UPDATED_BY_MAX,
        ('caller_settings_saves', 'changed'): cs.CHANGED_MAX,
    }
    models = {'caller_settings': cs.CallerSettings,
              'caller_settings_saves': cs.CallerSettingsSave}
    for (table, column), width in expected.items():
        assert widths[(table, column)] == width, (table, column)
        assert models[table].__table__.c[column].type.length == width
    assert len(','.join(cs.DEFAULTS)) <= cs.CHANGED_MAX


@pytest.mark.parametrize('greeting', [
    'Hi, this is a person, not an AI. Calling for {name} at {label}.',
    'Calling for {name}. I am NOT an A.I., is this {label}?',
    'For {name}: n o t   a n   a i. Is this {label}?',
    'For {name}, not-a-bot! Is this {label}?',
    'For {name}, a real_person. Is this {label}?',
    'For {name}, a REAL PERSON. Is this {label}?',
    'For {name} at {label}; I\u2019m a person.',
    'For {name} at {label}; i am a person.',
    'For {name} at {label}: \uff4e\uff4f\uff54 \uff41\uff4e \uff41\uff49.',
    'For {name} at {label}: a hu\u0300man being.',
    # Mathematical bold capitals: no case mapping of their own, so only an
    # NFKC fold before the case fold reads them as "not an ai".
    'For {name} at {label}: \U0001d40d\U0001d40e\U0001d413 '
    '\U0001d400\U0001d40d \U0001d400\U0001d408.',
    'For {name} at {label}, a live person.',
    'For {name} at {label}, a human.',
    'For {name} at {label}, not automated.',
    'For {name} at {label}, not a machine.',
    'For {name} at {label}, not a robot.',
    'For {name} at {label}, not an assistant.',
    'For {name}. This is a person at {label}?',
    'For {name}, not an a{label}i.',
])
def test_a_greeting_that_denies_being_an_ai_is_refused(client, greeting):
    """A phrase list, not a meaning check, but no spacing, punctuation,
    width, case or accent trick gets a listed phrase past it."""
    _refused(client, {'greeting_body': greeting}, 'greeting_body',
             'denies_ai')


@pytest.mark.parametrize('voicemail', [
    'This is a real person. Goodbye.', 'Not a bot, promise. Goodbye.',
    'I\u2019m a person, call back. Goodbye.'])
def test_a_voicemail_that_denies_being_an_ai_is_refused(client, voicemail):
    _refused(client, {'voicemail_message': voicemail}, 'voicemail_message',
             'denies_ai')


@pytest.mark.parametrize('settings', [
    {'greeting_body': 'A personal call for {name}. Is this {label}?'},
    {'greeting_body': 'For {name}, a humane hello. Is this {label}?'},
    {'greeting_body': 'Panama human resources, for {name} at {label}?'},
    {'voicemail_message': 'This was a personal call. Goodbye.'},
    {'voicemail_message': 'We cannot answer now. Goodbye.'},
    # A combining mark inside "personal" is part of the word, not a break.
    {'voicemail_message': 'This is a person\u0301al call. Goodbye.'},
])
def test_a_phrase_inside_a_longer_word_is_not_a_denial(client, settings):
    """A match starts and ends where the text breaks, so a listed phrase
    inside a longer word does not count."""
    assert _put(client, settings).status_code == 200


def test_the_voicemail_prefix_always_comes_first(client):
    """No field reaches the prefix: every voicemail starts with it."""
    resp = client.post(URL + '/preview', headers=H, json={'settings': {
        'voicemail_message': 'Hello, this is Example Clinic. Goodbye.'}})
    assert resp.get_json()['voicemail_message'] == (
        VOICEMAIL_PREFIX + ' Hello, this is Example Clinic. Goodbye.')


@pytest.mark.parametrize('path, method, body, status, detail', [
    (URL, 'PUT', b'[1]', 400,
     'caller settings save refused; reason=not_an_object'),
    (URL, 'PUT', b'{"version": true, "settings": {"greeting_body": "x"}, '
                 b'"updated_by": "op-7"}', 422,
     'caller settings save refused; reason=invalid; '
     'codes=invalid_version,placeholders'),
    (URL + '/preview', 'POST', b'[1]', 400,
     'caller settings preview refused; reason=not_an_object'),
    (URL + '/preview', 'POST', b'{"settings": {"voicemail_message": "5"}}',
     422, 'caller settings preview refused; reason=invalid; codes=digits'),
    (URL + '/preview', 'POST', b'{"other": 1}', 422,
     'caller settings preview refused; reason=invalid; codes=unknown_field'),
])
def test_every_refusal_with_the_secret_is_audited_once(client, app, path,
                                                       method, body, status,
                                                       detail):
    """A refusal past the gate leaves exactly one untenanted row with a
    fixed detail: the action, the reason and, for a 422, its codes. Nothing
    that was sent."""
    resp = client.open(path, method=method, headers=H, data=body,
                       content_type='application/json')
    assert resp.status_code == status
    assert [row[:3] for row in _audit_rows(app)] == [
        (None, 'failure', detail)]


@pytest.mark.parametrize('settings, field', [
    ({'greeting_body': 'For {name}: chest pain. Is this {label}?'},
     'greeting_body'),
    ({'voicemail_message': 'About your chest pain. Goodbye.'},
     'voicemail_message'),
])
def test_the_red_flag_screen_runs_at_save(client, settings, field):
    """The emergency screen every spoken value passes refuses an operator
    text too, with its own code."""
    _refused(client, settings, field, 'red_flag')
    resp = client.post(URL + '/preview', headers=H,
                       json={'settings': settings})
    assert resp.status_code == 422
    assert resp.get_json()['errors'][0]['code'] == 'red_flag'


def test_a_stored_text_the_screen_refuses_is_the_operators(
        client, app, auth_headers, builder, tenant_id, caplog):
    """A stored text that reached the table without the save's screen, or
    that a later lexicon matches, is screened in the stored-settings check:
    503 calls_not_enabled for the operator to fix, never a 911 instruction
    to the person asking for opening hours. Nothing is staged."""
    with app.app_context():
        db.session.add(cs.CallerSettings(
            id=1, version=1, voicemail_message='About chest pain. Goodbye.',
            updated_at=TUESDAY.replace(tzinfo=None), updated_by='op-7'))
        db.session.commit()
    with caplog.at_level(logging.ERROR, logger='r6.actions.calls'):
        resp = client.post('/r6/actions/calls/propose', headers=auth_headers,
                           json={'playbook_id': 'office-info',
                                 'contact_id': builder,
                                 'stated': {'topic': 'hours'}})
    assert resp.status_code == 503
    assert resp.get_json()['error_code'] == 'calls_not_enabled'
    assert 'emergency' not in resp.get_data(as_text=True).lower()
    assert ('stored caller settings fail the render check: '
            'voicemail_message') in caplog.text
    assert 'chest' not in caplog.text
    with app.app_context():
        details = [r.detail for r in AuditEventRecord.query.filter_by(
            tenant_id=tenant_id)]
        assert ProposedAction.query.filter_by(
            tenant_id=tenant_id).count() == 0
    assert 'call plan refused; reason=caller_settings_invalid' in details
    assert 'emergency_indicated' not in details


def test_the_card_shows_the_operator_words_verbatim(client, app, auth_headers,
                                                    builder):
    """The person sees the saved greeting and voicemail, exactly as they
    will be spoken, before anything can approve the call."""
    import html
    assert _put(client, {'greeting_body': GREETING,
                         'voicemail_message': VOICEMAIL}).status_code == 200
    action_id = _propose(client, auth_headers, builder)
    assert client.post('/r6/actions/%s/commit' % action_id,
                       headers=auth_headers).status_code == 202
    resp = client.get('/r6/actions/%s/review' % action_id,
                      headers=dict(auth_headers, **H))
    assert resp.status_code == 200
    page = html.unescape(resp.get_data(as_text=True))
    assert DISCLOSURE + ' ' + GREETING.format(name=NAME, label=LABEL) in page
    assert VOICEMAIL_PREFIX + ' ' + VOICEMAIL in page


def test_a_history_that_outlived_its_row_says_so(client, app, caplog):
    """With the settings row removed by hand and its history kept, every
    save collides on the history's version. The log says why, in numbers."""
    _put(client, {'greeting_body': GREETING})
    with app.app_context():
        db.session.execute(db.text('DELETE FROM caller_settings'))
        db.session.commit()
    with caplog.at_level(logging.ERROR, logger='r6.actions.caller_settings'):
        resp = _put(client, {'voicemail_message': VOICEMAIL}, version=0)
    assert resp.status_code == 409
    assert 'caller settings history already holds version 1' in caplog.text
    assert 'Sorry' not in caplog.text


def _step_up(tenant_id, scope):
    return generate_step_up_token(tenant_id, scope=scope)


#: (kind in the audit detail, how the request carries it). Each is sent
#: with the correct secret, so only the tenant credential can refuse it.
_TENANT_CREDENTIALS = [
    ('x-step-up-token', 'header', lambda t: {
        'X-Step-Up-Token': _step_up(t, None)}),
    ('x-step-up-token', 'header', lambda t: {
        'X-Step-Up-Token': _step_up(t, 'write')}),
    ('x-step-up-token', 'header', lambda t: {
        'X-Step-Up-Token': _step_up(t, 'read')}),
    ('authorization', 'header', lambda t: {
        'Authorization': 'Bearer ' + _step_up(t, None)}),
    ('authorization', 'header', lambda t: {
        'Authorization': 'Bearer ' + _step_up(t, 'write')}),
    ('authorization', 'header', lambda t: {
        'Authorization': 'Bearer ' + _step_up(t, 'read')}),
    ('authorization', 'header', lambda t: {
        'Authorization': 'Bearer opaque-oauth-access-token'}),
    ('x-tenant-id', 'header', lambda t: {'X-Tenant-Id': t}),
    ('x-fhir-server-url', 'header', lambda t: {
        'X-FHIR-Server-URL': 'https://fhir.example.test/r4'}),
    ('session', 'session', lambda t: t),
    ('query', 'query', lambda t: {'tenant_id': t}),
    ('query', 'query', lambda t: {'tenant': t}),
    ('query', 'query', lambda t: {'t': t}),
    ('body', 'body', lambda t: {'tenant_id': t}),
    ('body', 'body', lambda t: {'step_up_token': _step_up(t, 'write')}),
]


@pytest.mark.parametrize('method, path', [
    ('GET', URL), ('PUT', URL), ('POST', URL + '/preview')])
@pytest.mark.parametrize('kind, where, make', _TENANT_CREDENTIALS)
def test_a_tenant_credential_is_refused_even_with_the_secret(
        client, app, tenant_id, method, path, kind, where, make):
    """These routes serve the operator and no tenant. Whatever a tenant
    holds, in any place the kernel reads one, refuses the call outright,
    with the correct secret beside it: 403, one fixed row naming the kind,
    nothing stored."""
    if where == 'body' and method == 'GET':
        pytest.skip('a GET carries no body')
    value = make(tenant_id)
    headers, query = dict(H), {}
    body = {'version': 0, 'settings': {'greeting_body': GREETING},
            'updated_by': 'op-7'} if method == 'PUT' else {'settings': {}}
    if where == 'header':
        headers.update(value)
    elif where == 'query':
        query = value
    elif where == 'body':
        body.update(value)
    else:
        with client.session_transaction() as sess:
            sess['cc_tenant'] = value
    resp = client.open(path, method=method, headers=headers,
                       query_string=query,
                       json=None if method == 'GET' else body)
    assert resp.status_code == 403
    assert resp.get_json() == {'error': 'Forbidden'}
    assert [row[:3] for row in _audit_rows(app)] == [
        (None, 'failure', cs.TENANT_REFUSED % kind)]
    with app.app_context():
        assert db.session.get(cs.CallerSettings, 1) is None
        assert cs.CallerSettingsSave.query.count() == 0



def test_every_tenant_source_the_kernel_knows_is_classified():
    """The gate's list of tenant credentials is kept by hand; the kernel's
    list of tenant sources is an enum. A new member fails here until
    someone says which refusal covers it, and each kind named is one the
    refusal test sends."""
    from r6.access import TenantSource
    assert set(cs.TENANT_SOURCE_KINDS) == {m.name for m in TenantSource}
    sent = {kind for kind, _where, _make in _TENANT_CREDENTIALS}
    for name, kind in cs.TENANT_SOURCE_KINDS.items():
        if name == 'DEFAULT':
            assert kind is None
        else:
            assert kind in sent, name


def _seed_bad_greeting(app):
    with app.app_context():
        db.session.add(cs.CallerSettings(
            id=1, version=1, greeting_body='Hello there.',
            updated_at=TUESDAY.replace(tzinfo=None), updated_by='op-7'))
        db.session.commit()


def test_a_bad_stored_text_is_named_not_used(client, app):
    """A saved text that no longer passes is not carried into a preview or
    kept by a save of the other field: it is named, with stored_invalid,
    and nothing is saved. Sending a new value, or null, clears it."""
    _seed_bad_greeting(app)
    preview = client.post(URL + '/preview', headers=H,
                          json={'settings': {}})
    assert preview.status_code == 422
    assert preview.get_json()['errors'] == [{
        'field': 'greeting_body', 'code': 'stored_invalid',
        'message': cs.MESSAGES['stored_invalid']}]
    save = _put(client, {'voicemail_message': VOICEMAIL}, version=1)
    assert save.status_code == 422
    assert save.get_json()['errors'][0]['code'] == 'stored_invalid'
    assert client.get(URL, headers=H).get_json()['version'] == 1
    assert _put(client, {'greeting_body': None},
                version=1).status_code == 200
