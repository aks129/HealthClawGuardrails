"""
OAuth 2.1 Authorization Server for FHIR R6 MCP.

Implements:
- Authorization code flow with PKCE (RFC 7636)
- Dynamic client registration (RFC 7591)
- Bearer token validation
- SMART-on-FHIR v2 scopes (patient/*.read, patient/*.write)
- Token revocation (RFC 7009)

This module is designed to work standalone or alongside an external
OAuth provider (Auth0, Keycloak) via OAUTH_ISSUER configuration.
"""

import base64
import hashlib
import hmac
import json
import re
import logging
import os
import secrets
import time
import unicodedata
import uuid
from functools import wraps
from urllib.parse import urlencode, urlsplit
from flask import current_app, has_app_context, request, jsonify, redirect
from r6.runtime_config import resolve_app_env
from r6.runtime_config import read_auth_enabled
from r6.runtime_config import internal_mint_secret
from r6.constant_time import equal as constant_time_equal
from r6.internal_auth import internal_secret_authorized
from r6.stepup import mark_nonce_used

logger = logging.getLogger(__name__)

# Configuration
OAUTH_SECRET = os.environ.get('OAUTH_SECRET', os.environ.get('STEP_UP_SECRET', ''))
TOKEN_TTL_SECONDS = int(os.environ.get('OAUTH_TOKEN_TTL', '3600'))
#: A registered client lives this long after it was registered or was last
#: issued a token, whichever is later. Registration therefore answers
#: `client_secret_expires_at: 0`: there is no fixed time to give.
CLIENT_TTL_SECONDS = 30 * 24 * 3600
#: RFC 7591 methods a client may register with. `none` is a public client:
#: no secret is issued and `client_id` is required at the token endpoint.
CLIENT_AUTH_METHODS = ('none', 'client_secret_post', 'client_secret_basic')
#: A refresh token lives this long and rotates on every use (§13.5).
REFRESH_TTL_SECONDS = 30 * 24 * 3600
#: A consent outlives every token issued under it; the refresh chain (§13.5)
#: is 30 days, so the record lives a day longer than the last token could.
CONSENT_TTL_SECONDS = 31 * 24 * 3600
#: A parked authorization request waits this long for the person to decide.
CONSENT_REQUEST_TTL_SECONDS = 600
_TENANT_ID_PATTERN = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')
#: Loopback hosts whose redirect URIs match on any port (RFC 8252 §7.3).
#: Native clients such as Claude Code listen on an ephemeral port.
_LOOPBACK_HOSTS = frozenset({'localhost', '127.0.0.1', '::1'})
#: A registered `client_name` is the client's own claim, shown on the consent
#: page; it is kept short and printable, never trusted as an identity.
CLIENT_NAME_MAX = 80


def issuer():
    """The issuer identifier (RFC 8414). `OAUTH_ISSUER` when set, else the
    request's own root. Read per call: the tests set the variable after import,
    and a deployment sets it without a code change."""
    configured = os.environ.get('OAUTH_ISSUER', '').strip().rstrip('/')
    return configured or request.host_url.rstrip('/')


def fhir_resource():
    """RFC 8707 identifier of the FHIR surface this issuer fronts. A token
    minted for it carries it as `aud`; `r6.read_auth` accepts nothing else."""
    return f'{issuer()}/r6/fhir'


def resource_policies():
    """Every audience this server will mint for, and how a browser-initiated
    authorize binds its tenant for that audience (spec §3.5.1, P2-b).

    `header`: today's behaviour, the `X-Tenant-Id` header behind the
    public-tenant guard. `demo`: `MCP_OAUTH_DEMO_TENANT`, and the header is
    ignored, because a browser flow has no trusted place to put a tenant.
    The map is explicit; an audience not in it is `invalid_target`, never
    recorded as sent.
    """
    policies = {fhir_resource(): 'header'}
    mcp = os.environ.get('MCP_CANONICAL_RESOURCE', '').strip()
    if mcp:
        # §13.3: with a consent surface configured the person chooses the
        # tenant there; without one the MCP audience binds the demo tenant.
        policies[mcp] = 'careagents' if consent_url() else 'demo'
    return policies


def consent_url():
    """Where a browser is sent to sign in and decide (spec §13.2). Unset
    means no consent surface, and the MCP audience stays on the demo tenant.
    App config first, then the environment, as app.py's back link reads it."""
    configured = (current_app.config.get('CAREAGENTS_CONSENT_URL')
                  if has_app_context() else None)
    return str(configured or os.environ.get('CAREAGENTS_CONSENT_URL', '')).strip()


def _handoff_key():
    """The handoff key, derived from the secret both sides already hold with
    domain separation (§13.3) — the way the confirmation digest derives from
    STEP_UP_SECRET. Absent, the handoff cannot run and says so."""
    secret = internal_mint_secret()
    if not secret:
        raise RuntimeError('INTERNAL_TOKEN_MINT_SECRET is required for the consent handoff')
    return hashlib.sha256(b'healthclaw-consent-handoff:' + secret.encode('utf-8')).digest()


