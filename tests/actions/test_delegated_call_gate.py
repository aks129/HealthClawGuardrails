"""The human gate, hardened for delegated calls.

A call that connected to anything said something to someone, so it never
ends `completed`: a provider's "completed" lands as needs_review, and a
direct write of `completed` raises. The card is shown only through the
approval relay. Confirm re-checks the facts the plan was built on, after
the claim and before any provider request. Synthetic data only; the
executor is a stub registered by each test.

MUTATIONS, each caught by the test named beside it. Each was applied in its
own run against the named test, with PYTHONDONTWRITEBYTECODE=1, __pycache__
purged, on a committed tree, and the replacement count asserted to be 1; a
mutation named against several tests was run once per test.
  verdict_state bypassed at the confirm resolver -> ..._completed_at_confirm_...
  verdict_state bypassed at the reaper           -> ..._completed_at_reconcile_...
  the same, with the real rail                   -> ..._whatever_the_rail_says
  the NEVER_COMPLETES guard deleted              -> ..._a_direct_completed_raises
  the review GET accepts a write token           -> ..._review_get_needs_the_relay_secret
  the disclosure loop omitted from the card      -> ..._the_card_shows_every_disclosure_...
                                                    and ..._the_card_gate_is_open_with_...
  a disclosure value reformatted on the card     -> ..._exactly_as_stored
  the opening-line claim not read from the plan  -> ..._the_opening_line_claim_follows_...
  the name match made case-sensitive             -> ..._the_opening_line_claim_follows_...
  every will-not line shown whatever the prompt  -> ..._a_will_not_line_whose_rule_is_gone_...
  the card's will-not loop omitted               -> ..._every_will_not_line_is_a_rule_...
  the no-limits line dropped                     -> ..._a_prompt_with_none_of_the_limits_...
  "only ask and listen" shown whatever the prompt -> ..._without_the_agree_rule_...
  the in-flight check narrowed to 'executing'    -> ..._a_second_call_in_flight_...[unknown]
  the number shown only grouped                  -> ..._the_card_shows_every_disclosure_...
  the dialled claim kept after a lost race       -> ..._loses_the_race_claims_only_...
  the generic callback resolves any kind         -> ..._the_generic_callback_cannot_resolve_...
  contact compared against the payload           -> ..._an_edited_number_is_stale
  an unknown zone at confirm not refused         -> ..._whose_zone_is_gone_is_stale
  hours read in the server's time zone           -> ..._outside_hours_at_confirm_...
  DELEGATED_CALLS_HOURS ignored                  -> ..._calling_hours_are_configuration
  either any-time list ignored                   -> ..._only_a_listed_number_...
  confirm still using the window                 -> ..._only_a_listed_number_...
  the in-flight check dropped                    -> ..._a_second_call_in_flight_...
  off by one on the daily cap                    -> ..._the_fourth_call_today_...
  no per-kind cap value                          -> ..._the_caps_are_configuration
  the per-contact cap dropped                    -> ..._a_third_call_to_one_contact_...
  refused calls counted in the tenant cap        -> ..._do_not_spend_the_tenant_cap
  refused calls counted in the contact cap       -> ..._do_not_spend_the_contact_cap
  the tenant re-check dropped                    -> ..._a_tenant_turned_off_...
  the confirm re-check call removed              -> ..._an_edited_number_is_stale
                                                    and ..._the_card_gate_is_open_with_...
  the refusal audit row dropped                  -> each re-check refusal's test, run
                                                    separately: ..._an_edited_number_...,
                                                    ..._a_paused_contact_..., ..._zone_is_gone_...,
                                                    ..._outside_hours_at_confirm_...,
                                                    ..._a_second_call_in_flight_...,
                                                    ..._a_third_call_to_one_contact_...,
                                                    ..._a_tenant_turned_off_...
  CARD_READY set back to False                   -> ..._the_card_gate_is_open_with_...
"""

import html
from datetime import datetime, timezone

import pytest

from models import db
from r6.actions import calls, errors, registry
from r6.actions.contacts import DelegationContact
from r6.actions.facts import DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.registry import ExecutionResult
from r6.actions.state import IllegalTransition, transition_action
from r6.models import AuditEventRecord
from tests.approval_helpers import approval_headers
from tests.call_playbook_helpers import playbooks_with_person_office_info

