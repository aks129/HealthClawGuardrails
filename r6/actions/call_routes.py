"""The voice webhook and the two reads of a delegated call's record.

POST /r6/actions/voice-callback/<provider> is how a voice provider reports a
call. It is signed: the adapter verifies the raw bytes and headers with a
secret from the environment, never one in the query string, and nothing
parses the body until that has passed. A refusal is audited with a fixed
reason and no body, since an unverified body is anyone's text. The event is
bound to its action by both the provider's ref and the action id it was
given, each non-empty, so one call's report cannot resolve another.

Two reads, split by trust. A call's transcript is callee speech: untrusted
input that may be written to steer a model.
- /<id>/outcome takes a tenant-bound token, so the agent can read it. It
  carries the disposition, the typed fields the callee's own words confirm
  (see typed_outcome for what "confirm" checks), the names of the fields
  that are not confirmed, and the flags. No string the callee spoke.
- /<id>/call-record takes the internal secret and serves the account
  holder's own page: the transcript and quotes, marked untrusted. It is
  never for a model. It is not passed through apply_redaction, which
  redacts FHIR resources: a transcript is the person's own call, not a
  record, and the internal secret is its gate.
"""
import json
import os
import re
from datetime import datetime

from flask import jsonify, request

from models import db
from r6.access import Scope, audit, require_grant
from r6.actions import voice
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.contacts import internal_only_preamble
from r6.actions.models import ProposedAction
from r6.actions.playbooks import load_all
from r6.actions.routes import _error, _tenant_or_none, actions_blueprint
from r6.actions.state import transition_action
from r6.actions.verdicts import verdict_state
from r6.audit import add_audit_event

KIND = 'delegated-call'

#: Types of the outcome fields the engine adds to every call. The enum
#: values are not declared in code, so those fields are never confirmed.
_COMMON_TYPES = {'reached': 'enum', 'business_confirmed': 'bool',
                 'callee_advised_urgent_care': 'bool', 'follow_up': 'enum'}

#: The disclosure monitor's flags. Only these keys, with boolean values,
#: are ever read back from a record.
FLAGS = ('disclosed_before_business_confirmed', 'disclosed_on_voicemail',
         'keypad_matches_disclosure')

#: Words that say yes or no. "t" is what a contraction such as "can't"
#: leaves after normalizing.
_YES = frozenset({'yes', 'yeah', 'yep', 'yup', 'correct', 'absolutely',
                  'definitely'})
_NO = frozenset({'no', 'nope', 'not', 'never', 'cannot', 't'})
_WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday',
             'saturday', 'sunday')


def _refuse(status, provider, reason):
    """Audit a refused webhook with a fixed reason: no body, no ids from
    it, no tenant, since nothing in it has been trusted."""
    add_audit_event('update', resource_type='ProposedAction',
                    agent_id='voice:%s' % provider, outcome='failure',
                    detail='voice webhook rejected: %s' % reason)
    db.session.commit()
    return _error(status, 'Webhook refused')


@actions_blueprint.route('/voice-callback/<provider>', methods=['POST'])
def voice_callback(provider):
    configured = os.environ.get('VOICE_PROVIDER', '')
    adapter = voice.get_adapter(configured) if provider == configured else None
    if adapter is None:
        return _error(404, 'Unknown provider')
    # The bytes as received, read once. Signature and parse both use these,
    # and nothing above this line has read the stream: if a hook ever does,
    # verification fails here rather than passing over what is left.
    raw = request.get_data(cache=True)
    if not adapter.verify_webhook(dict(request.headers), raw):
        return _refuse(401, adapter.name, 'bad signature')
    try:
        event = adapter.parse_event(raw)
    except ValueError:   # the protocol's malformed body; anything else is a bug
        return _refuse(400, adapter.name, 'malformed body')

    action = (ProposedAction.query.filter_by(
        id=event.metadata_action_id, kind=KIND).first()
        if event.metadata_action_id else None)
    if action is None or not event.provider_ref:
        return _refuse(404, adapter.name, 'unbound')
    if not action.external_ref:
        # The provider called back before the ref was stored. It retries;
        # each try leaves a row, so a retry that never lands is visible.
        add_audit_event('update', resource_type='ProposedAction',
                        resource_id=action.id, tenant_id=action.tenant_id,
                        agent_id='voice:%s' % adapter.name, outcome='failure',
                        detail='voice webhook deferred: ref not stored')
        db.session.commit()
        return _error(409, 'Not ready')
    if action.external_ref != event.provider_ref:
        return _refuse(404, adapter.name, 'unbound')
    if not event.terminal:
        return jsonify({'ok': True, 'note': 'non-terminal event ignored'}), 200

    # The record first: its unique action_id makes a repeat a no-op, and
    # the guarded transition makes the state move at most once.
    state, code = record_terminal_event(action, event, adapter.name)
    state = verdict_state(action.kind, state)
    transition_action(
        action.id, from_states=('executing', 'unknown'), to_state=state,
        actor='voice:%s' % adapter.name,
        outcome_summary=(code if state == 'failed'
                         else json.dumps({'code': code})))
    return jsonify({'ok': True}), 200


