"""Service-identified calls: a playbook with "identifies": "service" names the
operator's service and gives its calling line, and names no one and gives
none of the person's details.

MUTATIONS, each caught by the tests named beside it (run against a committed
tree, bytecode purged, each replacement asserted to apply once):
  loader allows commitments            -> ..._a_service_call_agrees_to_nothing
  loader allows any slot               -> ..._takes_only_stated_enum_slots
  loader default flips to service      -> ..._without_the_key_names_the_person
  loader skips the identifies check    -> ..._an_unknown_identifies_is_refused
  render skips the service name rule   -> ..._missing_or_bad_service_is_not_renderable
  render skips the callback rule       -> ..._missing_or_bad_service_is_not_renderable
  service call drops saved voicemail   -> ..._saved_voicemail_applies_to_a_service_call
  service call speaks saved greeting   -> ..._opening_is_the_approved_line,
                                          ..._greeting_setting_does_not_apply
  closing says the person              -> ..._names_the_service_and_gives_its_number_twice
  wrong party gets no number           -> ..._names_the_service_and_gives_its_number_twice
  propose demands facts                -> ..._a_call_stages_whatever_the_person_saved
  propose skips the service check      -> ..._without_a_valid_service_nothing_stages
  service path reads the facts         -> ..._the_service_path_never_queries_facts
  service name not red-flag screened   -> ..._red_flag_service_name_is_the_operators_to_fix
  card drops the service line          -> ..._the_card_says_who_the_caller_names
  card line taken on faith             -> ..._the_words_do_not_bear_out_is_not_shown
  card line matches a name prefix      -> ..._the_words_do_not_bear_out_is_not_shown
  card warning never shown             -> ..._when_the_words_do_not_show_the_service
  rail refuses a service plan          -> ..._approved_call_places_the_service_words
Two more, on the person path, are in test_delegated_call_builder.py's list:
a wrong party given a number, and a person plan sealing a service key.
The sealed-at-propose pin in ..._approved_call_places_the_service_words has
no mutation to report: nothing reads the service settings after propose, so
breaking it would mean adding code, not removing it.

office-info ships this way. The opening and closing below are the owner-
approved words (2026-12-21); a change to them is a change to what the
person approves, so these tests pin them whole.
"""
import html
import json
import types
from datetime import datetime, timezone

import pytest

from models import db
from r6.actions import calls, registry
from r6.actions.contacts import DelegationContact
from r6.actions.facts import DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.playbooks import (PLAYBOOK_DIR, PlaybookError, load_all,
                                  parse_playbook)
from r6.actions.playbooks.render import (SERVICE_CALL_RULES, DISCLOSURE,
                                         VOICEMAIL_MESSAGE, RenderError,
                                         render_call_script)
from r6.actions.rails import delegated_call
from r6.actions.registry import ExecutionResult
from r6.actions.review import _call_card, _service_line
from r6.models import AuditEventRecord
from tests.actions.conftest import SERVICE_CALLBACK, SERVICE_NAME
from tests.approval_helpers import approval_headers

LABEL = 'Corner Sentinel Pharmacy'
NUMBER = '+14125550142'
# Saved by the person. None of it may reach a service-identified call.
SENTINEL_NAME = 'Zephyrine'
SENTINEL_CALLBACK = '+14125550123'
SECRET = 'service-id-internal-secret'
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)

OPENING = ("Hi, this is an AI assistant, and this call is being recorded and "
           "transcribed. I'm calling from Example Call Service with a quick "
           "question. Am I speaking with Corner Sentinel Pharmacy?")


def _office_info():
    return load_all()['office-info']


def _render(**kwargs):
    args = dict(contact_label=LABEL, callee_kind='pharmacy',
                facts={'preferred_name': SENTINEL_NAME,
                       'callback_phone': SENTINEL_CALLBACK},
                stated={'topic': 'hours'}, service_name=SERVICE_NAME,
                service_callback=SERVICE_CALLBACK)
    args.update(kwargs)
    return render_call_script(_office_info(), **args)


def _raw(**changes):
    raw = json.loads((PLAYBOOK_DIR / 'office-info.json').read_text())
    raw.update(changes)
    return raw


# --- The loader -------------------------------------------------------------

def test_office_info_ships_service_identified():
    book = _office_info()
    assert book.identifies == 'service' and book.version == 2


def test_a_playbook_without_the_key_names_the_person():
    raw = _raw()
    del raw['identifies']
    assert parse_playbook(raw, 'office-info').identifies == 'person'