NAME = 'Sentinelle'
CALLBACK = '+14125550177'
LABEL = 'Corner Sentinel Pharmacy'
NUMBER = '+14125550142'
OTHER_NUMBER = '+14125550143'
SECRET = 'relay-secret-for-tests'
# Tuesday 15:00 UTC: 10:00 in New York, inside the window.
TUESDAY = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


class _StubCalls:
    """Stands in for the voice rail. Returns `result` and counts calls."""
    kind = 'delegated-call'
    required_env = ()

    def __init__(self):
        self.result = ExecutionResult(status='needs_review',
                                      outcome={'code': 'answered'})
        self.reconciled = ExecutionResult(status='completed')
        self.placed = []

    def validate(self, payload):
        return []

    def execute(self, action):
        self.placed.append(action.id)
        return self.result

    def reconcile(self, action):
        return self.reconciled


@pytest.fixture
def stub(monkeypatch):
    ex = _StubCalls()
    monkeypatch.setitem(registry._REGISTRY, 'delegated-call', ex)
    return ex


@pytest.fixture(autouse=True)
def _enabled(monkeypatch, tenant_id):
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', tenant_id)
    for name in ('DELEGATED_CALLS_NUMBERS', 'DELEGATED_CALLS_HOURS',
                 'DELEGATED_CALLS_ANYTIME_NUMBERS',
                 'DELEGATED_CALLS_DAILY_CAP',
                 'DELEGATED_CALLS_CONTACT_DAILY_CAP'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    _clock(monkeypatch, TUESDAY)
    # office-info ships service-identified; these tests cover the
    # person-identified path (tests/call_playbook_helpers.py).
    monkeypatch.setattr(calls, 'PLAYBOOKS',
                        playbooks_with_person_office_info())


def _clock(monkeypatch, at):
    monkeypatch.setattr(calls, '_now', lambda: at)


def _seed(app, tenant_id, number=NUMBER, tz='America/New_York'):
    with app.app_context():
        contact = DelegationContact(tenant_id=tenant_id, label=LABEL,
                                    phone_e164=number, callee_kind='pharmacy',
                                    tz=tz, status='active')
        db.session.add(contact)
        for key, value in (('preferred_name', NAME),
                           ('callback_phone', CALLBACK)):
            db.session.merge(DelegationFact(tenant_id=tenant_id, key=key,
                                            value=value))
        db.session.commit()
        return contact.id


def _staged(client, headers, contact_id):
    """Propose and commit: the call waits for the person's Approve."""
    resp = client.post('/r6/actions/calls/propose', headers=headers, json={
        'playbook_id': 'office-info', 'contact_id': contact_id,
        'stated': {'topic': 'hours'}})
    assert resp.status_code == 201, resp.get_data(as_text=True)
    action_id = resp.get_json()['id']
    resp = client.post('/r6/actions/%s/commit' % action_id, headers=headers)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    return action_id


def _confirm(client, headers, action_id):
    return client.post('/r6/actions/%s/confirm' % action_id, json={},
                       headers=approval_headers(client.application, headers,
                                                action_id))


def _call(client, headers, contact_id):
    return _confirm(client, headers, _staged(client, headers, contact_id))


def _row(app, action_id):
    with app.app_context():
        row = db.session.get(ProposedAction, action_id)
        db.session.expunge(row)
        return row


def _refused(resp, app, action_id, stub, code, reason=None, detail=None):
    assert resp.get_json()['error_code'] == code, resp.get_data(as_text=True)
    row = _row(app, action_id)
    assert row.status == 'failed' and row.outcome_summary == code
    assert row.provider_request_at is None
    assert action_id not in stub.placed
    if reason is not None:
        detail = ('call plan refused; reason=%s; at=confirm contact=%s'
                  % (reason, row.payload['contact']['id']))
    if detail is not None:
        with app.app_context():
            details = [r.detail for r in AuditEventRecord.query.filter_by(
                resource_id=action_id, outcome='failure').all()]
        assert details == [detail]


# -- completed is unreachable -----------------------------------------------

def test_a_provider_completed_at_confirm_lands_as_needs_review(
        client, app, tenant_id, auth_headers, stub):
    stub.result = ExecutionResult(status='completed', provider_ref='call-1')
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    row = _row(app, action_id)
    assert row.status == 'needs_review'
    assert row.external_ref == 'call-1'


def test_a_provider_completed_at_reconcile_lands_as_needs_review(
        app, tenant_id, stub):
    from r6.ops.routes import _apply_reconcile
    with app.app_context():
        action = ProposedAction(tenant_id=tenant_id, kind='delegated-call',
                                payload={'plan_version': 1})
        action.status = 'executing'
        db.session.add(action)
        db.session.commit()
        moved = _apply_reconcile(action, ExecutionResult(status='completed'))
        assert moved['to'] == 'needs_review'
        assert db.session.get(ProposedAction, action.id).status == \
            'needs_review'


def test_a_direct_completed_raises(app, tenant_id):
    with app.app_context():
        call = ProposedAction(tenant_id=tenant_id, kind='delegated-call',
                              payload={'plan_version': 1})
        text = ProposedAction(tenant_id=tenant_id, kind='sms',
                              payload={'body': 'x'})
        call.status = text.status = 'executing'
        db.session.add_all([call, text])
        db.session.commit()
        with pytest.raises(IllegalTransition):
            transition_action(call.id, ('executing',), 'completed', 'test')
        assert db.session.get(ProposedAction, call.id).status == 'executing'
        # Every other kind still completes.
        assert transition_action(text.id, ('executing',), 'completed', 'test')


# -- the card and who may see it --------------------------------------------

def test_review_get_needs_the_relay_secret(client, app, tenant_id,
                                          auth_headers, stub):
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    url = '/r6/actions/%s/review' % action_id
    # The agent's write token alone is not enough.
    resp = client.get(url, headers=auth_headers)
    assert resp.status_code == 401
    assert NAME not in resp.get_data(as_text=True)
    resp = client.get(url, headers=dict(auth_headers,
                                        **{'X-Internal-Secret': 'wrong'}))
    assert resp.status_code == 401
    resp = client.get(url, headers=dict(auth_headers,
                                        **{'X-Internal-Secret': SECRET}))
    assert resp.status_code == 200


def test_the_card_shows_every_disclosure_and_the_prompt(
        client, app, tenant_id, auth_headers, stub):
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    resp = client.get('/r6/actions/%s/review' % action_id,
                      headers=dict(auth_headers,
                                   **{'X-Internal-Secret': SECRET}))
    assert resp.status_code == 200
    page = html.unescape(resp.get_data(as_text=True))
    plan = _row(app, action_id).payload
    assert '+1 412 555 0142' in page and LABEL in page
    # The number exactly as stored, first; the grouped form is a reading aid.
    assert '<dd class="col-sm-8">%s\n' % NUMBER in page
    assert len(plan['disclosures']) == 3
    for d in plan['disclosures']:
        assert '<td>%s</td>' % d['label'] in page
        assert '<td>%s</td>' % d['value'] in page
    assert plan['agent_prompt'] in page
    assert plan['first_message'] in page
    assert 'It will only ask and listen.' in page
    assert 'it ends waiting for your review; it is never marked done' in page
    with app.app_context():
        detail = ' '.join(r.detail or '' for r in AuditEventRecord.query
                          .filter_by(tenant_id=tenant_id).all())
    for value in (NAME, LABEL, NUMBER, CALLBACK):
        assert value not in detail


def test_the_card_shows_saved_details_exactly_as_stored(
        client, app, tenant_id, auth_headers, stub):
    # The spoken prompt says the callback number in groups; the disclosure
    # row must show the stored value itself, not a reformatted one.
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    plan = _row(app, action_id).payload
    stored = {d['slot']: d['value'] for d in plan['disclosures']}
    assert stored['callback_phone'] == CALLBACK
    assert stored['preferred_name'] == NAME
    resp = client.get('/r6/actions/%s/review' % action_id,
                      headers=dict(auth_headers,
                                   **{'X-Internal-Secret': SECRET}))
    page = resp.get_data(as_text=True)
    assert '<td>%s</td>' % CALLBACK in page
    assert '<td>%s</td>' % NAME in page
    # When each was saved, in full.
    for d in plan['disclosures']:
        if d.get('attested_at'):
            assert 'saved %s' % d['attested_at'] in page


def test_the_opening_line_claim_is_read_from_the_plan(
        client, app, tenant_id, auth_headers, stub):
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    plan = _row(app, action_id).payload
    page = html.unescape(client.get(
        '/r6/actions/%s/review' % action_id,
        headers=dict(auth_headers, **{'X-Internal-Secret': SECRET}))
        .get_data(as_text=True))
    assert NAME in plan['first_message']
    assert 'Your name is said in the opening line' in page
    # Only the positive claim: the opening line itself is shown verbatim.
    assert 'Nothing else' not in page


@pytest.mark.parametrize('name,first,expected', [
    (NAME, 'Calling on behalf of %s.' % NAME, True),
    # Neither case nor punctuation hides the name.
    (NAME, 'CALLING ON BEHALF OF %s.' % NAME.upper(), True),
    ('Mary-Jo', 'Calling on behalf of mary jo.', True),
    (NAME, 'Calling for a customer.', False),
    ('', 'Calling for a customer.', False),
])
def test_the_opening_line_claim_follows_the_words(name, first, expected):
    from r6.actions.review import _name_in_opening
    disclosures = [{'slot': 'preferred_name', 'value': name},
                   {'slot': 'callback_phone', 'value': CALLBACK}]
    assert _name_in_opening(disclosures, first) is expected


def test_every_will_not_line_is_a_rule_in_the_prompt(
        client, app, tenant_id, auth_headers, stub):
    from r6.actions.review import WILL_NOT
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    prompt = _row(app, action_id).payload['agent_prompt']
    page = html.unescape(client.get(
        '/r6/actions/%s/review' % action_id,
        headers=dict(auth_headers, **{'X-Internal-Secret': SECRET}))
        .get_data(as_text=True))
    assert len(WILL_NOT) == 6
    for line, rules in WILL_NOT:
        # The prompt still gives the instruction the card summarizes...
        for rule in rules:
            assert rule in prompt, rule
        # ...and so the card shows the line.
        assert '<li>%s</li>' % line in page


@pytest.mark.parametrize('prompt', [None, '', 42, 'Talk freely.'])
def test_a_prompt_with_none_of_the_limits_says_so(app, prompt):
    from flask import render_template
    from r6.actions.review import _will_not
    assert _will_not(prompt) == []
    with app.test_request_context():
        page = render_template('_call_plan_card.html', kind_label='Call',
                               call={'disclosures': [], 'commitments': [],
                                     'will_not': _will_not(prompt)})
    assert ("This plan's instructions carry none of the usual\n      limits."
            in page)
    assert '<ul></ul>' not in page


def test_without_the_agree_rule_the_card_does_not_say_listen_only(app):
    import types
    from flask import render_template
    from r6.actions.review import AGREE_ONLY_TO_LISTED, _call_card
    from r6.actions.playbooks.render import CALL_RULES
    assert AGREE_ONLY_TO_LISTED in CALL_RULES

    def card(prompt):
        action = types.SimpleNamespace(expires_at=None, payload={
            'contact': {}, 'disclosures': [], 'commitments': [],
            'agent_prompt': prompt})
        with app.test_request_context():
            return html.unescape(render_template(
                '_call_plan_card.html', kind_label='Call',
                call=_call_card(action)))

    assert 'Nothing. It will only ask and listen.' in card(CALL_RULES)
    for prompt in (CALL_RULES.replace(AGREE_ONLY_TO_LISTED, ''), None):
        page = card(prompt)
        assert 'It will only ask and listen' not in page
        assert ("This plan's instructions do not limit what it may\n"
                "      agree to.") in page


def test_a_will_not_line_whose_rule_is_gone_is_not_shown():
    from r6.actions.review import WILL_NOT, _will_not
    prompt = '\n'.join(r for _, rules in WILL_NOT for r in rules)
    assert _will_not(prompt) == [line for line, _ in WILL_NOT]
    dropped, rules = WILL_NOT[2]
    assert dropped not in _will_not(prompt.replace(rules[0], ''))


# -- re-checks at confirm ---------------------------------------------------

def test_an_edited_number_is_stale(client, app, tenant_id, auth_headers,
                                   stub):
    contact_id = _seed(app, tenant_id)
    action_id = _staged(client, auth_headers, contact_id)
    with app.app_context():
        db.session.get(DelegationContact, contact_id).phone_e164 = \
            OTHER_NUMBER
        db.session.commit()
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 409
    _refused(resp, app, action_id, stub, errors.STALE_SOURCE_DATA,
             'contact_changed')


def test_a_paused_contact_is_stale(client, app, tenant_id, auth_headers,
                                   stub):
    contact_id = _seed(app, tenant_id)
    action_id = _staged(client, auth_headers, contact_id)
    with app.app_context():
        db.session.get(DelegationContact, contact_id).status = 'suspended'
        db.session.commit()
    _refused(_confirm(client, auth_headers, action_id), app, action_id, stub,
             errors.STALE_SOURCE_DATA, 'contact_changed')


def test_a_contact_whose_zone_is_gone_is_stale(client, app, tenant_id,
                                              auth_headers, stub):
    contact_id = _seed(app, tenant_id)
    action_id = _staged(client, auth_headers, contact_id)
    with app.app_context():
        db.session.get(DelegationContact, contact_id).tz = 'Nowhere/Gone'
        db.session.commit()
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 409
    _refused(resp, app, action_id, stub, errors.STALE_SOURCE_DATA,
             'contact_time_zone_unknown')


@pytest.mark.parametrize('tz,at', [
    # 17:01 in New York, the minute the window closes.
    ('America/New_York', datetime(2026, 12, 15, 22, 1, tzinfo=timezone.utc)),
    # 08:30 in Los Angeles, which is 16:30 UTC: inside 9-5 on the server's
    # clock, outside it in the office.
    ('America/Los_Angeles',
     datetime(2026, 12, 15, 16, 30, tzinfo=timezone.utc)),
])
def test_outside_hours_at_confirm_is_refused(client, app, tenant_id,
                                             auth_headers, stub, monkeypatch,
                                             tz, at):
    _clock(monkeypatch, datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc))
    action_id = _staged(client, auth_headers, _seed(app, tenant_id, tz=tz))
    _clock(monkeypatch, at)
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 422
    _refused(resp, app, action_id, stub, errors.OUTSIDE_CALLING_HOURS,
             'outside_calling_hours')