def handoff_tag(message):
    """HMAC-SHA256 over `message` under the handoff key, hex."""
    return hmac.new(_handoff_key(), message.encode('utf-8'), hashlib.sha256).hexdigest()


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _unb64url(text):
    padding = '=' * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def encode_grant(payload):
    """The inbound message, `<base64url(JSON)>.<tag>` (§13.3). CareAgents
    builds it with the same key; the tests build it the same way."""
    body = _b64url(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8'))
    return f'{body}.{handoff_tag(body)}'


def decode_grant(grant):
    """The payload of a grant whose tag verifies, else None. Nothing about
    why is returned: a forged tag and a mangled body look the same."""
    if not isinstance(grant, str) or grant.count('.') != 1:
        return None
    body, tag = grant.split('.')
    if not body or not tag:
        return None
    try:
        expected = handoff_tag(body)
    except RuntimeError:
        return None
    if not constant_time_equal(tag, expected):
        return None
    try:
        payload = json.loads(_unb64url(body))
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


#: The one shape of authority a redirect URI may have (#846): a host made of
#: ASCII letters, digits, dots and hyphens, or the bracketed IPv6 loopback,
#: then optionally ':' and a port. An allowlist, so userinfo ('@'),
#: percent-escapes, non-ASCII lookalikes, full stops like U+3002, spaces and
#: a second ':' are all outside it without being named.
_AUTHORITY = re.compile(r'(?P<host>[A-Za-z0-9.-]+|\[::1\])(?::(?P<port>[0-9]{1,5}))?')
#: Whitespace and control characters, anywhere in the URI. urlsplit drops a
#: tab or newline silently and Werkzeug refuses a CR/LF in a Location header.
_UNSAFE_CHARS = re.compile(r'[\x00-\x20\x7f\s]')


def _split_unambiguous(uri):
    """urlsplit(uri), or None unless the URI is one we can both read the way
    a browser does and actually put in a Location header (#846). This is the
    one definition of an acceptable redirect URI: registration, loopback
    matching at authorize and the redirect itself all go through it.

    Refused: a backslash (browsers end the authority there, urlsplit does
    not), whitespace or a control character anywhere, an authority outside
    _AUTHORITY, a port outside 1-65535, or a URI urlsplit cannot parse."""
    if not isinstance(uri, str) or '\\' in uri or _UNSAFE_CHARS.search(uri):
        return None
    try:
        parts = urlsplit(uri)
    except ValueError:
        return None
    authority = _AUTHORITY.fullmatch(parts.netloc)
    if authority is None:
        return None
    port = authority.group('port')
    if port is not None and not 1 <= int(port) <= 65535:
        return None
    return parts


def _loopback_form(uri):
    """The port-stripped form of a plain-http loopback URI, else None."""
    parts = _split_unambiguous(uri)
    if parts is None:
        return None
    if parts.scheme == 'http' and (parts.hostname or '') in _LOOPBACK_HOSTS:
        return parts._replace(netloc=parts.hostname)
    return None


def redirect_uri_allowed(uri):
    """RFC 7591 registration: `https://`, or a plain-http loopback URI.
    Anything else is a redirect we would send a code to over the open
    network, and the registration is refused rather than stored. So is one
    whose host a browser could read differently from us (_split_unambiguous):
    the consent page names the app by that host."""
    parts = _split_unambiguous(uri)
    if parts is None or not parts.netloc or parts.fragment:
        return False
    if parts.scheme == 'https':
        return True
    return _loopback_form(uri) is not None


def redirect_uri_matches(candidate, registered):
    """Exact match, except that loopback URIs match on any port."""
    if candidate == registered:
        return True
    a, b = _loopback_form(candidate), _loopback_form(registered)
    return a is not None and b is not None and a == b


def redirect_host(uri):
    """The host a code sent to `uri` lands on, lowercased, no port, as ASCII.

    Read the way a browser reads it: '\\' ends the authority like '/'. A
    non-ASCII host is shown as its IDNA A-label (stdlib codec, IDNA 2003,
    which also maps U+3002, U+FF0E and U+FF61 to '.'), never in Unicode:
    registration refuses such hosts now, but clients stored before that live
    up to CLIENT_TTL_SECONDS. None when there is no host to show."""
    if not isinstance(uri, str):
        return None
    try:
        host = urlsplit(uri.replace('\\', '/')).hostname
    except ValueError:
        return None
    if not host or host.isascii():
        return host or None
    try:
        return host.encode('idna').decode('ascii').lower()
    except UnicodeError:
        return None


def clean_client_name(value):
    """RFC 7591 `client_name`, made safe to show: whitespace runs collapsed,
    control and format characters (escapes, NULs, bidi overrides) removed,
    capped at CLIENT_NAME_MAX. Anything else, or nothing left, is
    'Unknown Client'."""
    if not isinstance(value, str):
        return 'Unknown Client'
    printable = ''.join(ch for ch in ' '.join(value.split())
                        if unicodedata.category(ch)[0] != 'C')
    name = ' '.join(printable.split())[:CLIENT_NAME_MAX].rstrip()
    return name or 'Unknown Client'


def _unredirectable():
    return jsonify({'error': 'invalid_request',
                    'error_description': 'the registered redirect_uri cannot '
                    'be redirected to; register the client again'}), 400


def _redirect_to_client(redirect_uri, state, **params):
    """302 to the client's registered redirect URI (OAuth 2.1 §4.1.2), with
    each parameter URL-encoded and RFC 9207 `iss` appended so the client can
    tell which issuer answered. `state` is echoed only when it was sent.

    Fails closed: a URI outside redirect_uri_allowed (a client stored before
    the rule tightened) gets a plain 400, never a Werkzeug 500 at send time."""
    if not redirect_uri_allowed(redirect_uri):
        return _unredirectable()
    if state:
        params['state'] = state
    params['iss'] = issuer()
    separator = '&' if '?' in redirect_uri else '?'
    response = redirect(f'{redirect_uri}{separator}{urlencode(params)}',
                        code=302)
    response.headers['Cache-Control'] = 'no-store'
    return response


def discovery_document():
    """RFC 8414 metadata. Served under the issuer's root and under the FHIR
    prefix; both copies are this one document."""
    base = issuer()
    return {
        'issuer': base,
        'authorization_endpoint': f'{base}/r6/fhir/oauth/authorize',
        'token_endpoint': f'{base}/r6/fhir/oauth/token',
        'registration_endpoint': f'{base}/r6/fhir/oauth/register',
        'revocation_endpoint': f'{base}/r6/fhir/oauth/revoke',
        'scopes_supported': list(SMART_SCOPES.keys()),
        'response_types_supported': ['code'],
        'grant_types_supported': ['authorization_code', 'refresh_token'],
        'token_endpoint_auth_methods_supported': list(CLIENT_AUTH_METHODS),
        'code_challenge_methods_supported': ['S256'],
        'authorization_response_iss_parameter_supported': True,
        'introspection_endpoint': f'{base}/r6/fhir/oauth/introspect',
        'introspection_endpoint_auth_methods_supported': [
            'client_secret_basic', 'client_secret_post'],
        # RFC 8414: a page for a person, so the HTML one, not the JSON route.
        'service_documentation': f'{base}/privacy',
    }


def discovery_root_view():
    """The issuer-root copy of the metadata, registered by `main` at
    `/.well-known/oauth-authorization-server` — the first location a client
    tries for a path-less issuer (RFC 8414 §3)."""
    return jsonify(discovery_document())


def introspection_client_authorized(body):
    """RFC 7662 §2.1: the introspection endpoint is protected (P2-e).

    The one caller is the MCP server, holding the pre-registered confidential
    client `MCP_INTROSPECTION_CLIENT_ID` / `_SECRET`. Unconfigured means
    nobody is authorized — an open introspection endpoint turns any captured
    token into a lookup of the tenant behind it.
    """
    expected_id = os.environ.get('MCP_INTROSPECTION_CLIENT_ID', '').strip()
    expected_secret = os.environ.get('MCP_INTROSPECTION_CLIENT_SECRET', '').strip()
    if not expected_id or not expected_secret:
        return False
    client_id, client_secret = _presented_client_credentials(body)
    if not client_id or not client_secret:
        return False
    return (constant_time_equal(client_id, expected_id)
            and constant_time_equal(client_secret, expected_secret))


def _extend_client_lifetime(client_id):
    """A client that was just issued a token lives CLIENT_TTL_SECONDS from
    now. The refresh chain slides, so a fixed lifetime would end a connection
    in use, and a public client is never told when. A client that is already
    gone stays gone: writing one back here would bring it back empty.

    Best-effort. By the time a refresh gets here its token is spent, so a
    store error raised from this write would turn the client's retry into a
    replay and end the chain. A missed extension costs nothing until the
    record's own expiry, and the next token issued tries again."""
    registered_client = _oauth_store_get('client', client_id)
    if not registered_client:
        return
    try:
        _oauth_store_set('client', client_id, registered_client,
                         ttl=CLIENT_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - the store's errors vary
        logger.warning('OAuth client lifetime not extended: %s',
                       type(exc).__name__)


def _issue_tokens(grant, chain_id, access_scopes=None):
    """An access token and a fresh refresh token for `grant` (the code
    record or the refresh record being rotated). Both carry the audience, the
    tenant and the consent; the refresh token joins `chain_id`, the thread
    that reuse detection cuts (§13.5).

    `access_scopes` narrows this one access token (a refresh that asked for
    less). The refresh token always carries the grant's own scopes, so the
    next refresh can have them all again."""
    if access_scopes is None:
        access_scopes = grant['scopes']
    _extend_client_lifetime(grant['client_id'])
    access_token = secrets.token_urlsafe(48)
    _oauth_store_set('access-token', access_token, {
        'client_id': grant['client_id'],
        'scopes': access_scopes,
        'tenant_id': grant['tenant_id'],
        'aud': grant.get('aud'),
        'consent_id': grant.get('consent_id'),
        'exp': time.time() + TOKEN_TTL_SECONDS,
    }, ttl=TOKEN_TTL_SECONDS)
    refresh_token = secrets.token_urlsafe(48)
    refresh_exp = time.time() + REFRESH_TTL_SECONDS
    _oauth_store_set('refresh-token', refresh_token, {
        'client_id': grant['client_id'],
        'scopes': grant['scopes'],
        'tenant_id': grant['tenant_id'],
        'aud': grant.get('aud'),
        'consent_id': grant.get('consent_id'),
        'chain_id': chain_id,
        'exp': refresh_exp,
    }, ttl=REFRESH_TTL_SECONDS)
    chain = _oauth_store_get('refresh-chain', chain_id) or {}
    access_hashes = list(chain.get('access_hashes') or [])[-64:]
    access_hashes.append(hashlib.sha256(access_token.encode('utf-8')).hexdigest())
    _oauth_store_set('refresh-chain', chain_id, {
        'current': refresh_token, 'revoked': False, 'access_hashes': access_hashes,
    }, ttl=REFRESH_TTL_SECONDS)
    response = jsonify({
        'access_token': access_token,
        'token_type': 'Bearer',
        'expires_in': TOKEN_TTL_SECONDS,
        'refresh_token': refresh_token,
        'scope': ' '.join(access_scopes),
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


def _client_authenticates(body, client_id_on_grant):
    """The client presenting `body` is the one the grant was issued to,
    authenticated the way it registered. Returns an error response or None."""
    client_id, client_secret = _presented_client_credentials(body)
    registered_client = _oauth_store_get('client', client_id_on_grant) or {}
    auth_method = registered_client.get('token_endpoint_auth_method', 'client_secret_post')
    if auth_method == 'none':
        if not client_id:
            return jsonify({'error': 'invalid_request',
                          'error_description': 'client_id required for a public client'}), 400
    else:
        expected_secret = registered_client.get('client_secret') or ''
        if not client_secret or not expected_secret or not constant_time_equal(
                client_secret, expected_secret):
            return jsonify({'error': 'invalid_client'}), 401
    if client_id and client_id != client_id_on_grant:
        return jsonify({'error': 'invalid_grant',
                      'error_description': 'Client ID mismatch'}), 400
    return None


def _revoke_refresh_chain(chain_id):
    """End a chain: the live refresh token and every access token the chain
    issued die together. An access token minted beside a refresh token that
    was just replayed is the same compromise with a shorter fuse."""
    chain = _oauth_store_get('refresh-chain', chain_id)
    if not chain:
        return
    current = chain.get('current')
    if current:
        _oauth_store_delete('refresh-token', current)
    for token_hash in chain.get('access_hashes') or []:
        _oauth_revoke_hash(token_hash, TOKEN_TTL_SECONDS)
    _oauth_store_set('refresh-chain', chain_id, {'current': None, 'revoked': True,
                                                 'access_hashes': []},
                     ttl=REFRESH_TTL_SECONDS)


def _refresh_grant(body):
    """`grant_type=refresh_token` with rotation (OAuth 2.1 §4.3.1, §13.5).

    The presenter is authenticated first, then what it asks for is checked;
    only then is the token spent. A token that was already spent is a reuse:
    the whole chain is revoked, access tokens included, because either the
    client or somebody holding a copy of its token is replaying, and the
    server cannot tell which.
    """
    presented = (body.get('refresh_token') or '').strip()
    if not presented:
        return jsonify({'error': 'invalid_request',
                      'error_description': 'refresh_token required'}), 400
    presented_hash = hashlib.sha256(presented.encode('utf-8')).hexdigest()
    record = _oauth_store_get('refresh-token', presented)
    if not record:
        spent_chain = _oauth_store_get('refresh-used', presented_hash)
        if spent_chain:
            _revoke_refresh_chain(spent_chain)
        return jsonify({'error': 'invalid_grant'}), 400
    # The presenter is authenticated against the client the token was issued
    # to BEFORE the token is spent: a stranger who has the value but not the
    # client's credential must not be able to burn it for the real client.
    refused = _client_authenticates(body, record['client_id'])
    if refused is not None:
        return refused
    # What the request asks for is checked BEFORE the token is spent too. A
    # wrong `resource` or `scope` is the client's mistake, and it can correct
    # it; spent first, its next refresh would be a replay and end the chain.
    # A JSON body can carry either as something other than a string.
    if not all(isinstance(body.get(name) or '', str)
               for name in ('resource', 'scope')):
        return jsonify({'error': 'invalid_request',
                      'error_description': 'resource and scope must be strings'}), 400
    resource = (body.get('resource') or '').strip()
    if resource and resource != record.get('aud'):
        return jsonify({'error': 'invalid_target'}), 400
    requested = (body.get('scope') or '').split()
    if requested and not set(requested) <= set(record['scopes']):
        return jsonify({'error': 'invalid_scope'}), 400
    if _oauth_store_pop('refresh-token', presented) is None:
        # Spent between the read and now: a concurrent presentation. That is
        # the reuse rule's territory, and the chain goes with it.
        _revoke_refresh_chain(record['chain_id'])
        return jsonify({'error': 'invalid_grant'}), 400
    _oauth_store_set('refresh-used', presented_hash, record['chain_id'],
                     ttl=max(1, int(record['exp'] - time.time())))
    chain = _oauth_store_get('refresh-chain', record['chain_id']) or {}
    if chain.get('revoked') or record['exp'] < time.time():
        return jsonify({'error': 'invalid_grant'}), 400
    if not consent_is_live(record.get('consent_id')):
        return jsonify({'error': 'invalid_grant'}), 400
    if tenant_closed(record.get('tenant_id')):
        return jsonify({'error': 'invalid_grant'}), 400
    # Fewer scopes narrow this access token only: the record keeps its own.
    return _issue_tokens(record, chain_id=record['chain_id'],
                         access_scopes=requested or None)


def _presented_client_credentials(body):
    """(client_id, client_secret) from the POST body, else HTTP Basic."""
    client_id = body.get('client_id')
    client_secret = body.get('client_secret')
    basic = request.authorization
    if basic is not None and basic.type == 'basic':
        client_id = client_id or basic.username
        client_secret = client_secret or basic.password
    return client_id, client_secret

# SMART-on-FHIR v2 scope definitions
SMART_SCOPES = {
    'fhir.read': 'Read FHIR resources (redacted)',
    'fhir.write': 'Create and update FHIR resources (requires step-up)',
    'context.read': 'Read pre-built context envelopes',
    'context.write': 'Ingest bundles and create context envelopes',
    'audit.read': 'Read audit event records',
    'smart/patient/*.read': 'SMART-on-FHIR patient-level read access',
    'smart/patient/*.write': 'SMART-on-FHIR patient-level write access',
}

# In-memory stores (production: use Redis or database)
_registered_clients = {}  # client_id -> {client_secret, redirect_uris, scopes, name}
_auth_codes = {}  # code -> {client_id, code_challenge, scopes, tenant_id, exp}
_access_tokens = {}  # token -> {client_id, scopes, tenant_id, exp}
_revoked_tokens = set()  # revoked token hashes
_redis_client = None

_consent_requests = {}  # request_id -> parked authorize parameters (§13.3)
_consents = {}  # consent_id -> {tenant_id, client_id, scopes, granted_at, revoked_at}
_refresh_tokens = {}  # refresh token -> {client_id, scopes, tenant_id, aud, consent_id, chain_id, exp}
_refresh_used = {}  # sha256(rotated refresh token) -> chain_id, for reuse detection
_refresh_chains = {}  # chain_id -> {current, revoked}

_OAUTH_STORES = {
    'client': _registered_clients,
    'auth-code': _auth_codes,
    'access-token': _access_tokens,
    'consent-request': _consent_requests,
    'consent': _consents,
    'refresh-token': _refresh_tokens,
    'refresh-used': _refresh_used,
    'refresh-chain': _refresh_chains,
}


def _is_production():
    return resolve_app_env() == 'production'


def _get_redis_client():
    global _redis_client
    if _redis_client is not None:
        return _redis_client
    redis_url = os.environ.get('REDIS_URL', '').strip()
    if not redis_url:
        return None
    import redis
    _redis_client = redis.Redis.from_url(redis_url, decode_responses=True)
    return _redis_client


def _oauth_key(kind, key):
    digest = hashlib.sha256(key.encode('utf-8')).hexdigest()
    return f'healthclaw:oauth:{kind}:{digest}'


def _oauth_store_set(kind, key, value, ttl=None):
    client = _get_redis_client()
    if client is not None:
        try:
            client.set(
                _oauth_key(kind, key),
                json.dumps(value, separators=(',', ':')),
                ex=ttl,
            )
            return
        except Exception as exc:  # noqa: BLE001 - Redis errors vary
            logger.error('OAuth Redis write failed: %s', type(exc).__name__)
            if _is_production():
                raise RuntimeError('OAuth state store unavailable') from None
    _OAUTH_STORES[kind][key] = value


def _oauth_store_add(kind, key, value, ttl=None):
    """Store `value` only when `key` has no record. True when it was stored.

    One step, so nothing can land between the look and the write: SET NX in
    Redis, dict.setdefault in memory. A Redis failure in production raises,
    as _oauth_store_set does: a store that cannot answer is never read as
    "no record". The in-memory store ignores `ttl`, here as in
    _oauth_store_set, so without Redis a record lasts until the process
    restarts.
    """
    client = _get_redis_client()
    if client is not None:
        try:
            return bool(client.set(
                _oauth_key(kind, key),
                json.dumps(value, separators=(',', ':')),
                ex=ttl,
                nx=True,
            ))
        except Exception as exc:  # noqa: BLE001 - Redis errors vary
            logger.error('OAuth Redis conditional write failed: %s',
                         type(exc).__name__)
            if _is_production():
                raise RuntimeError('OAuth state store unavailable') from None
    return _OAUTH_STORES[kind].setdefault(key, value) is value


def _decode_oauth_value(raw):
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8')
    return json.loads(raw)


def _oauth_store_get(kind, key):
    client = _get_redis_client()
    if client is not None:
        try:
            return _decode_oauth_value(client.get(_oauth_key(kind, key)))
        except Exception as exc:  # noqa: BLE001
            logger.error('OAuth Redis read failed: %s', type(exc).__name__)
            if _is_production():
                return None
    return _OAUTH_STORES[kind].get(key)


def _oauth_store_pop(kind, key):
    """Atomically consume a one-time value when backed by Redis."""
    client = _get_redis_client()
    if client is not None:
        try:
            return _decode_oauth_value(client.getdel(_oauth_key(kind, key)))
        except Exception as exc:  # noqa: BLE001
            logger.error('OAuth Redis consume failed: %s', type(exc).__name__)
            if _is_production():
                return None
    return _OAUTH_STORES[kind].pop(key, None)


def _oauth_store_delete(kind, key):
    client = _get_redis_client()
    if client is not None:
        try:
            client.delete(_oauth_key(kind, key))
        except Exception as exc:  # noqa: BLE001
            logger.error('OAuth Redis delete failed: %s', type(exc).__name__)
    _OAUTH_STORES[kind].pop(key, None)


def _oauth_revoke(token, ttl):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    client = _get_redis_client()
    if client is not None:
        try:
            client.set(_oauth_key('revoked', token_hash), '1', ex=max(1, ttl))
            return
        except Exception as exc:  # noqa: BLE001
            logger.error('OAuth Redis revoke failed: %s', type(exc).__name__)
            if _is_production():
                raise RuntimeError('OAuth state store unavailable') from None
    _revoked_tokens.add(token_hash)


def _oauth_revoke_hash(token_hash, ttl):
    """Revoke by hash: the chain record keeps hashes, never token values."""
    client = _get_redis_client()
    if client is not None:
        try:
            client.set(_oauth_key('revoked', token_hash), '1', ex=max(1, ttl))
            return
        except Exception as exc:  # noqa: BLE001
            logger.error('OAuth Redis revoke failed: %s', type(exc).__name__)
            if _is_production():
                raise RuntimeError('OAuth state store unavailable') from None
    _revoked_tokens.add(token_hash)


def _oauth_is_revoked(token_hash):
    client = _get_redis_client()
    if client is not None:
        try:
            return bool(client.exists(_oauth_key('revoked', token_hash)))
        except Exception as exc:  # noqa: BLE001
            logger.error('OAuth Redis revocation read failed: %s',
                         type(exc).__name__)
            if _is_production():
                return True
    return token_hash in _revoked_tokens


def register_oauth_routes(blueprint):
    """Register OAuth 2.1 endpoints on the given Flask blueprint."""

    # --- Well-Known Discovery ---

    @blueprint.route('/.well-known/oauth-authorization-server', methods=['GET'])
    def oauth_discovery():
        """RFC 8414 OAuth Authorization Server Metadata (the prefixed copy;
        the issuer-root copy is registered in `main`)."""
        return jsonify(discovery_document())

    # --- SMART-on-FHIR Well-Known ---

    @blueprint.route('/.well-known/smart-configuration', methods=['GET'])
    def smart_configuration():
        """SMART App Launch v2 configuration."""
        base = issuer()
        return jsonify({
            'authorization_endpoint': f'{base}/r6/fhir/oauth/authorize',
            'token_endpoint': f'{base}/r6/fhir/oauth/token',
            'registration_endpoint': f'{base}/r6/fhir/oauth/register',
            'revocation_endpoint': f'{base}/r6/fhir/oauth/revoke',
            'scopes_supported': list(SMART_SCOPES.keys()),
            'capabilities': [
                'launch-standalone',
                'client-public',
                'client-confidential-symmetric',
                'context-standalone-patient',
                'permission-patient',
                'sso-openid-connect',
            ],
            'code_challenge_methods_supported': ['S256'],
        })

    # --- Dynamic Client Registration (RFC 7591) ---

    @blueprint.route('/oauth/register', methods=['POST'])
    def register_client():
        """Register an OAuth client dynamically."""
        body = request.get_json(silent=True)
        if not body:
            return jsonify({'error': 'invalid_request'}), 400

        redirect_uris = body.get('redirect_uris')
        if (not isinstance(redirect_uris, list) or not redirect_uris
                or not all(redirect_uri_allowed(u) for u in redirect_uris)):
            return jsonify({
                'error': 'invalid_redirect_uri',
                'error_description': 'redirect_uris must be https URLs or '
                'plain-http loopback URLs (localhost, 127.0.0.1, [::1]): '
                'a host of only ASCII letters, digits, dots and hyphens, '
                'an optional port from 1 to 65535, and no userinfo, '
                'percent-escapes, backslash, whitespace, control characters '
                'or fragment',
            }), 400
        auth_method = body.get('token_endpoint_auth_method') or 'client_secret_post'
        if auth_method not in CLIENT_AUTH_METHODS:
            return jsonify({
                'error': 'invalid_client_metadata',
                'error_description': 'token_endpoint_auth_method must be one of '
                + ', '.join(CLIENT_AUTH_METHODS),
            }), 400

        client_id = str(uuid.uuid4())
        client_secret = None if auth_method == 'none' else secrets.token_urlsafe(32)
        client_name = clean_client_name(body.get('client_name'))
        scope = body.get('scope', 'fhir.read context.read')
        issued_at = int(time.time())

        _oauth_store_set('client', client_id, {
            'client_secret': client_secret,
            'redirect_uris': redirect_uris,
            'client_name': client_name,
            'scope': scope,
            'token_endpoint_auth_method': auth_method,
            'created_at': issued_at,
        }, ttl=CLIENT_TTL_SECONDS)
        # Registration is open by design (spec §13.1), so each one is visible:
        # the id, where its codes go, how it authenticates. PHI-free, and the
        # chosen name and any secret stay out. %r keeps a crafted host from
        # writing its own log line.
        logger.info('OAuth client registered: client_id=%s auth_method=%s '
                    'redirect_hosts=%r', client_id, auth_method,
                    sorted({redirect_host(u) or '' for u in redirect_uris}))

        response = {
            'client_id': client_id,
            'client_id_issued_at': issued_at,
            'client_name': client_name,
            'redirect_uris': redirect_uris,
            'scope': scope,
            'token_endpoint_auth_method': auth_method,
        }
        if client_secret is not None:
            response['client_secret'] = client_secret
            # RFC 7591 §3.2.1: 0 means the secret has no set expiry. The
            # record's lifetime restarts with every token issued, so no
            # time given here would be true, and a client that believed one
            # would register again and drop a working refresh chain. A
            # client left unused still expires; it learns that from
            # `invalid_client`, as a public client does.
            response['client_secret_expires_at'] = 0
        return jsonify(response), 201

    # --- Authorization Endpoint ---

    @blueprint.route('/oauth/authorize', methods=['GET'])
    def authorize():
        """OAuth 2.1 authorization endpoint (PKCE required)."""
        client_id = request.args.get('client_id')
        redirect_uri = request.args.get('redirect_uri')
        scope = request.args.get('scope', 'fhir.read')
        state = request.args.get('state', '')
        code_challenge = request.args.get('code_challenge')
        code_challenge_method = request.args.get('code_challenge_method', 'S256')

        if not client_id or not redirect_uri:
            return jsonify({'error': 'invalid_request',
                          'error_description': 'client_id and redirect_uri required'}), 400

        # Validate client exists and redirect_uri is registered
        registered_client = _oauth_store_get('client', client_id)
        if not registered_client:
            return jsonify({'error': 'invalid_client',
                          'error_description': 'Client not registered'}), 401
        if not any(redirect_uri_matches(redirect_uri, registered)
                   for registered in registered_client.get('redirect_uris', [])):
            return jsonify({'error': 'invalid_request',
                          'error_description': 'redirect_uri not registered for this client'}), 400
        # A client stored before the redirect rule tightened can hold a URI
        # no Location header carries. Refuse here, before anything is parked
        # or consented to, rather than after (#846).
        if not redirect_uri_allowed(redirect_uri):
            return _unredirectable()

        if not code_challenge:
            return jsonify({'error': 'invalid_request',
                          'error_description': 'PKCE code_challenge required (RFC 7636)'}), 400

        if code_challenge_method != 'S256':
            return jsonify({'error': 'invalid_request',
                          'error_description': 'Only S256 code_challenge_method supported'}), 400

        # From here the redirect URI is the client's own registered one, so
        # protocol errors go back to it (OAuth 2.1 §4.1.2.1) instead of to a
        # JSON body a browser popup cannot act on.
        resource = (request.args.get('resource') or '').strip()
        policies = resource_policies()
        if resource and resource not in policies:
            # RFC 8707 §2: an audience we do not know is refused, and is never
            # recorded as sent — that would make `aud` a caller-chosen string.
            return _redirect_to_client(redirect_uri, state, error='invalid_target',
                                       error_description='unknown resource')
        audience = resource or fhir_resource()
        policy = policies[audience]

        from r6.tenancy import is_public
        if policy == 'careagents':
            # §13.3 outbound: park the request, send the browser to sign in
            # and decide. Nothing about the client rides in the URL; the
            # consent page fetches it back with the service secret.
            request_id = secrets.token_urlsafe(24)
            exp = int(time.time()) + CONSENT_REQUEST_TTL_SECONDS
            try:
                tag = handoff_tag(f'{request_id}.{exp}')
            except RuntimeError:
                return _redirect_to_client(redirect_uri, state,
                                           error='temporarily_unavailable',
                                           error_description='consent handoff not configured')
            _oauth_store_set('consent-request', request_id, {
                'client_id': client_id,
                # Cleaned again: a client stored before names were cleaned
                # lives up to CLIENT_TTL_SECONDS.
                'client_name': clean_client_name(registered_client.get('client_name')),
                'redirect_uri': redirect_uri,
                'code_challenge': code_challenge,
                'code_challenge_method': code_challenge_method,
                'scopes': scope.split(),
                'state': state,
                'aud': audience,
                'exp': exp,
            }, ttl=CONSENT_REQUEST_TTL_SECONDS)
            separator = '&' if '?' in consent_url() else '?'
            response = redirect(f'{consent_url()}{separator}'
                                f'{urlencode({"req": f"{request_id}.{exp}.{tag}"})}', code=302)
            response.headers['Cache-Control'] = 'no-store'
            return response
        if policy == 'demo':
            # P2-b: for the MCP audience the tenant is config, not a header.
            # The demo tenant must be public; anything else fails closed here
            # rather than minting the strongest token a browser flow can ask for.
            requested_tenant = os.environ.get('MCP_OAUTH_DEMO_TENANT', '').strip()
            if not requested_tenant or (
                    read_auth_enabled() and not is_public(requested_tenant)):
                return jsonify({
                    'error': 'access_denied',
                    'error_description': 'The MCP resource binds a configured '
                    'demo tenant, and none is configured or it is not public.',
                }), 403
        else:
            # H3: this endpoint AUTO-APPROVES with no consent screen and binds
            # the token's tenant from the request header. When read-auth is on,
            # that would let anyone mint a read bearer for any tenant, bypassing
            # the gate. Restrict auto-approve to public/demo tenants; a protected
            # tenant needs real per-user consent (spec §13, not built here).
            requested_tenant = request.headers.get('X-Tenant-Id', 'default')
            if read_auth_enabled() and not is_public(requested_tenant):
                return jsonify({
                    'error': 'access_denied',
                    'error_description': 'Auto-approve authorization is limited to '
                    'public/demo tenants; protected tenants require per-user consent.',
                }), 403

        # Generate authorization code
        code = secrets.token_urlsafe(32)
        _oauth_store_set('auth-code', code, {
            'client_id': client_id,
            'redirect_uri': redirect_uri,
            'code_challenge': code_challenge,
            'code_challenge_method': code_challenge_method,
            'scopes': scope.split(),
            'tenant_id': requested_tenant,
            'aud': audience,
            'consent_id': None,
            'exp': time.time() + 600,  # 10 minutes
        }, ttl=600)

        # OAuth 2.1 §4.1.2: the code travels in a 302 to the registered
        # redirect URI, with RFC 9207 `iss`. A JSON body here is a flow no
        # browser can finish (#568).
        return _redirect_to_client(redirect_uri, state, code=code)

    # --- Consent handoff (spec §13.3, §13.4) ---

    @blueprint.route('/oauth/consent/<request_id>', methods=['GET'])
    def consent_request(request_id):
        """What the consent page shows: who is asking and for what. Service
        credential only — the page is the caller, never the browser."""
        if not internal_secret_authorized():
            return jsonify({'error': 'forbidden'}), 403
        parked = _oauth_store_get('consent-request', request_id)
        if not parked or parked['exp'] < time.time():
            return jsonify({'error': 'not_found'}), 404
        return jsonify({
            'request_id': request_id,
            'client_id': parked['client_id'],
            'client_name': parked['client_name'],
            # Where the code goes: what the page names the app by, since a
            # self-registered client picks its own name but not this.
            'redirect_host': redirect_host(parked['redirect_uri']),
            'scopes': parked['scopes'],
            'exp': parked['exp'],
        })

    @blueprint.route('/oauth/consent/<request_id>/discard', methods=['POST'])
    def consent_discard(request_id):
        """A "no" that goes nowhere (#846). CareAgents calls this when the
        person declines a client whose address it does not recognize: the
        parked request is spent at once, so an older tab or another account
        cannot approve it later, and no redirect goes to the stranger's
        address. Service credential only. 204 when spent here, 404 when it
        was already gone; either way it can no longer be approved."""
        if not internal_secret_authorized():
            return jsonify({'error': 'forbidden'}), 403
        parked = _oauth_store_pop('consent-request', request_id)
        if not parked:
            return jsonify({'error': 'not_found'}), 404
        # Nothing from the parked record is logged: the OAuth store also holds
        # client secrets, so a value read from it is treated as sensitive.
        logger.info('OAuth consent request discarded')
        return '', 204

    @blueprint.route('/oauth/consent/return', methods=['GET'])
    def consent_return():
        """§13.3 inbound: the signed decision comes back through the browser.

        Verified in this order, each refusal a plain 400 with no detail a
        forger could use: the tag, the expiry, the nonce (never twice), the
        parked request (popped exactly once), the tenant shape. A denial goes
        back to the client as `access_denied`; an approval is audited under
        the tenant before any code exists, and the code is bound to the
        tenant the grant names and to the consent.
        """
        payload = decode_grant(request.args.get('grant', ''))
        if payload is None:
            return jsonify({'error': 'invalid_request'}), 400
        exp = payload.get('exp')
        if not isinstance(exp, (int, float)) or exp < time.time():
            return jsonify({'error': 'invalid_request'}), 400
        nonce = payload.get('nonce')
        if not isinstance(nonce, str) or not nonce or not mark_nonce_used(nonce, exp):
            return jsonify({'error': 'invalid_request'}), 400
        parked = _oauth_store_pop('consent-request', str(payload.get('request_id', '')))
        if not parked or parked['exp'] < time.time():
            return jsonify({'error': 'invalid_request'}), 400

        redirect_uri, state = parked['redirect_uri'], parked['state']
        # Checked before the consent is stored or audited: a yes that cannot
        # reach the client must not leave a consent behind (#846).
        if not redirect_uri_allowed(redirect_uri):
            return _unredirectable()
        if payload.get('decision') != 'approved':
            return _redirect_to_client(redirect_uri, state, error='access_denied')

        tenant_id = payload.get('tenant_id')
        consent_id = payload.get('consent_id')
        if (not isinstance(tenant_id, str) or not _TENANT_ID_PATTERN.fullmatch(tenant_id)
                or not isinstance(consent_id, str) or not consent_id):
            return jsonify({'error': 'invalid_request'}), 400
        # A closure committed before this check refuses the approval: no
        # consent is stored and no code is issued. One committed between
        # this check and the consent write below is not caught here (#1188);
        # the code it leaves is refused at the exchange.
        if tenant_closed(tenant_id):
            return _redirect_to_client(redirect_uri, state, error='access_denied')

        from r6.audit import add_audit_event
        from r6.models import db
        # Stored only if the consent id has no record, in one step. A record
        # already there is a replay, or the tombstone a revoke left before
        # this return arrived (consent_revoke). Neither becomes a live
        # consent, and neither is overwritten.
        if not _oauth_store_add('consent', consent_id, {
            'tenant_id': tenant_id,
            'client_id': parked['client_id'],
            'scopes': parked['scopes'],
            'granted_at': time.time(),
            'revoked_at': None,
        }, ttl=CONSENT_TTL_SECONDS):
            # The client sees the same access_denied as a person's "no", so
            # the refusal is recorded here. No ids in the log line; the
            # audit row is the tenant's, PHI-free like the approval's.
            logger.warning('consent_return refused: existing record')
            add_audit_event('create', 'Consent', consent_id,
                            agent_id=parked['client_id'], tenant_id=tenant_id,
                            outcome='failure',
                            detail=f"client_id={parked['client_id']} refused: "
                                   'consent id already has a record via=careagents')
            db.session.commit()
            return _redirect_to_client(redirect_uri, state, error='access_denied')
        # A consent is a tenant event (§13.4). PHI-free by construction: a
        # client id, the scopes, and the channel. No account, no label.
        add_audit_event('create', 'Consent', consent_id,
                        agent_id=parked['client_id'], tenant_id=tenant_id,
                        detail=f"client_id={parked['client_id']} "
                               f"scopes={' '.join(parked['scopes'])} via=careagents")
        db.session.commit()

        code = secrets.token_urlsafe(32)
        _oauth_store_set('auth-code', code, {
            'client_id': parked['client_id'],
            'redirect_uri': redirect_uri,
            'code_challenge': parked['code_challenge'],
            'code_challenge_method': parked['code_challenge_method'],
            'scopes': parked['scopes'],
            'tenant_id': tenant_id,
            'aud': parked['aud'],
            'consent_id': consent_id,
            'exp': time.time() + 600,
        }, ttl=600)
        return _redirect_to_client(redirect_uri, state, code=code)

    @blueprint.route('/oauth/consent/<consent_id>/revoke', methods=['POST'])
    def consent_revoke(consent_id):
        """Take a consent back (§13.4). Every token issued under it, access
        or refresh, stops validating at once; introspection answers inactive.
        Service credential only.

        Revoking a consent that exists answers 200, every time. Revoking an
        id with no record answers 404 the first time and leaves a revoked
        tombstone, so a repeat answers 200 `revoked: true` for an id that
        never had a consent. No AuditEvent is written for a tombstone: no
        tenant is known here, and an audit row needs one.
        """
        if not internal_secret_authorized():
            return jsonify({'error': 'forbidden'}), 403
        consent = _oauth_store_get('consent', consent_id)
        if not consent:
            # Not here yet: the person revoked before the signed return
            # arrived. Remember the revocation so that return stores nothing
            # live. Still 404, which the caller reads as already gone.
            #
            # The tombstone carries revoked_at and nothing else: no tenant
            # or client is known here, and consent_is_live, its only reader,
            # needs neither. Written only if the id still has no record, so
            # it cannot replace a consent a return stored since the read.
            if _oauth_store_add('consent', consent_id, {'revoked_at': time.time()},
                                ttl=CONSENT_TTL_SECONDS):
                logger.info('consent_revoke: tombstone stored for an unknown consent id')
                return jsonify({'error': 'not_found'}), 404
            # A return stored the consent between the read and the write:
            # revoke that one.
            consent = _oauth_store_get('consent', consent_id)
            if not consent:
                # A record exists and cannot be read. Saying "not found"
                # would report a live consent as gone.
                return jsonify({'error': 'temporarily_unavailable'}), 503
        if not consent.get('revoked_at'):
            consent['revoked_at'] = time.time()
            _oauth_store_set('consent', consent_id, consent, ttl=CONSENT_TTL_SECONDS)
        return jsonify({'revoked': True, 'consent_id': consent_id})

    # --- Token Endpoint ---

    @blueprint.route('/oauth/token', methods=['POST'])
    def token():
        """OAuth 2.1 token endpoint."""
        grant_type = request.form.get('grant_type') or (request.get_json(silent=True) or {}).get('grant_type')
        body = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
        if grant_type == 'refresh_token':
            return _refresh_grant(body)
        if grant_type != 'authorization_code':
            return jsonify({'error': 'unsupported_grant_type'}), 400

        code = body.get('code')
        code_verifier = body.get('code_verifier')
        client_id, client_secret = _presented_client_credentials(body)

        if not code or not code_verifier:
            return jsonify({'error': 'invalid_request',
                          'error_description': 'code and code_verifier required'}), 400

        # Validate authorization code. Popped before the client is checked so
        # a failed exchange burns the code: a code is single-use either way.
        auth_code = _oauth_store_pop('auth-code', code)
        if not auth_code:
            return jsonify({'error': 'invalid_grant',
                          'error_description': 'Authorization code expired or invalid'}), 400

        if auth_code['exp'] < time.time():
            return jsonify({'error': 'invalid_grant',
                          'error_description': 'Authorization code expired'}), 400

        # Client authentication (RFC 6749 §3.2.1). A public client has no
        # secret, so its `client_id` is the only thing binding the code to the
        # client it was issued to (§4.1.3) and is required. A confidential
        # client authenticates with the secret it was issued, POST body or
        # HTTP Basic; a secret that is absent or wrong is `invalid_client`.
        registered_client = _oauth_store_get('client', auth_code['client_id']) or {}
        auth_method = registered_client.get('token_endpoint_auth_method',
                                            'client_secret_post')
        if auth_method == 'none':
            if not client_id:
                return jsonify({'error': 'invalid_request',
                              'error_description': 'client_id required for a public client'}), 400
        else:
            expected_secret = registered_client.get('client_secret') or ''
            if not client_secret or not expected_secret or not constant_time_equal(
                    client_secret, expected_secret):
                return jsonify({'error': 'invalid_client'}), 401

        if client_id and auth_code['client_id'] != client_id:
            return jsonify({'error': 'invalid_grant',
                          'error_description': 'Client ID mismatch'}), 400

        # Verify redirect_uri matches what was used in authorize
        redirect_uri = body.get('redirect_uri')
        if redirect_uri and redirect_uri != auth_code.get('redirect_uri'):
            return jsonify({'error': 'invalid_grant',
                          'error_description': 'redirect_uri mismatch'}), 400

        # Verify PKCE (S256)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode()).digest()
        ).rstrip(b'=').decode()

        if challenge != auth_code['code_challenge']:
            return jsonify({'error': 'invalid_grant',
                          'error_description': 'PKCE verification failed'}), 400

        # RFC 8707 (P2-c): a `resource` here must be the one the code was
        # issued for; absent, it inherits. A code for one audience is never
        # redeemed for another.
        resource = (body.get('resource') or '').strip()
        if resource and resource != auth_code.get('aud'):
            return jsonify({'error': 'invalid_target',
                          'error_description': 'resource does not match the authorization'}), 400

        # A code issued before its tenant was closed mints nothing after.
        # Asked last, once the code, the client and PKCE have all verified,
        # so a caller who cannot redeem the code learns nothing about closure.
        if tenant_closed(auth_code.get('tenant_id')):
            return jsonify({'error': 'invalid_grant'}), 400

        return _issue_tokens(auth_code, chain_id=secrets.token_urlsafe(16))

    # --- Token Introspection (RFC 7662) ---

    @blueprint.route('/oauth/introspect', methods=['POST'])
    def introspect():
        """Answer whether a token is live, and for whom (spec §3.5 item 3).

        On any doubt the answer is `{"active": false}` and nothing else: an
        unknown, expired or revoked token gets the same shape, so the
        response never says which. The token value is not echoed.
        """
        body = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
        if not introspection_client_authorized(body):
            response = jsonify({'error': 'invalid_client'})
            response.headers['WWW-Authenticate'] = 'Basic realm="introspection"'
            return response, 401
        inactive = jsonify({'active': False})
        inactive.headers['Cache-Control'] = 'no-store'
        token_value = (body.get('token') or '').strip()
        if not token_value:
            return inactive
        ok, info = validate_bearer_token(token_value)
        if not ok or not isinstance(info, dict):
            return inactive
        # A live token for a tenant that is closed, or whose imported records
        # have no Patient, is inactive here too: introspection is what a
        # resource server trusts.
        # So is a token that names no tenant: grant_refusal cannot answer
        # for it, and a resource server has no tenant to serve it under.
        if not info.get('tenant_id') or grant_refusal(info.get('tenant_id')):
            return inactive
        response = jsonify({
            'active': True,
            'token_type': 'Bearer',
            'aud': info.get('aud'),
            'scope': ' '.join(info.get('scopes') or []),
            'tenant_id': info.get('tenant_id'),
            'client_id': info.get('client_id'),
            'exp': int(info['exp']),
        })
        response.headers['Cache-Control'] = 'no-store'
        return response

    # --- Token Revocation (RFC 7009) ---

    @blueprint.route('/oauth/revoke', methods=['POST'])
    def revoke():
        """Revoke an access token."""
        body = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
        token_value = body.get('token')
        if token_value:
            refresh = _oauth_store_pop('refresh-token', token_value)
            if refresh:
                _revoke_refresh_chain(refresh['chain_id'])
                return '', 200
            token_info = _oauth_store_get('access-token', token_value) or {}
            ttl = max(1, int(token_info.get('exp', time.time()) - time.time()))
            _oauth_store_delete('access-token', token_value)
            _oauth_revoke(token_value, ttl)
        return '', 200


def validate_bearer_token(token):
    """
    Validate a bearer token and return (is_valid, token_info_or_error).

    Returns:
        tuple: (True, {client_id, scopes, tenant_id}) or (False, error_string)
    """
    if not token:
        return False, 'No token provided'

    # Check revocation
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    if _oauth_is_revoked(token_hash):
        return False, 'Token has been revoked'

    token_info = _oauth_store_get('access-token', token)
    if not token_info:
        return False, 'Token not found or expired'

    if token_info['exp'] < time.time():
        _oauth_store_delete('access-token', token)
        return False, 'Token expired'

    if not consent_is_live(token_info.get('consent_id')):
        return False, 'Consent revoked'

    return True, token_info


def tenant_closed(tenant_id):
    """True when the tenant's account holder disconnected or deleted it.

    A closed tenant answers inactive at introspection, refuses a code
    exchange, a refresh and a consent return, and refuses an OAuth read
    (r6.read_auth). Resolved by
    module attribute at call time, and imported lazily: r6.fasten imports
    the access kernel, which imports this module through r6.read_auth.

    False for an empty tenant id: a token that names no tenant names no
    closed one. Introspection answers inactive for such a token on its own
    check, and the read gate refuses it on the tenant match
    (tests/test_oauth_closed_tenant.py). A failed lookup raises; no
    caller here catches it, so the request ends as a 500 and answers nothing.
    """
    from r6.fasten import models as _fasten_models_mod
    return _fasten_models_mod.tenant_closed(tenant_id)


def grant_refusal(tenant_id):
    """Why a valid token may not be honoured for this tenant now, or None.

    The one question the read gate (r6.read_auth) and introspection both ask,
    so they cannot disagree. The reason is fixed words for an audit row, and
    is never sent to the caller. A failed lookup raises, as in tenant_closed.

    Neither reason revokes the grant. A code exchange and a refresh ask only
    tenant_closed: a token they issue reads nothing here until the reason is
    gone, and refusing a refresh would spend it.
    """
    if tenant_closed(tenant_id):
        return 'tenant disconnected'
    from r6 import unowned_records
    if unowned_records.imported_without_patient(tenant_id):
        return 'imported records have no Patient'
    return None


def consent_is_live(consent_id):
    """True when the token was issued without a consent (the auto-approve
    paths) or under one that exists and is not revoked (§13.4)."""
    if not consent_id:
        return True
    consent = _oauth_store_get('consent', consent_id)
    return bool(consent) and not consent.get('revoked_at')


def require_scope(*required_scopes):
    """
    Flask route decorator that checks for required OAuth scopes.
    Falls through gracefully if no Authorization header is present
    (allowing HMAC step-up to handle auth instead).

    No route uses this today. It does NOT ask grant_refusal: before a route
    adopts it, add that check here or move it into validate_bearer_token
    (#1159), or a token is accepted there that the read gate refuses.
    """
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            auth_header = request.headers.get('Authorization', '')
            if not auth_header.startswith('Bearer '):
                # No OAuth token — fall through to step-up auth
                return f(*args, **kwargs)

            token = auth_header[7:]
            valid, result = validate_bearer_token(token)
            if not valid:
                return jsonify({
                    'resourceType': 'OperationOutcome',
                    'issue': [{
                        'severity': 'error',
                        'code': 'security',
                        'diagnostics': f'Bearer token rejected: {result}'
                    }]
                }), 401

            # Check scopes
            token_scopes = set(result['scopes'])
            if not any(s in token_scopes for s in required_scopes):
                return jsonify({
                    'resourceType': 'OperationOutcome',
                    'issue': [{
                        'severity': 'error',
                        'code': 'security',
                        'diagnostics': f'Insufficient scope. Required: {", ".join(required_scopes)}'
                    }]
                }), 403

            return f(*args, **kwargs)
        return decorated
    return decorator
