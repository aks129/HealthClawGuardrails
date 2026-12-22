"""The delegated-call builder: the only way a call plan is staged.

The assistant passes a playbook id, a saved contact id and enum choices. The
engine builds the plan from the person's saved contact and attested facts,
renders the script once and seals it. Synthetic data only. These tests run
against a person-identified copy of office-info, which ships
service-identified (tests/call_playbook_helpers.py); the service path is in
test_call_service_identification.py.

MUTATIONS, each caught by the test named beside it:
  remove the /propose refusal for the kind   -> ..._generic_propose_refuses_the_kind
  make an unset tenant list mean allow-all   -> ..._unset_tenant_list_refuses
  skip the number intersection               -> ..._number_off_the_allowlist_is_refused
  read the window in the server's time zone  -> ..._outside_the_office_window_names_the_next
  allow `stated` for identity facts          -> ..._identity_from_the_assistant_is_refused
  fall back to the generic to_dict           -> ..._a_tenant_token_reads_no_values
  seal a playbook reference, not the prompt  -> ..._a_playbook_edit_leaves_the_sealed_prompt
  drop the preamble-facts check              -> ..._missing_facts_are_named
  screen numbers with the red-flag lexicon   -> ..._a_911_inside_a_number_is_not_an_emergency
  drop the boot import                       -> ..._a_fresh_process_serves_the_route
  drop the audit row from a refusal          -> ..._every_refusal_after_the_grant_is_audited
  card value from the renderer, not the fact -> ..._profile_disclosures_are_the_stored_facts_verbatim
  register an executor for the kind          -> ..._no_executor_is_registered_for_the_kind
  drop tenant_id from the facts query        -> ..._another_tenants_facts_are_never_used
  `<` -> `<=` at 17:00, or `<=` -> `<` at 09:00 -> ..._the_window_edges
  let Sunday be a calling day                -> ..._the_window_edges
  drop Saturday from the calling days        -> ..._the_window_edges
  register an executor for the kind          -> ..._an_approved_plan_fails_at_confirm
  make register_all register nothing         -> ..._no_executor_is_registered_for_the_kind
  ignore the card gate (CARD_READY = False)  -> ..._the_route_refuses_while_the_card_gate_is_shut
  return the payload from commit or confirm  -> ..._an_approved_plan_fails_at_confirm

One mutation maps to two tests: registering an executor for the kind turns
both ..._no_executor_is_registered_for_the_kind and
..._an_approved_plan_fails_at_confirm red.
  let an unknown time zone raise             -> ..._an_unknown_time_zone_is_refused_not_crashed
  omit the quote fields from the schema      -> ..._seals_a_typed_outcome_schema,
                                                ..._enum_outcome_seals_its_values,
                                                ..._every_playbook_has_one_outcome_list
  drop enum values from the schema           -> ..._seals_a_typed_outcome_schema,
                                                ..._enum_outcome_seals_its_values
  put each quote before its field            -> ..._every_playbook_has_one_outcome_list
  render's own field list, engine fields dropped -> test_call_playbooks
                                                ..._add_the_engine_owned_ones
  wrong party given a number (person path)   -> ..._builds_and_seals_the_plan
  person plan seals a service key            -> ..._builds_and_seals_the_plan

The two time-zone mutations above read the window in the server's zone and
in UTC. On a host whose zone is UTC they are the same mutation.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from models import db
from r6.actions import calls
from r6.actions import errors
from r6.actions.confirmations import issue_confirmation
from r6.actions.contacts import DelegationContact
from r6.actions.facts import DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.playbooks import (COMMON_OUTCOME_FIELDS, PLAYBOOK_DIR,
                                  load_all, outcome_field_names,
                                  outcome_schema)
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token
from tests.approval_helpers import approval_headers
from tests.call_playbook_helpers import playbooks_with_person_office_info

NAME = 'Sentinelle'
CALLBACK = '+14125550177'
LABEL = 'Corner Sentinel Pharmacy'
NUMBER = '+14125550142'
# Tuesday 15:00 UTC: 10:00 in New York, inside the window both ways.
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _enabled(monkeypatch, tenant_id):
    # The card gate is open as shipped; tests/actions/test_delegated_call_
    # gate.py pins it to the card and the confirm re-checks.
    monkeypatch.setattr(calls, 'CARD_READY', True)
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', tenant_id)
    monkeypatch.delenv('DELEGATED_CALLS_NUMBERS', raising=False)
    monkeypatch.setattr(calls, '_now', lambda: TUESDAY)
    # office-info ships service-identified; these tests cover the
    # person-identified path (tests/call_playbook_helpers.py).
    monkeypatch.setattr(calls, 'PLAYBOOKS',
                        playbooks_with_person_office_info())


def _seed(app, tenant_id, tz='America/New_York', status='active',
          facts=True):
    with app.app_context():
        contact = DelegationContact(tenant_id=tenant_id, label=LABEL,
                                    phone_e164=NUMBER, callee_kind='pharmacy',
                                    tz=tz, status=status)
        db.session.add(contact)
        if facts:
            for key, value in (('preferred_name', NAME),
                               ('callback_phone', CALLBACK)):
                db.session.merge(DelegationFact(tenant_id=tenant_id, key=key,
                                                value=value))
        db.session.commit()
        return contact.id


def _propose(client, headers, contact_id, stated=None, **extra):
    body = dict({'playbook_id': 'office-info', 'contact_id': contact_id,
                 'stated': {'topic': 'hours'} if stated is None else stated},
                **extra)
    return client.post('/r6/actions/calls/propose', headers=headers, json=body)


def _rows(app, tenant_id):
    with app.app_context():
        return ProposedAction.query.filter_by(tenant_id=tenant_id).count()


def test_builds_and_seals_the_plan(client, app, tenant_id, auth_headers):
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    assert resp.status_code == 201, resp.get_data(as_text=True)
    with app.app_context():
        plan = db.session.get(ProposedAction, resp.get_json()['id']).payload
        detail = ' '.join(r.detail or '' for r in AuditEventRecord.query
                          .filter_by(tenant_id=tenant_id).all())
    assert plan['contact']['phone_e164'] == NUMBER
    # Version 2: office-info gained "identifies" (service identification).
    assert plan['playbook'] == {'id': 'office-info', 'version': 2}
    assert [d['slot'] for d in plan['disclosures']] == [
        'preferred_name', 'callback_phone', 'topic']
    assert NAME in plan['first_message'] and LABEL in plan['agent_prompt']
    assert plan['limits'] == {'max_duration_s': 600}
    assert 'playbook=office-info@2' in detail
    for value in (NAME, LABEL, NUMBER, '412-555-0177'):
        assert value not in detail
    # A person-identified call names the person and seals no service.
    assert 'service' not in plan
    prompt = plan['agent_prompt']
    assert '- Calling for: "%s"' % NAME in prompt
    assert ('If not, apologize, say goodbye and end the call.\n\n'
            'Step 2,') in prompt
    assert ('Step 3, closing. Say that the person named in the call details '
            'can be reached at the callback number below. Then thank them, '
            'say goodbye and end the call.\n'
            '- Callback number: "412-555-0177"') in prompt


def test_the_plan_seals_a_typed_outcome_schema(client, app, tenant_id,
                                               auth_headers):
    """The extraction schema is sealed with the plan, so the voice adapter
    reads every type and enum value from the approved payload and nothing
    else. Each field has a sibling for the callee's exact words."""
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    with app.app_context():
        plan = db.session.get(ProposedAction, resp.get_json()['id']).payload

    def typed(name, kind, values=None):
        field = {'name': name, 'type': kind}
        if values is not None:
            field['values'] = values
        return [field, {'name': name + '_quote', 'type': 'string'}]

    assert plan['outcome_schema'] == {'fields': (
        typed('answer_given', 'bool') + typed('answer_time', 'datetime')
        + typed('reached', 'enum', ['human', 'voicemail', 'ivr', 'none'])
        + typed('business_confirmed', 'bool')
        + typed('callee_advised_urgent_care', 'bool')
        + typed('follow_up', 'enum',
                ['none', 'person_to_call', 'office_will_call', 'unknown']))}
    assert plan['outcome_fields'] == outcome_field_names(
        plan['outcome_schema'])