@pytest.mark.parametrize('listed,anytime,goes', [
    (NUMBER, NUMBER, True),
    (NUMBER, OTHER_NUMBER, False),        # another number's exception
    (NUMBER, '', False),
    ('', NUMBER, False),                  # no fixed list: the window applies
    (NUMBER + ',' + OTHER_NUMBER, OTHER_NUMBER + ', ' + NUMBER, True),
])
def test_only_a_listed_number_may_be_called_at_any_hour(
        client, app, tenant_id, auth_headers, stub, monkeypatch, listed,
        anytime, goes):
    """Sunday 03:00 in New York, at propose and again at confirm. MUTATION:
    drop either list from _next_opens, or use next_window_opens at confirm
    -> red."""
    night = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setenv('DELEGATED_CALLS_NUMBERS', listed)
    contact_id = _seed(app, tenant_id)
    action_id = _staged(client, auth_headers, contact_id)
    monkeypatch.setenv('DELEGATED_CALLS_ANYTIME_NUMBERS', anytime)
    _clock(monkeypatch, night)
    proposed = client.post('/r6/actions/calls/propose', headers=auth_headers,
                           json={'playbook_id': 'office-info',
                                 'contact_id': contact_id,
                                 'stated': {'topic': 'hours'}})
    resp = _confirm(client, auth_headers, action_id)
    if goes:
        assert proposed.status_code == 201, proposed.get_json()
        assert action_id in stub.placed
        return
    assert proposed.status_code == 422
    assert proposed.get_json()['error_code'] == errors.OUTSIDE_CALLING_HOURS
    _refused(resp, app, action_id, stub, errors.OUTSIDE_CALLING_HOURS,
             'outside_calling_hours')


