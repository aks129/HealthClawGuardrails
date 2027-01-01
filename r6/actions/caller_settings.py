"""Caller settings: what the AI caller says, set by the operator.

One row for the whole deployment, not per tenant: the greeting spoken after
the fixed disclosure, and the voicemail text left after the fixed voicemail
prefix. No row means the shipped texts, so nothing changes until someone
saves.

The greeting applies only to person-identified playbooks. A playbook with
"identifies": "service" (office-info is one) opens with a fixed line that
names the operator's service, so a saved greeting changes nothing it says.
The voicemail applies to both.

The disclosure (the AI assistant line and the recording notice), the
voicemail prefix (the AI assistant line) and the call rules are not
settings. They are shown read-only, from the code constants in
r6/actions/playbooks/render.py, which also owns the rules every saved text
must pass.

The builder reads these once, when a call is proposed, and seals the
rendered words into the plan. Saving here never changes a plan already
proposed.

An operator console calls these routes with the internal secret, the same
gate and the same bounded refusal audit as the other secret-only routes
(#1131). They take no tenant. A save is audited with no tenant, naming
which fields changed and the new version, never the text. Every refusal is
audited too, with no tenant, through the same bounded refusal path, with a
fixed detail naming only the reason: a missing secret, a tenant credential
present beside the secret (403, naming its kind), a body that is not an
object (400), a version conflict (409) or an invalid setting (422, with its
codes). Two cases leave no caller-settings row: a request the rate limiter
answers 429 before this module runs, and a refusal past the per-client
refusal budget, which leaves the budget's one row or nothing.

The gate checks the secret first, before the body is parsed. Then it
refuses any tenant credential that is present, as the kernel reads them
(see TENANT_SOURCE_KINDS); for the body fields that means parsing the body,
which happens only after the secret has passed.

The console's own checks live in the operator console's own repository,
and a reviewer there checks them:
- test_a_non_owner_gets_what_admin_funnel_gives
  (owner-only, on all three routes);
- test_a_form_post_is_refused_before_the_engine
  (forged requests: JSON only);
- sign-in: test_a_non_owner_gets_what_admin_funnel_gives, whose
  signed-out client gets the same 404 as /admin/funnel, plus
  test_closed_for_everyone_when_no_owner_is_set and
  test_a_confirm_link_session_is_refused_as_on_admin_funnel.

Nothing checks the texts for health content beyond the red-flag screen,
which runs at save and again in the stored-settings check at propose.
The approval card, which shows both texts verbatim, is the last control.

GET  /r6/admin/caller-settings          current settings, defaults, fixed texts
PUT  /r6/admin/caller-settings          save, with the version last read
POST /r6/admin/caller-settings/preview  render without saving

The 200-character limits count Unicode code points of the composed (NFC)
text, and apply to the template as saved (greeting_body with its {name} and
{label}), not to the message once the name and business are filled in.
A 422 names greeting_body or voicemail_message as its field, or null for an
error about the request as a whole.
"""

import logging
import re
import unicodedata

from flask import Blueprint, jsonify, request, session
from sqlalchemy.exc import IntegrityError

from models import db
from r6.access import audit, audit_unattributed_refusal
from r6.actions.models import _utcnow
from r6.actions.playbooks.render import (CALL_RULES, DEFAULT_GREETING_BODY,
                                         DEFAULT_VOICEMAIL_BODY, DISCLOSURE,
                                         GREETING_MAX, SERVICE_CALL_RULES,
                                         VOICEMAIL_MAX,
                                         VOICEMAIL_PREFIX,
                                         greeting_body_error, opening_line,
                                         voicemail_line,
                                         voicemail_message_error)
from r6.actions.safety import screen_text
from r6.body_guard import json_body_within_depth
from r6.fhir_proxy import SHARP_SERVER_URL_HEADER
from r6.internal_auth import internal_secret_presented
from r6.rate_limit import rate_limit_middleware
from r6.read_auth import TENANT_SESSION_KEY

logger = logging.getLogger(__name__)

admin_blueprint = Blueprint('caller_settings', __name__,
                            url_prefix='/r6/admin')
rate_limit_middleware(admin_blueprint)

_ROW_ID = 1
DEFAULTS = {'greeting_body': DEFAULT_GREETING_BODY,
            'voicemail_message': DEFAULT_VOICEMAIL_BODY}
#: Room for every setting name, comma-joined.
CHANGED_MAX = 64
_RULES = {'greeting_body': greeting_body_error,
          'voicemail_message': voicemail_message_error}
