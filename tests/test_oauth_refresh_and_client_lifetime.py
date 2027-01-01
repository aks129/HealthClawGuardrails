"""A refused refresh spends nothing, a narrowed one narrows nothing but itself,
and a client in use does not expire.

Three ways a working connection used to end without anybody deciding it
should: a refresh refused for its `resource` or `scope` had already spent the
token, so the client's next refresh was a replay and revoked the chain; a
refresh that asked for fewer scopes dropped the rest from the chain for good;
and a registered client expired 30 days after registration under a refresh
chain that slides. Also here: `service_documentation` names a page a person
can read. Each test names its mutation.
"""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from r6 import oauth

FHIR_RESOURCE = 'http://localhost/r6/fhir'
DAY = 24 * 3600


class _Clock:
    """Stands in for the `time` module inside `r6.oauth`, so `exp` fields
    and the store's expiry move together. Only `r6.oauth` sees it."""

    def __init__(self):
        self.now = time.time()

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _ExpiringStore:
    """The Redis calls `r6.oauth` makes, with `ex` honoured against the
    clock. The in-memory store ignores `ttl`, so it cannot show a record
    expiring: a lifetime test on it passes whatever the code does."""

    def __init__(self, clock):
        self.clock = clock
        self.values = {}

    def _live(self, key):
        held = self.values.get(key)
        if held is not None and held[1] is not None and held[1] <= self.clock.time():
            del self.values[key]
            return None
        return held

    def set(self, key, value, ex=None, nx=False):
        if nx and self._live(key) is not None:
            return None
        self.values[key] = (value, None if ex is None else self.clock.time() + ex)
        return True

    def get(self, key):
        held = self._live(key)
        return None if held is None else held[0]

    def getdel(self, key):
        value = self.get(key)
        self.values.pop(key, None)
        return value

    def delete(self, key):
        return int(self.values.pop(key, None) is not None)

    def exists(self, key):
        return int(self._live(key) is not None)


@pytest.fixture
def clock(monkeypatch):
    """A clock and an expiring store under `r6.oauth`. `REDIS_URL` stays
    unset, so the rate limiter keeps its own in-process state."""
    clock = _Clock()
    monkeypatch.setattr(oauth, 'time', clock)
    monkeypatch.setattr(oauth, '_redis_client', _ExpiringStore(clock))
    return clock


def _pkce():
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    return verifier, challenge


def _register(client, method='none'):
    body = {'client_name': 'Claude', 'redirect_uris': ['https://client.example/cb'],
            'token_endpoint_auth_method': method}
    return client.post('/r6/fhir/oauth/register', data=json.dumps(body),
                       content_type='application/json').get_json()


def _creds(reg):
    creds = {'client_id': reg['client_id']}
    if 'client_secret' in reg:
        creds['client_secret'] = reg['client_secret']
    return creds


def _authorize(client, reg, scope='fhir.read context.read'):
    """The authorize response and the verifier for its challenge."""
    verifier, challenge = _pkce()
    resp = client.get('/r6/fhir/oauth/authorize', query_string={
        'client_id': reg['client_id'], 'redirect_uri': reg['redirect_uris'][0],
        'code_challenge': challenge, 'code_challenge_method': 'S256',
        'scope': scope, 'resource': FHIR_RESOURCE},
        headers={'X-Tenant-Id': 'desktop-demo'})
    return resp, verifier


def _exchange(client, reg, authorized, verifier):
    assert authorized.status_code == 302, authorized.get_data(as_text=True)
    code = parse_qs(urlsplit(authorized.headers['Location']).query)['code'][0]
    return client.post('/r6/fhir/oauth/token', data={
        'grant_type': 'authorization_code', 'code': code,
        'code_verifier': verifier, **_creds(reg)})