@pytest.mark.parametrize('first_ends', ['executing', 'unknown'])
def test_a_second_call_in_flight_is_refused(client, app, tenant_id,
                                            auth_headers, stub, first_ends):
    # 'unknown': the provider may have dialled and nobody knows the outcome.
    stub.result = (
        ExecutionResult(status='executing', provider_ref='call-1')
        if first_ends == 'executing' else
        ExecutionResult(status='failed', error=errors.PROVIDER_ERROR,
                        outcome_unknown=True))
    first_id = _staged(client, auth_headers, _seed(app, tenant_id))
    _confirm(client, auth_headers, first_id)
    assert _row(app, first_id).status == first_ends
    action_id = _staged(client, auth_headers,
                        _seed(app, tenant_id, number=OTHER_NUMBER))
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 409
    _refused(resp, app, action_id, stub, errors.CALL_IN_PROGRESS,
             'call_in_progress')


def test_the_fourth_call_today_is_refused(client, app, tenant_id,
                                          auth_headers, stub):
    one, two = _seed(app, tenant_id), _seed(app, tenant_id,
                                            number=OTHER_NUMBER)
    for contact_id in (one, one, two):
        resp = _call(client, auth_headers, contact_id)
        assert resp.status_code == 200, resp.get_data(as_text=True)
    action_id = _staged(client, auth_headers, two)
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 429
    _refused(resp, app, action_id, stub, errors.DAILY_CAP_REACHED,
             detail='daily_cap_reached; kind=delegated-call cap=3')
    assert len(stub.placed) == 3


