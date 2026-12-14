"""The delegated-call builder: the only way a call plan is staged.

The assistant passes a playbook id, a saved contact id and enum choices. The
engine builds the plan from the person's saved contact and attested facts,
renders the script once and seals it. Synthetic data only.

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
  omit the quote fields from the schema      -> ..._seals_a_typed_outcome_schema
  drop enum values from the schema           -> ..._seals_a_typed_outcome_schema,
                                                ..._enum_outcome_seals_its_values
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
from r6.actions.confirmations import (approved_digests, issue_confirmation,
                                      payload_digest)
from r6.actions.contacts import DelegationContact
from r6.actions.facts import DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.playbooks import PLAYBOOK_DIR, load_all
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token

NAME = 'Sentinelle'
CALLBACK = '+14125550177'
LABEL = 'Corner Sentinel Pharmacy'
NUMBER = '+14125550142'
# Tuesday 15:00 UTC: 10:00 in New York, inside the window both ways.
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _enabled(monkeypatch, tenant_id):
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', tenant_id)
    monkeypatch.delenv('DELEGATED_CALLS_NUMBERS', raising=False)
    monkeypatch.setattr(calls, '_now', lambda: TUESDAY)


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
    assert plan['playbook'] == {'id': 'office-info', 'version': 1}
    assert [d['slot'] for d in plan['disclosures']] == [
        'preferred_name', 'callback_phone', 'topic']
    assert NAME in plan['first_message'] and LABEL in plan['agent_prompt']
    assert plan['limits'] == {'max_duration_s': 600}
    assert 'playbook=office-info@1' in detail
    for value in (NAME, LABEL, NUMBER, '412-555-0177'):
        assert value not in detail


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
    names = [f['name'] for f in plan['outcome_schema']['fields']]
    for field in plan['outcome_fields']:
        assert field + '_quote' in names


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
        assert [c.payload_digest for c in approved_digests(aid)] == [
            payload_digest(action.payload_json)]
        assert 'what time you open' in db.session.get(
            ProposedAction, fresh).payload['agent_prompt']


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
    fields = calls._outcome_schema(load_all(tmp_path)['office-info'])['fields']
    assert fields[4:6] == [
        {'name': 'status', 'type': 'enum', 'values': ['ready', 'not_ready']},
        {'name': 'status_quote', 'type': 'string'}]