@pytest.mark.parametrize('value', ['', 'nobody', 'Service', None, 1])
def test_an_unknown_identifies_is_refused(value):
    with pytest.raises(PlaybookError, match='identifies'):
        parse_playbook(_raw(identifies=value), 'office-info')


@pytest.mark.parametrize('slot', [
    {'type': 'member_id', 'sources': ['profile'], 'label': 'Member ID',
     'required': False},
    {'type': 'rx_number', 'sources': ['stated'], 'label': 'Rx number',
     'required': False},
    {'type': 'enum', 'sources': ['record'], 'label': 'Medicine',
     'required': False, 'choices': {'a': {'say': 'a', 'show': 'a'}}},
    {'type': 'date', 'sources': ['stated'], 'label': 'Visit date',
     'required': False},
])
def test_a_service_call_takes_only_stated_enum_slots(slot):
    raw = _raw()
    raw['slots']['extra'] = slot
    with pytest.raises(PlaybookError, match='only enum slots'):
        parse_playbook(raw, 'office-info')


def test_a_service_call_agrees_to_nothing():
    raw = _raw(commitments=[{'id': 'hold', 'label': 'Hold a slot',
                             'rule': 'You may agree to hold a slot.'}])
    with pytest.raises(PlaybookError, match='agrees to nothing'):
        parse_playbook(raw, 'office-info')


# --- The script -------------------------------------------------------------

def test_the_opening_is_the_approved_line():
    script = _render()
    assert script.first_message == OPENING
    assert script.first_message.startswith(DISCLOSURE + ' ')


def test_the_prompt_names_the_service_and_gives_its_number_twice():
    prompt = _render().agent_prompt
    assert prompt.startswith(SERVICE_CALL_RULES)
    assert '- Business: "%s"\n- Calling from: "%s"' % (LABEL, SERVICE_NAME) \
        in prompt
    assert 'Calling for' not in prompt
    # A wrong party hears the number too: it names no one.
    assert ('If not, apologize, give the callback number below, say goodbye '
            'and end the call.') in prompt
    assert ('Step 3, closing. Say that they can reach the service named in '
            'the call details at the callback number below. Then thank them, '
            'say goodbye and end the call.\n- Callback number: '
            '"412-555-0199"') in prompt


def test_nothing_the_person_saved_reaches_the_call():
    script = _render()
    every = '\n'.join((script.first_message, script.agent_prompt,
                       script.voicemail_message,
                       json.dumps([d.__dict__ for d in script.disclosures])))
    for value in (SENTINEL_NAME, SENTINEL_CALLBACK, '412-555-0123',
                  '0123'):
        assert value not in every
    assert [d.slot for d in script.disclosures] == ['topic']


def test_the_same_script_with_or_without_saved_facts():
    assert _render() == _render(facts={})


def test_the_greeting_setting_does_not_apply():
    """The setting must name the person; this call names no one."""
    assert _render(greeting_body='Hello {name}, is this {label}?') == _render()


def test_the_voicemail_is_unchanged():
    assert _render().voicemail_message == VOICEMAIL_MESSAGE


def test_the_saved_voicemail_applies_to_a_service_call():
    assert _render(voicemail_message='Custom body.').voicemail_message \
        .endswith(' Custom body.')


@pytest.mark.parametrize('kwargs', [
    {'service_name': None},
    {'service_name': ''},
    {'service_name': 'Call 4125550199 now'},
    {'service_name': 'Svc {label}'},
    {'service_callback': None},
    {'service_callback': '4125550199'},
    {'service_callback': '+19005550199'},
])
def test_a_missing_or_bad_service_is_not_renderable(kwargs):
    with pytest.raises(RenderError):
        _render(**kwargs)


# --- Propose and the card ---------------------------------------------------

@pytest.fixture(autouse=True)
def _enabled(monkeypatch, tenant_id):
    monkeypatch.setattr(calls, 'CARD_READY', True)
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', tenant_id)
    monkeypatch.delenv('DELEGATED_CALLS_NUMBERS', raising=False)
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    monkeypatch.setattr(calls, '_now', lambda: TUESDAY)


def _seed(app, tenant_id, facts):
    with app.app_context():
        contact = DelegationContact(tenant_id=tenant_id, label=LABEL,
                                    phone_e164=NUMBER, callee_kind='pharmacy',
                                    tz='America/New_York', status='active')
        db.session.add(contact)
        if facts:
            for key, value in (('preferred_name', SENTINEL_NAME),
                               ('callback_phone', SENTINEL_CALLBACK)):
                db.session.merge(DelegationFact(tenant_id=tenant_id, key=key,
                                                value=value))
        db.session.commit()
        return contact.id