def test_a_third_call_to_one_contact_is_refused(client, app, tenant_id,
                                                auth_headers, stub):
    contact_id = _seed(app, tenant_id)
    for _ in range(2):
        assert _call(client, auth_headers, contact_id).status_code == 200
    action_id = _staged(client, auth_headers, contact_id)
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 429
    _refused(resp, app, action_id, stub, errors.DAILY_CAP_REACHED,
             'contact_daily_cap')


def test_the_caps_are_configuration(client, app, tenant_id, auth_headers,
                                    stub, monkeypatch):
    monkeypatch.setenv('DELEGATED_CALLS_DAILY_CAP', '1')
    assert _call(client, auth_headers,
                 _seed(app, tenant_id)).status_code == 200
    action_id = _staged(client, auth_headers,
                        _seed(app, tenant_id, number=OTHER_NUMBER))
    _refused(_confirm(client, auth_headers, action_id), app, action_id, stub,
             errors.DAILY_CAP_REACHED,
             detail='daily_cap_reached; kind=delegated-call cap=1')


def _refused_three_times(client, app, auth_headers, contact_id, monkeypatch):
    """Three approvals refused at confirm for the hour: claimed, never
    dialled."""
    for _ in range(3):
        action_id = _staged(client, auth_headers, contact_id)
        _clock(monkeypatch, datetime(2026, 12, 15, 23, 0,
                                     tzinfo=timezone.utc))
        resp = _confirm(client, auth_headers, action_id)
        assert resp.get_json()['error_code'] == errors.OUTSIDE_CALLING_HOURS
        _clock(monkeypatch, TUESDAY)