def _grant_tokens(client, reg, scope='fhir.read context.read'):
    """A full code grant; returns the token response body."""
    token = _exchange(client, reg, *_authorize(client, reg, scope))
    assert token.status_code == 200, token.get_data(as_text=True)
    return token.get_json()


def _refresh(client, reg, refresh_token, **extra):
    return client.post('/r6/fhir/oauth/token', data={
        'grant_type': 'refresh_token', 'refresh_token': refresh_token,
        **_creds(reg), **extra})


def _scopes_of(access_token):
    ok, info = oauth.validate_bearer_token(access_token)
    assert ok, info
    return sorted(info['scopes'])


# --- a refused refresh spends nothing ---------------------------------------


def test_a_refresh_refused_for_its_resource_leaves_the_token_usable(client):
    """MUTATION: move the `resource` check below `_oauth_store_pop` -> the
    retry is a replay of a spent token, the chain is revoked, and this goes
    red."""
    reg = _register(client)
    first = _grant_tokens(client, reg)
    refused = _refresh(client, reg, first['refresh_token'],
                       resource='https://elsewhere.example/mcp')
    assert refused.status_code == 400
    assert refused.get_json()['error'] == 'invalid_target'
    retry = _refresh(client, reg, first['refresh_token'])
    assert retry.status_code == 200, retry.get_data(as_text=True)
    # The chain is whole: the access token issued before the refusal and the
    # one issued after it both validate.
    assert _scopes_of(first['access_token']) == ['context.read', 'fhir.read']
    assert _scopes_of(retry.get_json()['access_token']) == ['context.read', 'fhir.read']


def test_a_refresh_refused_for_its_scope_leaves_the_token_usable(client):
    """MUTATION: move the `scope` check below `_oauth_store_pop` -> red, as
    above."""
    reg = _register(client)
    first = _grant_tokens(client, reg)
    refused = _refresh(client, reg, first['refresh_token'],
                       scope='fhir.read fhir.write')
    assert refused.status_code == 400
    assert refused.get_json()['error'] == 'invalid_scope'
    retry = _refresh(client, reg, first['refresh_token'])
    assert retry.status_code == 200, retry.get_data(as_text=True)
    assert retry.get_json()['scope'] == 'fhir.read context.read'


def test_a_replayed_spent_token_revokes_the_chain_whatever_else_it_asks(client):
    """Checking `resource` and `scope` early must not become a way to replay
    quietly. MUTATION: skip `_revoke_refresh_chain` when the replay carries
    a `resource` -> the chain is left intact and this goes red."""
    reg = _register(client)
    first = _grant_tokens(client, reg)
    second = _refresh(client, reg, first['refresh_token']).get_json()
    replay = _refresh(client, reg, first['refresh_token'],
                      resource='https://elsewhere.example/mcp',
                      scope='fhir.read fhir.write')
    assert replay.status_code == 400
    assert replay.get_json()['error'] == 'invalid_grant'
    cut = _refresh(client, reg, second['refresh_token'])
    assert cut.status_code == 400 and cut.get_json()['error'] == 'invalid_grant'
    for body in (first, second):
        ok, why = oauth.validate_bearer_token(body['access_token'])
        assert not ok, f'an access token from the revoked chain still validates: {why}'


def test_a_stranger_learns_nothing_about_the_grant_from_a_refused_refresh(client):
    """The presenter is still authenticated before `resource` and `scope`
    are looked at. MUTATION: move the `resource` check above
    `_client_authenticates` -> a client without the credential is told
    `invalid_target`, and this goes red."""
    owner = _register(client, method='client_secret_post')
    first = _grant_tokens(client, owner)
    resp = client.post('/r6/fhir/oauth/token', data={
        'grant_type': 'refresh_token', 'refresh_token': first['refresh_token'],
        'client_id': owner['client_id'],
        'resource': 'https://elsewhere.example/mcp', 'scope': 'audit.read'})
    assert resp.status_code == 401 and resp.get_json()['error'] == 'invalid_client'