def _propose(client, headers, contact_id):
    return client.post('/r6/actions/calls/propose', headers=headers, json={
        'playbook_id': 'office-info', 'contact_id': contact_id,
        'stated': {'topic': 'hours'}})


@pytest.mark.parametrize('facts', [False, True])
def test_a_call_stages_whatever_the_person_saved(client, app, tenant_id,
                                                 auth_headers, facts):
    resp = _propose(client, auth_headers, _seed(app, tenant_id, facts))
    assert resp.status_code == 201, resp.get_data(as_text=True)
    with app.app_context():
        plan = db.session.get(ProposedAction, resp.get_json()['id']).payload
    assert plan['playbook'] == {'id': 'office-info', 'version': 2}
    assert plan['service'] == {'name': SERVICE_NAME,
                               'callback': SERVICE_CALLBACK}
    assert plan['first_message'] == OPENING
    assert [d['slot'] for d in plan['disclosures']] == ['topic']
    sealed = json.dumps(plan)
    for value in (SENTINEL_NAME, SENTINEL_CALLBACK, '412-555-0123'):
        assert value not in sealed


@pytest.mark.parametrize('unset', [
    'DELEGATED_CALLS_SERVICE_NAME', 'DELEGATED_CALLS_SERVICE_CALLBACK'])
@pytest.mark.parametrize('bad', [None, '', 'not valid {x}'])
def test_without_a_valid_service_nothing_stages(client, app, tenant_id,
                                                auth_headers, monkeypatch,
                                                unset, bad):
    if bad is None:
        monkeypatch.delenv(unset)
    else:
        monkeypatch.setenv(unset, bad)
    resp = _propose(client, auth_headers, _seed(app, tenant_id, True))
    assert resp.status_code == 503
    assert resp.get_json()['error_code'] == 'calls_not_enabled'
    with app.app_context():
        assert ProposedAction.query.filter_by(tenant_id=tenant_id).count() \
            == 0
        details = [r.detail or '' for r in AuditEventRecord.query
                   .filter_by(tenant_id=tenant_id).all()]
    assert any('reason=service_identity_unset' in d for d in details)


def test_the_card_says_who_the_caller_names(client, app, tenant_id,
                                            auth_headers):
    resp = _propose(client, auth_headers, _seed(app, tenant_id, True))
    action_id = resp.get_json()['id']
    resp = client.post('/r6/actions/%s/commit' % action_id,
                       headers=auth_headers)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    resp = client.get('/r6/actions/%s/review' % action_id,
                      headers=dict(auth_headers,
                                   **{'X-Internal-Secret': SECRET}))
    assert resp.status_code == 200
    page = ' '.join(html.unescape(resp.get_data(as_text=True)).split())
    assert ('The caller names Example Call Service and gives '
            '+1 412 555 0199 as the number to call back.') in page
    assert '<td>Name used on the call</td>' not in page
    assert SENTINEL_NAME not in page
    assert OPENING in page


class _NoFacts:
    """Stands in for DelegationFact: any read of the person's facts fails."""

    @property
    def query(self):
        raise AssertionError('a service-identified call read the facts')


def test_the_service_path_never_queries_facts(client, app, tenant_id,
                                              auth_headers, monkeypatch):
    contact_id = _seed(app, tenant_id, True)
    monkeypatch.setattr(calls, 'DelegationFact', _NoFacts())
    resp = _propose(client, auth_headers, contact_id)
    assert resp.status_code == 201, resp.get_data(as_text=True)


@pytest.mark.parametrize('name', ['Overdose Help Line',
                                  'Example OVERDOSE Service'])
def test_a_red_flag_service_name_is_the_operators_to_fix(
        client, app, tenant_id, auth_headers, monkeypatch, name):
    """Like the stored caller settings: the operator's text, so a hit is a
    setting to fix (503), never an emergency in the person's request."""
    monkeypatch.setenv('DELEGATED_CALLS_SERVICE_NAME', name)
    resp = _propose(client, auth_headers, _seed(app, tenant_id, True))
    assert resp.status_code == 503
    assert resp.get_json()['error_code'] == 'calls_not_enabled'
    with app.app_context():
        details = [r.detail or '' for r in AuditEventRecord.query
                   .filter_by(tenant_id=tenant_id).all()]
    assert any('reason=service_identity_unset' in d for d in details)
    assert not any('emergency_indicated' in d for d in details)


# --- Approve and place ------------------------------------------------------