def test_refused_approvals_do_not_spend_the_tenant_cap(
        client, app, tenant_id, auth_headers, stub, monkeypatch):
    monkeypatch.setenv('DELEGATED_CALLS_DAILY_CAP', '1')
    contact_id = _seed(app, tenant_id)
    _refused_three_times(client, app, auth_headers, contact_id, monkeypatch)
    # Nothing has dialled, so the one call the cap allows goes ahead...
    assert _call(client, auth_headers, contact_id).status_code == 200
    # ...and that dialled call counts.
    action_id = _staged(client, auth_headers,
                        _seed(app, tenant_id, number=OTHER_NUMBER))
    _refused(_confirm(client, auth_headers, action_id), app, action_id, stub,
             errors.DAILY_CAP_REACHED,
             detail='daily_cap_reached; kind=delegated-call cap=1')
    assert len(stub.placed) == 1


def test_refused_approvals_do_not_spend_the_contact_cap(
        client, app, tenant_id, auth_headers, stub, monkeypatch):
    monkeypatch.setenv('DELEGATED_CALLS_CONTACT_DAILY_CAP', '1')
    contact_id = _seed(app, tenant_id)
    _refused_three_times(client, app, auth_headers, contact_id, monkeypatch)
    assert _call(client, auth_headers, contact_id).status_code == 200
    action_id = _staged(client, auth_headers, contact_id)
    _refused(_confirm(client, auth_headers, action_id), app, action_id, stub,
             errors.DAILY_CAP_REACHED, 'contact_daily_cap')
    assert len(stub.placed) == 1