#: An opaque operator account id (such as acct_<hex>). The charset keeps
#: an email address or a spaced name out of the row.
UPDATED_BY_MAX = 64
_UPDATED_BY = re.compile(r'[A-Za-z0-9._:-]{1,%d}' % UPDATED_BY_MAX)
#: Shown in the preview. Synthetic; never a person's details.
SAMPLE_NAME = 'Sam Sample'
SAMPLE_LABEL = 'Example Street Pharmacy'

#: Audit detail for a call refused for lacking the secret. Fixed.
REFUSED = 'caller settings refused; reason=no-secret'
#: Audit detail for a call that carries the secret and a tenant credential.
#: Fixed; the kind is one of the names below, never what was sent.
TENANT_REFUSED = 'caller settings refused; reason=tenant-credential; kind=%s'

#: Every way a request names a tenant or presents a tenant's credential, as
#: the kernel reads them. Headers: the step-up token and its bearer alias,
#: which also carries an OAuth token (r6/access.py, r6/read_auth.py);
#: X-Tenant-Id (TenantSource.HEADER); the SHARP server URL, from which a
#: tenant is synthesized (TenantSource.SHARP). The signed-link session's
#: tenant (TenantSource.SESSION). The query keys any route reads
#: (TenantSource.QUERY). The body keys: TenantSource.BODY's tenant_id and
#: the step-up token field a body may carry.
_TENANT_HEADERS = ('X-Step-Up-Token', 'Authorization', 'X-Tenant-Id',
                   SHARP_SERVER_URL_HEADER)
_TENANT_QUERY_KEYS = ('tenant_id', 'tenant', 't')
_TENANT_BODY_KEYS = ('tenant_id', 'step_up_token')

#: Every place the kernel can learn a tenant from (r6.access.TenantSource),
#: by name, mapped to the refusal kind that covers it here. DEFAULT is the
#: route's own literal, not something a request carries, so it maps to
#: None. tests/actions/test_caller_settings.py fails when TenantSource
#: gains a member this map does not classify.
TENANT_SOURCE_KINDS = {
    'SESSION': 'session',
    'HEADER': 'x-tenant-id',
    'QUERY': 'query',
    'BODY': 'body',
    'SHARP': 'x-fhir-server-url',
    'DEFAULT': None,
}

#: Every error message, by code. Fixed: none repeats what was sent.
MESSAGES = {
    'required': 'A value is required.',
    'too_long': 'This is longer than the limit.',
    'surrounding_space': 'Remove the space at the start or the end.',
    'invalid_characters': 'Remove line breaks, tabs and invisible or '
                          'blank characters.',
    'placeholders': 'Include {name} once and {label} once, and no other '
                    'curly braces.',
    'braces': 'Curly braces are not allowed here.',
    'digits': 'Numbers are not allowed here.',
    'denies_ai': 'The caller must not deny being an AI or claim to be a '
                 'person.',
    'red_flag': 'This text has words the emergency screen refuses.',
    'stored_invalid': 'The saved text no longer passes the checks. Enter a '
                      'new one, or send null for the default.',
    'unknown_field': 'This request has a field that is not a setting.',
    'invalid_settings': 'The settings must be an object.',
    'invalid_version': 'The version must be the whole number last read.',
    'invalid_updated_by': 'The operator id must be 1 to %d letters, '
                          'digits, dots, underscores, colons or hyphens.'
                          % UPDATED_BY_MAX,
}


class CallerSettings(db.Model):
    """The one settings row. A null text means the shipped default."""
    __tablename__ = 'caller_settings'

    id = db.Column(db.Integer, primary_key=True)
    version = db.Column(db.Integer, nullable=False)
    greeting_body = db.Column(db.String(GREETING_MAX), nullable=True)
    voicemail_message = db.Column(db.String(VOICEMAIL_MAX), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False)
    updated_by = db.Column(db.String(UPDATED_BY_MAX), nullable=False)


class CallerSettingsSave(db.Model):
    """Who saved which version, and which fields it changed. Never the
    text. One row per successful save, written in the save's transaction;
    the settings row keeps only the latest. Read from the table: no route
    returns it."""
    __tablename__ = 'caller_settings_saves'

    version = db.Column(db.Integer, primary_key=True)
    updated_by = db.Column(db.String(UPDATED_BY_MAX), nullable=False)
    changed = db.Column(db.String(CHANGED_MAX), nullable=False)
    saved_at = db.Column(db.DateTime, nullable=False)