# --- a narrowed refresh narrows only itself ---------------------------------


def test_a_narrowed_refresh_does_not_narrow_the_rest_of_the_chain(client):
    """MUTATION: store the requested scopes on the new refresh record -> the
    next refresh returns `fhir.read` alone and this goes red."""
    reg = _register(client)
    first = _grant_tokens(client, reg, scope='fhir.read context.read')
    narrowed = _refresh(client, reg, first['refresh_token'], scope='fhir.read')
    assert narrowed.status_code == 200, narrowed.get_data(as_text=True)
    assert narrowed.get_json()['scope'] == 'fhir.read'
    # MUTATION: issue the access token with the grant's scopes instead of the
    # requested ones -> this row goes red.
    assert _scopes_of(narrowed.get_json()['access_token']) == ['fhir.read']
    restored = _refresh(client, reg, narrowed.get_json()['refresh_token'])
    assert restored.status_code == 200, restored.get_data(as_text=True)
    assert restored.get_json()['scope'] == 'fhir.read context.read'
    assert _scopes_of(restored.get_json()['access_token']) == ['context.read', 'fhir.read']


# --- a client in use does not expire ----------------------------------------


def test_a_client_that_refreshes_on_day_29_still_exists_on_day_31(client, clock):
    """MUTATION: remove the lifetime extension in `_issue_tokens` -> the
    client is gone on day 30, the day-31 refresh is `invalid_client`, and
    this goes red."""
    reg = _register(client)
    first = _grant_tokens(client, reg)
    clock.advance(29 * DAY)
    day_29 = _refresh(client, reg, first['refresh_token'])
    assert day_29.status_code == 200, day_29.get_data(as_text=True)
    clock.advance(2 * DAY)
    assert oauth._oauth_store_get('client', reg['client_id']) is not None
    day_31 = _refresh(client, reg, day_29.get_json()['refresh_token'])
    assert day_31.status_code == 200, day_31.get_data(as_text=True)


def test_a_code_grant_on_day_29_extends_the_client_too(client, clock):
    """The other way a token is issued. MUTATION: as above."""
    reg = _register(client)
    clock.advance(29 * DAY)
    _grant_tokens(client, reg)
    clock.advance(2 * DAY)
    again, _ = _authorize(client, reg)
    assert again.status_code == 302, again.get_data(as_text=True)


def test_a_client_unused_since_registration_is_gone_after_day_30(client, clock):
    """Extending on use must not become living forever, and a client that
    is gone is `invalid_client`: that, not `invalid_grant`, is the answer
    that tells a client to register again. MUTATION: extend the lifetime at
    /authorize as well as when a token is issued -> the exchange succeeds
    and this goes red."""
    reg = _register(client)
    clock.advance(30 * DAY - 60)
    # A code outlives the client by a few minutes here; asking for it does
    # not count as use.
    authorized, verifier = _authorize(client, reg)
    clock.advance(120)
    assert oauth._oauth_store_get('client', reg['client_id']) is None
    token = _exchange(client, reg, authorized, verifier)
    assert token.status_code == 401, token.get_data(as_text=True)
    assert token.get_json()['error'] == 'invalid_client'
    gone, _ = _authorize(client, reg)
    assert gone.status_code == 401 and gone.get_json()['error'] == 'invalid_client'


@pytest.mark.parametrize('method', ['none', 'client_secret_post'])
def test_a_refresh_for_a_missing_client_is_invalid_client_and_spends_nothing(
        client, method):
    """MUTATION: answer `invalid_grant` for a client that is not there ->
    red."""
    reg = _register(client, method=method)
    first = _grant_tokens(client, reg)
    record = oauth._oauth_store_get('client', reg['client_id'])
    oauth._oauth_store_delete('client', reg['client_id'])
    resp = _refresh(client, reg, first['refresh_token'])
    assert resp.status_code == 401 and resp.get_json()['error'] == 'invalid_client'
    assert oauth._oauth_store_get('client', reg['client_id']) is None
    # The token was not spent by the refusal: with the client back, it works.
    oauth._oauth_store_set('client', reg['client_id'], record,
                           ttl=oauth.CLIENT_TTL_SECONDS)
    again = _refresh(client, reg, first['refresh_token'])
    assert again.status_code == 200, again.get_data(as_text=True)


