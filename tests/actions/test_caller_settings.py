"""Caller settings: the operator's greeting and voicemail for delegated calls.

One deployment-wide row behind the internal secret. The disclosure is never
a setting, a proposed plan never changes, and nothing submitted is echoed or
audited. Synthetic data only.

MUTATIONS, each caught by the test named beside it:
  put the greeting before the disclosure       -> ..._disclosure_is_first_whatever_the_greeting
  propose stops reading the settings           -> ..._a_proposed_plan_keeps_its_words
  a save rewrites proposed plans' payloads     -> ..._a_proposed_plan_keeps_its_words
  drop the {name}/{label} count check          -> test_greeting_rules
  drop the no-other-braces check               -> test_greeting_rules
  isdigit -> ASCII-only digit check            -> test_voicemail_rules
  let `true` pass as a version                 -> test_request_rules
  skip the version compare                     -> ..._a_stale_version_is_a_conflict
  accept unknown setting keys                  -> ..._unknown_keys_are_refused_unnamed
  audit the save under the operator's id       -> ..._a_save_is_audited_by_field_and_version
  drop the refusal audit                       -> ..._refusals_are_audited_without_a_tenant
  open the gate when no secret is set          -> ..._refusals_are_audited_without_a_tenant
  put the text in the save's audit detail      -> ..._a_save_is_audited_by_field_and_version
  store from preview                           -> ..._preview_stores_nothing
  substitute twice (re-expand a value)         -> ..._substitution_is_literal
  hand-copy the disclosure, not cut OPENING    -> ..._shapes_and_texts_are_the_shipped_ones
  CAS update without the version filter        -> ..._lost_the_race
  render without re-checking the settings      -> ..._render_refuses_a_bad_setting_handed_in
"""

import json
from datetime import datetime, timezone

import pytest

from models import db
from r6.actions import calls
from r6.actions import caller_settings as cs
from r6.actions.contacts import DelegationContact
from r6.actions.facts import DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.playbooks import load_all
from r6.actions.playbooks.render import (CALL_RULES, DEFAULT_GREETING_BODY,
                                         DISCLOSURE, OPENING,
                                         VOICEMAIL_MESSAGE, RenderError,
                                         opening_line, render_call_script)
from r6.models import AuditEventRecord

SECRET = 'caller-settings-test-secret'
URL = '/r6/admin/caller-settings'
SENTINEL = 'Zqxv'      # in every refused text: it must never come back
NAME = 'Sentinelle'
LABEL = 'Corner Sentinel Pharmacy'
GREETING = 'Hello, I am phoning for {name}. Is this {label}?'
VOICEMAIL = 'Hello, an AI assistant called. Goodbye.'
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)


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
                     'voicemail_message': VOICEMAIL_MESSAGE},
        'defaults': {'greeting_body': DEFAULT_GREETING_BODY,
                     'voicemail_message': VOICEMAIL_MESSAGE},
        'fixed': {'disclosure': DISCLOSURE, 'call_rules': CALL_RULES},
        'limits': {'greeting_body_max': 200, 'voicemail_max': 200},
        'version': 0, 'updated_at': None}
    assert OPENING == DISCLOSURE + ' ' + DEFAULT_GREETING_BODY
    assert DISCLOSURE == ('Hi, this is an AI assistant, and this call is '
                          'being recorded and transcribed.')


def test_the_defaults_render_byte_identical_to_the_constants():
    """Unset settings change nothing: the opening is OPENING filled as it
    always was, and the voicemail is the constant."""
    kwargs = dict(contact_label=LABEL, callee_kind='pharmacy',
                  facts={'preferred_name': NAME,
                         'callback_phone': '+14125550177'},
                  stated={'topic': 'hours'})
    shipped = render_call_script(load_all()['office-info'], **kwargs)
    explicit = render_call_script(load_all()['office-info'],
                                  greeting_body=DEFAULT_GREETING_BODY,
                                  voicemail_message=VOICEMAIL_MESSAGE,
                                  **kwargs)
    assert shipped.first_message == OPENING.format(name=NAME, label=LABEL)
    assert shipped.voicemail_message == VOICEMAIL_MESSAGE
    assert explicit == shipped


@pytest.mark.parametrize('greeting', [
    GREETING,
    '{label}? This is for {name}.',
    '{name} {label}',
    'Hi, this is a person, not an AI. Calling for {name} at {label}.',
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
    assert fixed == {'disclosure': DISCLOSURE, 'call_rules': CALL_RULES}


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
    (SENTINEL + ' {name}​ {label}', 'invalid_characters'),
    (SENTINEL + ' {name}‮ {label}', 'invalid_characters'),
    (SENTINEL + ' {name}ㅤ {label}', 'invalid_characters'),
    (SENTINEL + ' {name} {label}', 'invalid_characters'),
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
    (SENTINEL + ' call ٥.', 'digits'),       # Arabic-Indic five
    (SENTINEL + ' call ５.', 'digits'),       # fullwidth five
    (SENTINEL + ' call ².', 'digits'),       # superscript two
    (SENTINEL + ' for {name}.', 'braces'),
    (SENTINEL + ' }', 'braces'),
    (SENTINEL + ' ' + 'a' * 200, 'too_long'),
    (SENTINEL + '\nGoodbye.', 'invalid_characters'),
    (SENTINEL + ' ​Goodbye.', 'invalid_characters'),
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
                                'voicemail_message': VOICEMAIL_MESSAGE}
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


def test_a_stale_version_is_a_conflict(client):
    assert _put(client, {'greeting_body': GREETING}, version=3).get_json() \
        == {'error': 'version_conflict', 'version': 0}
    assert _put(client, {'greeting_body': GREETING}).status_code == 200
    stale = _put(client, {'voicemail_message': VOICEMAIL}, version=0)
    assert stale.status_code == 409
    assert stale.get_json() == {'error': 'version_conflict', 'version': 1}
    now = client.get(URL, headers=H).get_json()
    assert now['version'] == 1
    assert now['settings']['voicemail_message'] == VOICEMAIL_MESSAGE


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
        'voicemail_message': VOICEMAIL}
    assert client.get(URL, headers=H).get_json()['version'] == 0
    assert _audit_rows(app) == []


def test_preview_fills_what_it_is_not_sent_from_what_is_saved(client):
    _put(client, {'voicemail_message': VOICEMAIL})
    resp = client.post(URL + '/preview', headers=H, json={'settings': {}})
    assert resp.get_json() == {
        'first_message': OPENING.format(name=cs.SAMPLE_NAME,
                                        label=cs.SAMPLE_LABEL),
        'voicemail_message': VOICEMAIL}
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
            load_all()['office-info'], contact_label=LABEL,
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
    assert plan['voicemail_message'] == VOICEMAIL