def test_every_playbook_has_one_outcome_list():
    """The plan's outcome_fields and its schema come from one function, for
    every shipped playbook: the names, in order, each followed by its quote
    sibling, none repeated."""
    books = load_all()
    assert 'office-info' in books   # an empty loop would prove nothing
    for playbook in books.values():
        fields = outcome_schema(playbook)['fields']
        names = [f['name'] for f in fields]
        assert len(names) == len(set(names))
        expected = list(playbook.outcome) + list(COMMON_OUTCOME_FIELDS)
        assert outcome_field_names({'fields': fields}) == expected
        assert names[1::2] == [n + '_quote' for n in expected]
        assert {f['type'] for f in fields[1::2]} == {'string'}


def test_generic_propose_refuses_the_kind(client, app, tenant_id,
                                          auth_headers):
    resp = client.post('/r6/actions/propose', headers=auth_headers, json={
        'kind': 'delegated-call', 'payload': {'body': 'Call them.'}})
    assert resp.status_code == 400
    assert '/r6/actions/calls/propose' in resp.get_json()['error']
    assert _rows(app, tenant_id) == 0


@pytest.mark.parametrize('allowed', ['', 'some-other-tenant'])
def test_unset_tenant_list_refuses(client, app, tenant_id, auth_headers,
                                   monkeypatch, allowed):
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', allowed)
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    assert resp.status_code == 503
    assert resp.get_json()['error_code'] == 'calls_not_enabled'
    assert _rows(app, tenant_id) == 0