def test_a_tenant_turned_off_after_the_proposal_is_refused(
        client, app, tenant_id, auth_headers, stub, monkeypatch):
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    monkeypatch.setenv('DELEGATED_CALLS_TENANTS', '')
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 503
    _refused(resp, app, action_id, stub, errors.CALLS_NOT_ENABLED,
             'calls_not_enabled')


@pytest.mark.parametrize('raw,window', [
    ('', ('09:00', '17:00')),
    ('10:00-16:00', ('10:00', '16:00')),
    ('17:00-09:00', ('09:00', '17:00')),   # backwards: the default
    ('9-5', ('09:00', '17:00')),           # unreadable: the default
    ('07:00-17:00', ('09:00', '17:00')),   # before 08:00: the default
    ('08:00-21:00', ('08:00', '21:00')),
])
def test_calling_hours_are_configuration(monkeypatch, raw, window):
    monkeypatch.setenv('DELEGATED_CALLS_HOURS', raw)
    opens, closes = calls.calling_hours()
    assert (opens.strftime('%H:%M'), closes.strftime('%H:%M')) == window


# -- the real rail, end to end ----------------------------------------------

@pytest.fixture
def real_rail(monkeypatch):
    """The voice rail as deployed, over the fake adapter (it places no
    call)."""
    from r6.actions import voice
    from r6.actions.rails import delegated_call
    from r6.actions.voice.fake import FakeVoiceProvider
    provider = FakeVoiceProvider()
    monkeypatch.setenv('VOICE_PROVIDER', 'fake')
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://staging.example.test')
    monkeypatch.setenv(provider.signing_secret_env, 'fake-signing-secret')
    monkeypatch.setitem(voice.ADAPTERS, 'fake', lambda: provider)
    monkeypatch.delitem(registry._REGISTRY, 'delegated-call', raising=False)
    delegated_call.register()
    yield provider
    registry._REGISTRY.pop('delegated-call', None)


def _ended_on_the_provider(app, action_id, provider, disposition):
    """The call ended on the provider's side and its webhook never came:
    age the row past the limit and grace, and give the fake the event."""
    from datetime import timedelta
    from r6.actions.models import _utcnow
    from r6.actions.voice import CallEvent
    row = _row(app, action_id)
    provider.calls[row.external_ref] = CallEvent(
        provider_ref=row.external_ref, metadata_action_id=action_id,
        terminal=True, disposition=disposition, turns=(), extracted={})
    then = _utcnow() - timedelta(minutes=30)
    with app.app_context():
        ProposedAction.query.filter_by(id=action_id).update(
            {'claimed_at': then, 'provider_request_at': then,
             'updated_at': then}, synchronize_session=False)
        db.session.commit()


def _reap(client):
    resp = client.post('/r6/ops/reap', headers={'X-Internal-Secret': SECRET})
    assert resp.status_code == 200, resp.get_data(as_text=True)


def test_the_real_rail_dials_after_the_rechecks_and_ends_needs_review(
        client, app, tenant_id, auth_headers, real_rail):
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    resp = _confirm(client, auth_headers, action_id)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert _row(app, action_id).status == 'executing'
    assert [c['to_e164'] for c in real_rail.placed] == [NUMBER]
    _ended_on_the_provider(app, action_id, real_rail, 'human')
    _reap(client)
    assert _row(app, action_id).status == 'needs_review'


def test_the_reaper_never_completes_a_call_whatever_the_rail_says(
        client, app, tenant_id, auth_headers, real_rail, monkeypatch):
    # If the rail's disposition table ever mapped a call to completed, the
    # reaper still lands it as needs_review.
    from r6.actions import voice
    monkeypatch.setitem(voice.DISPOSITIONS, 'human',
                        ('completed', 'call_ended:human'))
    action_id = _staged(client, auth_headers, _seed(app, tenant_id))
    assert _confirm(client, auth_headers, action_id).status_code == 200
    _ended_on_the_provider(app, action_id, real_rail, 'human')
    _reap(client)
    assert _row(app, action_id).status == 'needs_review'


# -- the card gate ------------------------------------------------------------