def _tokens(text):
    return re.findall(r'[a-z]+|[0-9]+', str(text).lower())


def _norm(text):
    return ' %s ' % ' '.join(_tokens(text))


def _typed(kind, value):
    """The value in its declared type, built here, or None."""
    if kind == 'bool' and isinstance(value, bool):
        return value
    if kind == 'datetime' and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _bool_carried(value, quote, turn):
    """The quote says the value (a yes for true, a no for false), and the
    turn it came from never says the other."""
    want, other = (_YES, _NO) if value else (_NO, _YES)
    return bool(want & set(_tokens(quote))) and not other & set(_tokens(turn))


def _datetime_carried(value, quote):
    """The quote names the value's hour (and minute, unless on the hour) in
    digits, and its day: the weekday, or the day of the month as a second
    number. A time said only in words carries nothing checkable."""
    words = _tokens(quote)
    hours = {str(value.hour), '%02d' % value.hour,
             str(value.hour % 12 or 12)}
    if value.minute and '%02d' % value.minute not in words:
        return False
    for i, word in enumerate(words):
        if word in hours:   # this number as the hour; the day is another
            rest = words[:i] + words[i + 1:]
            if (_WEEKDAYS[value.weekday()] in rest
                    or str(value.day) in rest):
                return True
    return False


def _carried(value, quote, turn):
    if isinstance(value, bool):
        return _bool_carried(value, quote, turn)
    return _datetime_carried(value, quote)


def _serialized(value):
    return value if isinstance(value, bool) else value.isoformat()


def typed_outcome(action, record):
    """(confirmed, unconfirmed). Only the sealed outcome field names are
    considered. A field is confirmed when all of these hold:
    - its value has its declared type, and is rebuilt here, never echoed;
    - its quote is the callee's own words: a normalized, whole-word
      substring of a callee turn, so a quote of the agent's turn confirms
      nothing;
    - the quote carries the value: a yes or a no matching a boolean, with
      no opposite in that turn; a datetime's hour and day in the quote.
    Anything else is unconfirmed, which is the honest default. This checks
    that the callee said words that state the value, not that the callee
    was right or that the provider read the whole call correctly."""
    playbook = action.payload.get('playbook') or {}
    loaded = load_all().get(playbook.get('id'))
    types = dict(_COMMON_TYPES)
    if loaded is not None and loaded.version == playbook.get('version'):
        types.update(loaded.outcome)
    extracted = json.loads(record.outcome_json)
    callee = [_norm(text) for role, text in json.loads(record.transcript_json)
              if role == 'callee']
    confirmed, unconfirmed = {}, []
    for name in action.payload.get('outcome_fields') or ():
        value = _typed(types.get(name), extracted.get(name))
        quote = extracted.get(name + '_quote')
        quote = _norm(quote) if isinstance(quote, str) else ''
        if value is not None and quote.strip() and any(
                quote in turn and _carried(value, quote, turn)
                for turn in callee):
            confirmed[name] = _serialized(value)
        else:
            unconfirmed.append(name)
    return confirmed, unconfirmed


def _record_or_404(tenant, action_id):
    action = ProposedAction.query.filter_by(
        id=action_id, tenant_id=tenant.id, kind=KIND).first()
    record = (CallRecord.query.filter_by(action_id=action_id,
                                         tenant_id=tenant.id).first()
              if action is not None else None)
    return action, record


@actions_blueprint.route('/<action_id>/outcome', methods=['GET'])
def call_outcome(action_id):
    tenant = _tenant_or_none()
    if tenant is None:
        return _error(400, 'X-Tenant-Id header is required')
    require_grant(scope=Scope.TENANT_BOUND, tenant=tenant, also_bearer=True)
    action, record = _record_or_404(tenant, action_id)
    if record is None:
        return _error(404, 'No call record')
    confirmed, unconfirmed = typed_outcome(action, record)
    stored = json.loads(record.flags_json)
    flags = {k: stored[k] for k in FLAGS if isinstance(stored.get(k), bool)}
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=action.id, agent_id=request.headers.get('X-Agent-Id'),
          detail='call outcome read')
    db.session.commit()
    return jsonify({'action_id': action.id, 'status': action.status,
                    'disposition': record.disposition,
                    'duration_s': record.duration_s,
                    'confirmed': confirmed, 'unconfirmed': unconfirmed,
                    'flags': flags})


@actions_blueprint.route('/<action_id>/call-record', methods=['GET'])
def call_record(action_id):
    # A refusal writes one bounded row with a fixed detail (#1131).
    tenant, refusal = internal_only_preamble(
        'call record read refused; reason=no-secret')
    if refusal is not None:
        return refusal
    action, record = _record_or_404(tenant, action_id)
    if record is None:
        return _error(404, 'No call record')
    extracted = json.loads(record.outcome_json)
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=action.id, agent_id='account-holder',
          detail='call record read')
    db.session.commit()
    return jsonify({
        'action_id': action.id, 'disposition': record.disposition,
        'untrusted': True,
        'transcript': [{'role': role, 'text': text} for role, text
                       in json.loads(record.transcript_json)],
        'quotes': {k[:-len('_quote')]: v for k, v in extracted.items()
                   if k.endswith('_quote')},
    })
