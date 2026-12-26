"""The credential minted for a finished delegated call approves nothing.

The mint gives one so that a person can read what was said
(call_transcript.py). It is the credential Approve uses, so these tests send
it, unspent, to confirm, decline and the review form, and then send the form
the write token it does take. The call is made as a real one is: proposed,
committed, approved and reported by the signed webhook. Only the provider is
fake. All data is made up.

The control is the same call one step earlier, waiting for its approval. The
same requests are accepted there, so a refusal below is about the call being
finished and not about the request.

MUTATIONS, run on a committed tree with PYTHONDONTWRITEBYTECODE=1, each
replacement asserted to apply once, and the tests that go red:
  let confirm claim a finished action      -> ..._answers_nothing, 4 (confirm)
  let decline claim a finished action      -> ..._answers_nothing, 4 (decline)
  take the credential on the form's GET    -> ..._form_refuses_..., 4 (GET)
  take the credential on the form's POST   -> ..._form_refuses_..., 4 (POST)
  open the form for a finished action      -> ..._form_refuses_..., all 8
The two about the form's gate also turn its control red, since the write
token then stops working. The first makes the fake provider place a call.
"""
import json

import pytest

from models import db
from r6.actions import registry
from r6.actions.confirmations import ActionConfirmation
from r6.actions.models import ProposedAction
from r6.actions.rails.delegated_call import DelegatedCallExecutor
from tests.actions.test_delegated_call_gate import (  # noqa: F401  (fixture)
    SECRET, _enabled, _seed, _staged)
from tests.actions.test_voice_webhook import _post, _provider

#: How a call can be left. The app never completes one (NEVER_COMPLETES in
#: state.py); `completed` is here in case it ever does.
FINISHED = ('needs_review', 'failed', 'unknown', 'completed')


@pytest.fixture
def fake(monkeypatch):
    """The real calling rail, as registered at start-up when a provider is
    set, over the provider that places no call."""
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://staging.example.test')
    monkeypatch.setitem(registry._REGISTRY, 'delegated-call',
                        DelegatedCallExecutor())
    return _provider(monkeypatch)


@pytest.fixture
def waiting(client, app, tenant_id, auth_headers, fake):
    """A committed call, waiting for the person's answer."""
    return _staged(client, auth_headers, _seed(app, tenant_id))


@pytest.fixture
def finished(client, tenant_id, waiting, fake):
    """finished(status) -> the same call, made, reported and left there."""
    assert _answer(client, tenant_id, waiting, 'confirm').status_code == 200
    placed, = fake.placed
    raw = json.dumps({
        'provider_ref': placed['provider_ref'], 'action_id': waiting,
        'tenant_id': tenant_id, 'terminal': True, 'disposition': 'human',
        'turns': [['agent', 'Are you open today?'], ['callee', 'Yes.']],
        'extracted': {}}).encode()
    assert _post(client, fake, raw).status_code == 200
    assert _row(waiting)['status'] == 'needs_review'

    def leave(status):
        ProposedAction.query.filter_by(id=waiting).update({'status': status})
        db.session.commit()
        return waiting
    return leave


def _row(action_id):
    """Every column of the action as stored, and how many approvals name it."""
    db.session.expire_all()
    action = db.session.get(ProposedAction, action_id)
    return {**{c.name: getattr(action, c.name)
               for c in ProposedAction.__table__.columns},
            'approvals': ActionConfirmation.query.filter_by(
                action_id=action_id).count()}


def _credential(client, tenant_id, action_id):
    """A fresh one from the real mint, so no refusal is a replay."""
    resp = client.post('/r6/actions/%s/approval-token' % action_id, headers={
        'X-Tenant-Id': tenant_id, 'X-Internal-Secret': SECRET})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()['token']


def _answer(client, tenant_id, action_id, verb):
    return client.post(
        '/r6/actions/%s/%s' % (action_id, verb), json={}, headers={
            'X-Tenant-Id': tenant_id, 'X-Human-Confirmed': 'true',
            'X-Step-Up-Token': _credential(client, tenant_id, action_id)})


def _form(client, tenant_id, action_id, method, token):
    """The review form as the approval page asks for it, secret included."""
    return client.open(
        '/r6/actions/%s/review' % action_id, method=method,
        json={} if method == 'POST' else None, headers={
            'X-Tenant-Id': tenant_id, 'X-Internal-Secret': SECRET,
            'X-Human-Confirmed': 'true', 'X-Step-Up-Token': token})


# --- the control: a call waiting for its approval --------------------------

@pytest.mark.parametrize('verb,status,calls', [
    ('confirm', 'executing', 1), ('decline', 'declined', 0)])
def test_the_credential_answers_a_waiting_call(client, tenant_id, waiting,
                                               fake, verb, status, calls):
    resp = _answer(client, tenant_id, waiting, verb)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert (_row(waiting)['status'], len(fake.placed)) == (status, calls)


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_the_review_form_opens_for_a_waiting_call(client, tenant_id,
                                                  auth_headers, waiting,
                                                  method):
    """With the write token, which is the one it takes for a call."""
    resp = _form(client, tenant_id, waiting, method,
                 auth_headers['X-Step-Up-Token'])
    assert resp.status_code == 200, resp.get_data(as_text=True)


# --- the finished call -----------------------------------------------------

@pytest.mark.parametrize('verb', ['confirm', 'decline'])
@pytest.mark.parametrize('status', FINISHED)
def test_the_credential_of_a_finished_call_answers_nothing(
        client, tenant_id, finished, fake, status, verb):
    action_id = finished(status)
    before = _row(action_id)
    resp = _answer(client, tenant_id, action_id, verb)
    assert resp.status_code == 409, resp.get_data(as_text=True)
    assert resp.get_json()['error'] == (
        'Action is %s, not awaiting_confirmation' % status)
    assert _row(action_id) == before
    assert (before['status'], before['approvals']) == (status, 1)
    assert len(fake.placed) == 1        # the call that was made, and no other


@pytest.mark.parametrize('method', ['GET', 'POST'])
@pytest.mark.parametrize('status', FINISHED)
def test_the_review_form_refuses_a_finished_call(
        client, tenant_id, auth_headers, finished, fake, status, method):
    """The form does not take the credential for a call. The token it does
    take finds no such call to answer."""
    action_id = finished(status)
    before = _row(action_id)
    credential = _credential(client, tenant_id, action_id)
    for token, code in ((credential, 401),
                        (auth_headers['X-Step-Up-Token'], 404)):
        resp = _form(client, tenant_id, action_id, method, token)
        assert resp.status_code == code, resp.get_data(as_text=True)
    assert _row(action_id) == before and before['status'] == status
    assert len(fake.placed) == 1