class _StubCalls:
    """Stands in for the voice rail and keeps what it was asked to place."""
    kind = 'delegated-call'
    required_env = ()

    def __init__(self):
        self.placed = []

    def validate(self, payload):
        return []

    def execute(self, action):
        self.placed.append(dict(action.payload))
        return ExecutionResult(status='needs_review',
                               outcome={'code': 'answered'})

    def reconcile(self, action):
        return ExecutionResult(status='completed')


def test_an_approved_call_places_the_service_words(client, app, tenant_id,
                                                   auth_headers, monkeypatch):
    stub = _StubCalls()
    monkeypatch.setitem(registry._REGISTRY, 'delegated-call', stub)
    resp = _propose(client, auth_headers, _seed(app, tenant_id, True))
    assert resp.status_code == 201, resp.get_data(as_text=True)
    action_id = resp.get_json()['id']
    resp = client.post('/r6/actions/%s/commit' % action_id,
                       headers=auth_headers)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    # The words are sealed at propose: a setting changed before the Approve
    # does not reach this call.
    monkeypatch.setenv('DELEGATED_CALLS_SERVICE_NAME', 'Changed Service')
    monkeypatch.setenv('DELEGATED_CALLS_SERVICE_CALLBACK', '+14125550188')
    resp = client.post('/r6/actions/%s/confirm' % action_id, json={},
                       headers=approval_headers(app, auth_headers, action_id))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert len(stub.placed) == 1
    placed = stub.placed[0]
    assert placed['first_message'] == OPENING
    assert '- Calling from: "Example Call Service"' in placed['agent_prompt']
    assert '"412-555-0199"' in placed['agent_prompt']
    sealed = json.dumps(placed)
    for value in (SENTINEL_NAME, SENTINEL_CALLBACK, '412-555-0123'):
        assert value not in sealed
    # The stub accepts anything; the real rail must accept this plan too.
    assert delegated_call.DelegatedCallExecutor().validate(placed) == []


# --- The card reads the sealed words ----------------------------------------

SERVICE = {'name': SERVICE_NAME, 'callback': SERVICE_CALLBACK}
PROMPT = '- Callback number: "412-555-0199"'


def test_the_card_line_comes_from_the_sealed_words():
    assert _service_line(SERVICE, OPENING, PROMPT) == {
        'name': SERVICE_NAME, 'number': '+1 412 555 0199'}


@pytest.mark.parametrize('service,first,prompt', [
    (SERVICE, OPENING.replace('Example Call Service', 'Another Service'),
     PROMPT),
    (SERVICE, OPENING, PROMPT.replace('0199', '0198')),
    (dict(SERVICE, callback='+14125550198'), OPENING, PROMPT),
    (dict(SERVICE, name='Another Service'), OPENING, PROMPT),
    (dict(SERVICE, name=''), OPENING, PROMPT),
    # A prefix of the spoken name is not the spoken name.
    (dict(SERVICE, name='Example Call'), OPENING, PROMPT),
    (dict(SERVICE, name='   '), OPENING, PROMPT),
    (None, OPENING, PROMPT),
    ({'name': SERVICE_NAME}, OPENING, PROMPT),
    (dict(SERVICE, callback='4125550199'), OPENING, PROMPT),
    (SERVICE, None, PROMPT),
    (SERVICE, OPENING, None),
])
def test_a_card_line_the_words_do_not_bear_out_is_not_shown(service, first,
                                                            prompt):
    assert _service_line(service, first, prompt) is None


def test_the_card_says_when_the_words_do_not_show_the_service(
        client, app, tenant_id, auth_headers):
    """A plan with a service its words do not bear out: the card says so
    instead of staying silent about who the caller names."""
    resp = _propose(client, auth_headers, _seed(app, tenant_id, True))
    action_id = resp.get_json()['id']
    resp = client.post('/r6/actions/%s/commit' % action_id,
                       headers=auth_headers)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    with app.app_context():
        row = db.session.get(ProposedAction, action_id)
        row.payload_json = json.dumps(dict(
            row.payload, first_message=OPENING.replace(
                'Example Call Service', 'Another Service')))
        db.session.commit()
    resp = client.get('/r6/actions/%s/review' % action_id,
                      headers=dict(auth_headers,
                                   **{'X-Internal-Secret': SECRET}))
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert 'id="service-unconfirmed"' in page
    assert 'id="service-identification"' not in page


def test_a_plan_without_a_service_shows_no_line_or_warning(app):
    plan = {'first_message': OPENING, 'agent_prompt': PROMPT}
    with app.app_context():
        card = _call_card(types.SimpleNamespace(payload=plan,
                                                expires_at=None))
    assert card['service'] is None and card['service_unconfirmed'] is False