def test_number_off_the_allowlist_is_refused(client, app, tenant_id,
                                             auth_headers, monkeypatch):
    monkeypatch.setenv('DELEGATED_CALLS_NUMBERS', '+14125550100')
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    assert resp.status_code == 422
    assert resp.get_json()['error_code'] == 'contact_not_allowlisted'
    monkeypatch.setenv('DELEGATED_CALLS_NUMBERS', '+14125550100,' + NUMBER)
    assert _propose(client, auth_headers,
                    _seed(app, tenant_id)).status_code == 201


@pytest.mark.parametrize('local,opens', [
    # 09:00 exactly is inside the window.
    (datetime(2026, 12, 15, 9, 0), None),
    (datetime(2026, 12, 15, 8, 59), '2026-12-15T09:00:00-05:00'),
    (datetime(2026, 12, 15, 16, 59), None),
    # 17:00 exactly is outside it: tomorrow at 09:00.
    (datetime(2026, 12, 15, 17, 0), '2026-12-16T09:00:00-05:00'),
    # Saturday is a calling day.
    (datetime(2026, 12, 19, 10, 0), None),
    # Sunday midday: Monday at 09:00.
    (datetime(2026, 12, 20, 12, 0), '2026-12-21T09:00:00-05:00'),
])
def test_the_window_edges(local, opens):
    zone = calls.ZoneInfo('America/New_York')
    got = calls.next_window_opens(
        local.replace(tzinfo=zone).astimezone(timezone.utc), zone)
    assert (got.isoformat() if got else None) == opens


def test_an_unknown_time_zone_is_refused_not_crashed(client, app, tenant_id,
                                                     auth_headers):
    # The store refuses an unknown zone on save (contacts._valid_tz); a row
    # can still outlive its zone, so the builder answers rather than raise.
    resp = _propose(client, auth_headers, _seed(app, tenant_id,
                                                tz='Mars/Olympus_Mons'))
    assert resp.status_code == 422
    assert _rows(app, tenant_id) == 0


@pytest.mark.parametrize('tz,now,opens', [
    # 07:00 in Los Angeles: opens at 09:00 today.
    ('America/Los_Angeles', TUESDAY, '2026-12-15T09:00:00-08:00'),
    # Past midnight in Tokyo, Wednesday: opens at 09:00 that day.
    ('Asia/Tokyo', TUESDAY, '2026-12-16T09:00:00+09:00'),
    # Saturday 17:30 in New York: no Sunday calls, so Monday.
    ('America/New_York', datetime(2026, 12, 19, 22, 30, tzinfo=timezone.utc),
     '2026-12-21T09:00:00-05:00'),
])
def test_outside_the_office_window_names_the_next(client, app, tenant_id,
                                                  auth_headers, monkeypatch,
                                                  tz, now, opens):
    monkeypatch.setattr(calls, '_now', lambda: now)
    resp = _propose(client, auth_headers, _seed(app, tenant_id, tz=tz))
    assert resp.status_code == 422
    assert resp.get_json()['error_code'] == 'outside_calling_hours'
    assert resp.get_json()['next_window'] == opens
    assert _rows(app, tenant_id) == 0