def _row():
    return db.session.get(CallerSettings, _ROW_ID)


def _effective(row):
    if row is None:
        return dict(DEFAULTS)
    return {key: getattr(row, key) if getattr(row, key) is not None
            else DEFAULTS[key] for key in DEFAULTS}


def current():
    """The settings a call proposed now is rendered with."""
    return _effective(_row())


def _setting_error(key, value):
    """The code for why a value cannot be a setting, or None: its rule,
    then the red-flag screen every spoken value passes."""
    code = _RULES[key](value)
    if code is None and screen_text(value) is not None:
        code = 'red_flag'
    return code


def failing_fields(settings):
    """The names of the settings that fail their rule or the red-flag
    screen, sorted. Names only: for a log line or a refusal, never the
    text. The screen runs here as well as at save, because the lexicon can
    grow after a text was saved."""
    return sorted(key for key in DEFAULTS
                  if _setting_error(key, settings.get(key)) is not None)


def _view(row):
    return {
        'settings': _effective(row),
        'defaults': dict(DEFAULTS),
        'fixed': {'disclosure': DISCLOSURE,
                  'voicemail_prefix': VOICEMAIL_PREFIX,
                  'call_rules': CALL_RULES,
                  'service_call_rules': SERVICE_CALL_RULES},
        'limits': {'greeting_body_max': GREETING_MAX,
                   'voicemail_max': VOICEMAIL_MAX},
        'version': 0 if row is None else row.version,
        'updated_at': None if row is None else row.updated_at.isoformat(),
    }


def _error(field, code):
    """One 422 entry. field is a setting name, or None for an error that
    is about the request rather than one setting."""
    return {'field': field, 'code': code, 'message': MESSAGES[code]}


def _refused(action, reason, response):
    """Audit one refusal of a save or a preview, then answer it. No
    tenant; the per-client budget every refusal shares. The detail is
    fixed: the action and the reason, never anything that was sent."""
    audit_unattributed_refusal(detail='caller settings %s refused; reason=%s'
                               % (action, reason))
    return response


def _not_an_object(action):
    return _refused(action, 'not_an_object',
                    (jsonify({'error': 'A JSON object is required'}), 400))


def _invalid(errors, action):
    """422, audited with its codes. Codes are this module's own words."""
    codes = ','.join(sorted({e['code'] for e in errors}))
    return _refused(action, 'invalid; codes=%s' % codes,
                    (jsonify({'errors': errors}), 422))


def _merged(given, base):
    """(settings, errors) for a `settings` object over base. A key left out
    keeps its base value; null means the default. Unknown keys are refused
    with field null and code unknown_field, never echoed."""
    if not isinstance(given, dict):
        return None, [_error(None, 'invalid_settings')]
    if not set(given) <= set(DEFAULTS):
        return None, [_error(None, 'unknown_field')]
    merged, errors = dict(base), []
    for key in DEFAULTS:
        if key not in given:
            # Kept from the saved row, so checked again: a row that skipped
            # the rules, or one a later rule refuses, is named, not used.
            if _setting_error(key, base[key]) is not None:
                errors.append(_error(key, 'stored_invalid'))
            continue
        value = DEFAULTS[key] if given[key] is None else given[key]
        code = _setting_error(key, value)
        if code is not None:
            errors.append(_error(key, code))
        else:
            merged[key] = unicodedata.normalize('NFC', value)
    return (None, errors) if errors else (merged, [])


def _tenant_credential():
    """The kind of tenant credential this request carries, or None. Its
    presence is enough, valid or not, empty or not."""
    for name in _TENANT_HEADERS:
        if name in request.headers:
            return name.lower()
    if TENANT_SESSION_KEY in session:
        return 'session'
    if any(key in request.args for key in _TENANT_QUERY_KEYS):
        return 'query'
    body, _too_deep = json_body_within_depth()
    if isinstance(body, dict) and any(key in body
                                      for key in _TENANT_BODY_KEYS):
        return 'body'
    return None


def _gate():
    """None for an operator's call, else the audited refusal: 403, one
    row. Fail-closed: with no secret configured, nobody holds it. With the
    secret, any tenant credential refuses too: these routes serve the
    operator and no tenant, so nothing a tenant holds may ride along."""
    if not internal_secret_presented():
        audit_unattributed_refusal(detail=REFUSED)
        return jsonify({'error': 'Forbidden'}), 403
    kind = _tenant_credential()
    if kind is not None:
        audit_unattributed_refusal(detail=TENANT_REFUSED % kind)
        return jsonify({'error': 'Forbidden'}), 403
    return None