def test_extending_a_client_that_is_gone_does_not_bring_it_back(client, monkeypatch):
    """A client can expire between authenticating and being issued its
    token. The writes are counted, not only the record read back: a write of
    nothing reads back the same as no write. MUTATION: write whatever was
    read, unconditionally -> one write is seen and this goes red."""
    client_id = _register(client)['client_id']
    oauth._oauth_store_delete('client', client_id)
    writes = []
    monkeypatch.setattr(oauth, '_oauth_store_set',
                        lambda kind, key, value, ttl=None: writes.append((kind, value)))
    oauth._extend_client_lifetime(client_id)
    assert writes == []
    assert oauth._oauth_store_get('client', client_id) is None


def test_a_store_error_while_extending_the_client_does_not_cost_the_chain(
        client, monkeypatch, caplog):
    """By then the refresh token is spent: an error raised from the
    extension would make the client's retry a replay. MUTATION: let the
    store's error out of `_extend_client_lifetime` -> the refresh fails with
    the token already spent and this goes red."""
    reg = _register(client)
    first = _grant_tokens(client, reg)
    real_set = oauth._oauth_store_set

    def failing_set(kind, key, value, ttl=None):
        if kind == 'client':
            raise RuntimeError('store down: secret-looking-detail')
        return real_set(kind, key, value, ttl=ttl)

    monkeypatch.setattr(oauth, '_oauth_store_set', failing_set)
    with caplog.at_level('WARNING', logger='r6.oauth'):
        second = _refresh(client, reg, first['refresh_token'])
    assert second.status_code == 200, second.get_data(as_text=True)
    # The warning names the error's class and nothing the error said.
    assert 'RuntimeError' in caplog.text
    assert 'secret-looking-detail' not in caplog.text
    third = _refresh(client, reg, second.get_json()['refresh_token'])
    assert third.status_code == 200, third.get_data(as_text=True)


@pytest.mark.parametrize('field,value', [
    ('scope', ['fhir.read']), ('scope', {'a': 1}), ('scope', 7),
    ('resource', [FHIR_RESOURCE]), ('resource', 7),
])
def test_a_scope_or_resource_that_is_not_a_string_is_invalid_request(
        client, field, value):
    """A JSON body can carry a list where a string belongs. MUTATION: drop
    the type check -> `.split` or `.strip` on a list raises and this goes
    red. The token is not spent by the refusal."""
    reg = _register(client)
    first = _grant_tokens(client, reg)
    resp = client.post('/r6/fhir/oauth/token', json={
        'grant_type': 'refresh_token', 'refresh_token': first['refresh_token'],
        **_creds(reg), field: value})
    assert resp.status_code == 400, resp.get_data(as_text=True)
    assert resp.get_json()['error'] == 'invalid_request'
    again = _refresh(client, reg, first['refresh_token'])
    assert again.status_code == 200, again.get_data(as_text=True)


# --- the documentation link is a page ---------------------------------------


@pytest.mark.parametrize('path', [
    '/.well-known/oauth-authorization-server',
    '/r6/fhir/.well-known/oauth-authorization-server',
])
def test_service_documentation_is_a_page_a_person_can_read(client, path):
    """RFC 8414: `service_documentation` is human-readable. MUTATION: point
    it back at the JSON route -> the content type is `application/json` and
    this goes red."""
    document = client.get(path).get_json()
    page = client.get(urlsplit(document['service_documentation']).path)
    assert page.status_code == 200
    assert page.mimetype == 'text/html'