def _with_member_id_slot(tmp_path):
    raw = json.loads((PLAYBOOK_DIR / 'office-info.json').read_text())
    raw['identifies'] = 'person'
    raw['slots']['member_id'] = {'type': 'member_id', 'sources': ['profile'],
                                 'label': 'Member ID', 'required': False}
    (tmp_path / 'office-info.json').write_text(json.dumps(raw))
    return load_all(tmp_path)


@pytest.mark.parametrize('key', ['preferred_name', 'legal_name', 'member_id'])
def test_identity_from_the_assistant_is_refused(client, app, tenant_id,
                                                auth_headers, monkeypatch,
                                                tmp_path, key):
    monkeypatch.setattr(calls, 'PLAYBOOKS', _with_member_id_slot(tmp_path))
    resp = _propose(client, auth_headers, _seed(app, tenant_id),
                    stated={'topic': 'hours', key: 'Other Person'})
    assert resp.status_code == 422
    assert resp.get_json()['errors'] == [key]
    assert 'Other Person' not in resp.get_data(as_text=True)
    assert _rows(app, tenant_id) == 0


def test_a_tenant_token_reads_no_values(client, app, tenant_id, auth_headers):
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    status = client.get('/r6/actions/%s' % resp.get_json()['id'], headers={
        'X-Tenant-Id': tenant_id,
        'X-Step-Up-Token': generate_step_up_token(tenant_id)})
    assert status.status_code == 200
    for body in (resp.get_data(as_text=True), status.get_data(as_text=True)):
        for value in (NAME, LABEL, NUMBER, '412-555-0177', 'agent_prompt',
                      'payload', 'opening hours'):
            assert value not in body
    assert status.get_json()['to'] == 'a saved contact'
    assert {'slot': 'topic', 'source': 'stated'} in \
        status.get_json()['disclosures']


def test_a_playbook_edit_leaves_the_sealed_prompt(client, app, tenant_id,
                                                  auth_headers, monkeypatch,
                                                  tmp_path):
    contact_id = _seed(app, tenant_id)
    aid = _propose(client, auth_headers, contact_id).get_json()['id']
    with app.app_context():
        action = db.session.get(ProposedAction, aid)
        sealed = action.payload['agent_prompt']
        issue_confirmation(aid, approved_via='review-page', ttl_minutes=15,
                           payload_json=action.payload_json)
        db.session.commit()

    shutil.copy(PLAYBOOK_DIR / 'office-info.json', tmp_path)
    path = tmp_path / 'office-info.json'
    path.write_text(path.read_text().replace('your opening hours',
                                             'what time you open'))
    monkeypatch.setattr(calls, 'PLAYBOOKS', load_all(tmp_path))
    fresh = _propose(client, auth_headers, contact_id).get_json()['id']

    with app.app_context():
        db.session.expire_all()
        action = db.session.get(ProposedAction, aid)
        assert action.payload['agent_prompt'] == sealed
        assert 'your opening hours' in sealed
        assert 'what time you open' in db.session.get(
            ProposedAction, fresh).payload['agent_prompt']


def test_profile_disclosures_are_the_stored_facts_verbatim(client, app,
                                                          tenant_id,
                                                          auth_headers):
    # The approval card shows the sealed disclosures. A value read from the
    # person's saved details is sealed as stored: no grouping, no reshaping.
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    with app.app_context():
        plan = db.session.get(ProposedAction, resp.get_json()['id']).payload
        stored = {f.key: f.value for f in
                  DelegationFact.query.filter_by(tenant_id=tenant_id)}
    profile = {d['slot']: d['value'] for d in plan['disclosures']
               if d['source'] == 'profile'}
    assert profile == {'preferred_name': NAME, 'callback_phone': CALLBACK}
    assert profile == {k: stored[k] for k in profile}


def test_another_tenants_facts_are_never_used(client, app, tenant_id,
                                              auth_headers):
    _seed(app, 'calls-facts-other')
    resp = _propose(client, auth_headers, _seed(app, tenant_id, facts=False))
    assert resp.status_code == 422
    assert resp.get_json()['errors'] == ['preferred_name', 'callback_phone']
    assert _rows(app, tenant_id) == 0