def _json_object():
    body, too_deep = json_body_within_depth()
    if too_deep or not isinstance(body, dict):
        return None
    return body


@admin_blueprint.route('/caller-settings', methods=['GET'])
def read_caller_settings():
    refusal = _gate()
    if refusal is not None:
        return refusal
    return jsonify(_view(_row()))


@admin_blueprint.route('/caller-settings/preview', methods=['POST'])
def preview_caller_settings():
    """The opening line and voicemail these settings would give, with
    synthetic sample values. Stores nothing. The opening is the one a
    person-identified call speaks; a service-identified call ignores the
    greeting."""
    refusal = _gate()
    if refusal is not None:
        return refusal
    body = _json_object()
    if body is None:
        return _not_an_object('preview')
    if not set(body) <= {'settings'}:
        return _invalid([_error(None, 'unknown_field')], 'preview')
    settings, errors = _merged(body.get('settings'), current())
    if errors:
        return _invalid(errors, 'preview')
    return jsonify({
        'first_message': opening_line(settings['greeting_body'],
                                      name=SAMPLE_NAME, label=SAMPLE_LABEL),
        'voicemail_message': voicemail_line(settings['voicemail_message']),
    })


def _conflict():
    """409 with the version now stored, audited as a refused save."""
    db.session.rollback()
    row = _row()
    response = (jsonify({'error': 'version_conflict',
                         'version': 0 if row is None else row.version}), 409)
    return _refused('save', 'version_conflict', response)


@admin_blueprint.route('/caller-settings', methods=['PUT'])
def save_caller_settings():
    """Save, if `version` is the version the operator last read."""
    refusal = _gate()
    if refusal is not None:
        return refusal
    body = _json_object()
    if body is None:
        return _not_an_object('save')
    errors = []
    if not set(body) <= {'version', 'settings', 'updated_by'}:
        errors.append(_error(None, 'unknown_field'))
    version = body.get('version')
    # bool is an int subclass: `true` is not version 1.
    if type(version) is not int or version < 0:
        errors.append(_error(None, 'invalid_version'))
    updated_by = body.get('updated_by')
    if (not isinstance(updated_by, str)
            or _UPDATED_BY.fullmatch(updated_by) is None):
        errors.append(_error(None, 'invalid_updated_by'))
    row = _row()
    before = _effective(row)
    settings, setting_errors = _merged(body.get('settings'), before)
    errors.extend(setting_errors)
    if errors:
        return _invalid(errors, 'save')
    if version != (0 if row is None else row.version):
        return _conflict()

    # A key left out keeps what is stored; null stores "use the default".
    stored = {key: getattr(row, key) if row is not None else None
              for key in DEFAULTS}
    for key, value in body['settings'].items():
        stored[key] = None if value is None else settings[key]
    fields = dict(stored, updated_at=_utcnow(), updated_by=updated_by,
                  version=version + 1)
    if row is None:
        db.session.add(CallerSettings(id=_ROW_ID, **fields))
        try:
            db.session.flush()
        except IntegrityError:
            return _conflict()   # another first save won
    else:
        # Compare-and-swap: a save that read the same version and got here
        # first leaves this one matching no row.
        moved = CallerSettings.query.filter_by(
            id=_ROW_ID, version=version).update(
            fields, synchronize_session=False)
        if moved != 1:
            return _conflict()
    changed = ','.join(key for key in DEFAULTS
                       if settings[key] != before[key]) or 'none'
    db.session.add(CallerSettingsSave(
        version=version + 1, updated_by=updated_by, changed=changed,
        saved_at=fields['updated_at']))
    try:
        db.session.flush()
    except IntegrityError:
        # A racing save recorded this version first. If the settings row was
        # removed by hand while its history stayed, every save lands here;
        # this line says so. Numbers only.
        logger.error('caller settings history already holds version %d',
                     version + 1)
        return _conflict()
    # Read by no tenant-scoped audit query: an untenanted row. The operator
    # reads the save trail from caller_settings_saves.
    audit(tenant=None, event_type='update', resource_type='CallerSettings',
          agent_id='operator',
          detail='caller settings saved; changed=%s; version=%d'
          % (changed, version + 1))
    db.session.commit()
    db.session.expire_all()
    return jsonify(_view(_row()))