def test_the_card_gate_is_open_with_the_card_and_the_contact_recheck(
        client, app, tenant_id, auth_headers, stub):
    """CARD_READY, as shipped, lets the builder stage a call. This test pins
    the flag to two things: the card shows each stored value, and confirm
    re-checks the contact (contact_changed). Drop either and it goes red
    with the flag still set. The hours, cap, in-flight, zone and tenant
    re-checks are pinned by their own named tests above."""
    assert calls.CARD_READY is True
    contact_id = _seed(app, tenant_id)
    action_id = _staged(client, auth_headers, contact_id)
    page = client.get('/r6/actions/%s/review' % action_id,
                      headers=dict(auth_headers,
                                   **{'X-Internal-Secret': SECRET}))
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    disclosures = _row(app, action_id).payload['disclosures']
    assert len(disclosures) == 3
    for d in disclosures:
        assert '<td>%s</td>' % html.escape(d['value']) in body
    with app.app_context():
        db.session.get(DelegationContact, contact_id).phone_e164 = \
            OTHER_NUMBER
        db.session.commit()
    _refused(_confirm(client, auth_headers, action_id), app, action_id, stub,
             errors.STALE_SOURCE_DATA, 'contact_changed')



# -- the generic provider callback --------------------------------------------

def test_the_generic_callback_cannot_resolve_a_call(client, app, tenant_id,
                                                    monkeypatch):
    """The query-string-secret callback resolves texts only. On this branch
    a call is resolved by the confirm resolver and the reaper. The signed
    voice webhook is in #1249, not yet merged, and its verdict_state wiring
    lands there (tracked with #1256). A "completed" posted here for a call,
    with the right secret, is refused 404 and changes nothing.

    What turns it red: remove the kind check and the request itself fails
    with IllegalTransition from the NEVER_COMPLETES backstop (observed),
    before either assertion. The row stays executing in both cases, so the
    status assertion alone could not tell them apart; it pins that nothing
    was written."""
    monkeypatch.setenv('ACTIONS_WEBHOOK_SECRET', 'hook-secret')
    with app.app_context():
        call = ProposedAction(tenant_id=tenant_id, kind='delegated-call',
                              payload={'plan_version': 1})
        db.session.add(call)
        db.session.commit()
        ProposedAction.query.filter_by(id=call.id).update(
            {'status': 'executing', 'external_ref': 'call-1'},
            synchronize_session=False)
        db.session.commit()
        action_id = call.id
    resp = client.post('/r6/actions/callback/twilio?secret=hook-secret'
                       '&action_id=%s' % action_id,
                       json={'status': 'completed', 'call_id': 'call-1'})
    assert resp.status_code == 404
    assert _row(app, action_id).status == 'executing'



# -- a refusal that loses the race --------------------------------------------

def _losing_transition(app, stamp):
    """transition_action that finds the row already moved. With `stamp`,
    something recorded a provider request in the meantime."""
    from r6.actions.models import _utcnow

    def lost(action_id, *args, **kwargs):
        if stamp:
            ProposedAction.query.filter_by(id=action_id).update(
                {'provider_request_at': _utcnow()},
                synchronize_session=False)
            db.session.commit()
        return False
    return lost


@pytest.mark.parametrize('stamp,dialled_claim', [(True, False),
                                                 (False, True)])
def test_a_refusal_that_loses_the_race_claims_only_what_it_knows(
        client, app, tenant_id, auth_headers, stub, monkeypatch, caplog,
        stamp, dialled_claim):
    contact_id = _seed(app, tenant_id)
    action_id = _staged(client, auth_headers, contact_id)
    with app.app_context():
        db.session.get(DelegationContact, contact_id).phone_e164 = \
            OTHER_NUMBER
        db.session.commit()
    monkeypatch.setattr(calls, 'transition_action',
                        _losing_transition(app, stamp))
    with caplog.at_level('WARNING', logger='r6.actions.calls'):
        resp = _confirm(client, auth_headers, action_id)
    message = resp.get_json()['error']
    assert ('Nothing was dialled' in message) is dialled_claim
    warned = [r.getMessage() for r in caplog.records
              if 'refused at confirm but not failed' in r.getMessage()]
    assert warned == ['call refused at confirm but not failed: action=%s '
                      'reason=contact_changed status=executing' % action_id]
    for value in (NAME, LABEL, NUMBER, CALLBACK):
        assert value not in warned[0]