def test_no_executor_is_registered_for_the_kind(app, monkeypatch):
    # Nothing places a delegated call until an executor is enabled on
    # purpose; with no voice provider configured, none is registered.
    from r6.actions.rails import register_all
    from r6.actions.registry import _clear, get_executor
    monkeypatch.delenv('VOICE_PROVIDER', raising=False)
    _clear()
    register_all()
    # The control: registration ran, so the absence below means something.
    assert get_executor('webhook-poster') is not None
    assert get_executor('delegated-call') is None, (
        'an executor for delegated-call is registered with no voice '
        'provider set; the builder PR shipped with none')


def test_an_approved_plan_fails_at_confirm(client, app, tenant_id,
                                           auth_headers, action_registry,
                                           monkeypatch, fake_providers):
    monkeypatch.delenv('VOICE_PROVIDER', raising=False)
    aid = _propose(client, auth_headers, _seed(app, tenant_id)).get_json()['id']
    commit = client.post('/r6/actions/%s/commit' % aid, headers=auth_headers)
    assert commit.status_code == 202
    resp = client.post('/r6/actions/%s/confirm' % aid, json={},
                       headers=approval_headers(app, auth_headers, aid))
    assert resp.status_code == 502, resp.get_data(as_text=True)
    # Neither answer carries the plan's values or script.
    for body in (commit.get_data(as_text=True), resp.get_data(as_text=True)):
        for value in (NAME, LABEL, NUMBER, CALLBACK, '412-555-0177',
                      'agent_prompt', 'opening hours'):
            assert value not in body
    assert resp.get_json()['error_code'] == errors.PROVIDER_NOT_CONFIGURED
    assert fake_providers == []
    with app.app_context():
        row = db.session.get(ProposedAction, aid)
        assert row.status == 'failed'
        assert row.provider_request_at is None


def test_the_route_refuses_while_the_card_gate_is_shut(client, app,
                                                       tenant_id,
                                                       auth_headers,
                                                       monkeypatch):
    # Every setting an operator could use to turn calls on is set; with
    # the gate shut the route still stages nothing.
    monkeypatch.setattr(calls, 'CARD_READY', False)
    monkeypatch.setenv('VOICE_PROVIDER', 'fake')
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://engine.example.test')
    monkeypatch.setenv('DELEGATED_CALLS_NUMBERS', NUMBER)
    resp = _propose(client, auth_headers, _seed(app, tenant_id))
    assert resp.status_code == 503
    assert resp.get_json()['error_code'] == 'calls_not_enabled'
    assert _rows(app, tenant_id) == 0
    assert _refusal_rows(app, tenant_id) == [
        'call plan refused; reason=card_not_ready']


def _refusal_rows(app, tenant_id):
    with app.app_context():
        return [r.detail for r in AuditEventRecord.query.filter_by(
            tenant_id=tenant_id, outcome='failure').all()]


def _enable_none(app, tenant_id, monkeypatch, client, headers):
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', '')
    return _propose(client, headers, _seed(app, tenant_id))


def _bad_body(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id), extra='x')


def _unknown_playbook(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id),
                    playbook_id='no-such-playbook')


def _identity(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id),
                    stated={'topic': 'hours', 'legal_name': 'Other Person'})


def _unknown_contact(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, 'c_no_such_contact')


def _suspended(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id, status='suspended'))


def _not_allowlisted(app, tenant_id, monkeypatch, client, headers):
    monkeypatch.setenv('DELEGATED_CALLS_NUMBERS', '+14125550100')
    return _propose(client, headers, _seed(app, tenant_id))


def _bad_zone(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id, tz='Mars/Olympus'))


def _closed_hours(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers,
                    _seed(app, tenant_id, tz='America/Los_Angeles'))


def _no_facts(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id, facts=False))


def _unrenderable(app, tenant_id, monkeypatch, client, headers):
    return _propose(client, headers, _seed(app, tenant_id),
                    stated={'topic': 'no_such_topic'})


@pytest.mark.parametrize('make,status,reason', [
    (_enable_none, 503, 'calls_not_enabled'),
    (_bad_body, 400, 'bad_request'),
    (_unknown_playbook, 404, 'unknown_playbook'),
    (_identity, 422, 'identity_from_assistant'),
    (_unknown_contact, 404, 'unknown_contact'),
    (_suspended, 422, 'contact_suspended'),
    (_not_allowlisted, 422, 'contact_not_allowlisted'),
    (_bad_zone, 422, 'contact_time_zone_unknown'),
    (_closed_hours, 422, 'outside_calling_hours'),
    (_no_facts, 422, 'facts_missing'),
    (_unrenderable, 422, 'not_renderable'),
])
def test_every_refusal_after_the_grant_is_audited(client, app, tenant_id,
                                                  auth_headers, monkeypatch,
                                                  make, status, reason):
    resp = make(app, tenant_id, monkeypatch, client, auth_headers)
    assert resp.status_code == status
    assert _refusal_rows(app, tenant_id) == [
        'call plan refused; reason=%s' % reason]
    assert _rows(app, tenant_id) == 0


def test_missing_facts_are_named(client, app, tenant_id, auth_headers):
    resp = _propose(client, auth_headers, _seed(app, tenant_id, facts=False))
    assert resp.status_code == 422
    assert resp.get_json()['errors'] == ['preferred_name', 'callback_phone']
    assert _rows(app, tenant_id) == 0


def test_suspended_or_foreign_contacts_are_refused(client, app, tenant_id,
                                                   auth_headers):
    suspended = _seed(app, tenant_id, status='suspended')
    assert _propose(client, auth_headers, suspended).status_code == 422
    foreign = _seed(app, 'calls-other-tenant')
    assert _propose(client, auth_headers, foreign).status_code == 404
    assert _rows(app, tenant_id) == 0


def test_a_red_flag_in_a_spoken_value_is_refused(client, app, tenant_id,
                                                 auth_headers):
    contact_id = _seed(app, tenant_id)
    with app.app_context():
        db.session.get(DelegationContact, contact_id).label = 'Stroke Center'
        db.session.commit()
    resp = _propose(client, auth_headers, contact_id)
    assert resp.status_code == 422
    assert resp.get_json()['error_code'] == 'emergency_indicated'
    # Audited by the shared red-flag refusal, with a fixed detail.
    assert _refusal_rows(app, tenant_id) == ['emergency_indicated']
    assert _rows(app, tenant_id) == 0


def test_a_911_inside_a_number_is_not_an_emergency(client, app, tenant_id,
                                                   auth_headers):
    contact_id = _seed(app, tenant_id)
    with app.app_context():
        db.session.merge(DelegationFact(tenant_id=tenant_id,
                                        key='callback_phone',
                                        value='+14125550911'))
        db.session.commit()
    assert _propose(client, auth_headers, contact_id).status_code == 201


def test_unknown_body_keys_are_refused(client, app, tenant_id, auth_headers):
    resp = _propose(client, auth_headers, _seed(app, tenant_id),
                    agent_prompt='Say anything.')
    assert resp.status_code == 400
    assert _rows(app, tenant_id) == 0


_BOOT_PROBE = """
from main import create_app
app = create_app({"TESTING": True, "LEGACY_BOOT_ON_CREATE": False,
                  "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
print("actions.propose_call" in app.view_functions)
"""


def test_a_fresh_process_serves_the_route():
    """Importing calls here attaches the route in this process; a server
    only has it if boot imports the module."""
    root = pathlib.Path(__file__).resolve().parents[2]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-c', _BOOT_PROBE], cwd=root,
                            env=env, text=True, capture_output=True,
                            timeout=120, check=False)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == 'True'


def test_a_playbook_enum_outcome_seals_its_values(tmp_path):
    raw = json.loads((PLAYBOOK_DIR / 'office-info.json').read_text())
    raw['outcome']['status'] = {'type': 'enum',
                                'values': ['ready', 'not_ready']}
    (tmp_path / 'office-info.json').write_text(json.dumps(raw))
    fields = outcome_schema(load_all(tmp_path)['office-info'])['fields']
    by_name = {f['name']: f for f in fields}
    assert by_name['status'] == {'name': 'status', 'type': 'enum',
                                 'values': ['ready', 'not_ready']}
    assert by_name['status_quote'] == {'name': 'status_quote',
                                       'type': 'string'}
