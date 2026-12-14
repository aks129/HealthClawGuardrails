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
- /<id>/call-record takes the internal secret: the transcript and quotes,
  marked untrusted, meant for a page the person reads, never for a model.
  No such page or relay exists in this repository yet, so nothing here
  can show who holds the secret; the secret is the control until one
  does. It is not passed through apply_redaction, which redacts FHIR
  resources: a transcript is a call, not a record.

Refusals go through the kernel's bounded refusal audit with no tenant:
rows are capped per client. Both reads filter by the tenant on the
request. The webhook takes its tenant from the stored action, as the
sibling callback/<provider> route does.

The webhook's trust assumption: one signing secret serves every tenant,
so the signature proves the provider sent the body, not whose call it
was. The call was placed with {action_id, attempt_id, tenant_id} as
metadata, and the provider returns that inside the signed body. The
webhook finds the action by that id and its kind, requires the provider's
ref to equal the ref stored when the call was placed, and from then on
uses the row's tenant for every read and write. The tenant in the body is
only a cross-check: empty or different from the row's, the event is
refused with a fixed detail before anything is written.
"""
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import jsonify, request

from models import db
from r6.access import (Scope, audit, audit_unattributed_refusal,
                       require_grant)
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
#: A copy of the playbook module's types; #1258 folds it into one owner.
_COMMON_TYPES = {'reached': 'enum', 'business_confirmed': 'bool',
                 'callee_advised_urgent_care': 'bool', 'follow_up': 'enum'}

#: The disclosure monitor's flags. Only these keys, with boolean values,
#: are ever read back from a record.
FLAGS = ('disclosed_before_business_confirmed', 'disclosed_on_voicemail',
         'keypad_matches_disclosure')

#: Answer words: a quote states a boolean only with one of these.
_YES = frozenset({'yes', 'yeah', 'yep', 'yup', 'correct', 'absolutely',
                  'definitely'})
_NO = frozenset({'no', 'nope', 'nah'})
#: Negations. Never an answer ("don't know" says neither), but a turn that
#: has one cannot confirm a yes. "t" is what a contraction such as "can't"
#: leaves after normalizing.
_NEGATIONS = frozenset({'not', 'never', 'cannot', 't'})
#: Words that put an hour said on a 12-hour clock in its half of the day.
_AM = frozenset({'am', 'morning'})
_PM = frozenset({'pm', 'afternoon', 'evening', 'noon', 'tonight'})
_WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday',
             'saturday', 'sunday')


def _refuse(status, reason):
    """Audit a refused webhook with a fixed reason: no body, no ids from
    it, no tenant, since nothing in it has been trusted. Bounded per
    client, so a loop of forged posts cannot grow the audit table."""
    audit_unattributed_refusal(detail='voice webhook rejected: %s' % reason)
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
        return _refuse(401, 'bad signature')
    try:
        event = adapter.parse_event(raw)
    except ValueError:   # the protocol's malformed body; anything else is a bug
        return _refuse(400, 'malformed body')

    # One signing secret serves every tenant, so the signature says the
    # provider sent this, not for whom. A leaked secret therefore lets
    # anyone forge an event for any tenant whose action id and provider ref
    # they know; the id, ref and tenant checks below bind an honest event,
    # they do not stop a holder of the secret. Rotate it on any suspicion.
    # The tenant is the stored row's; the body's is only a cross-check, made
    # before anything is written on the row.
    action = (ProposedAction.query.filter_by(
        id=event.metadata_action_id, kind=KIND).first()
        if event.metadata_action_id else None)
    if action is None or not event.provider_ref:
        return _refuse(404, 'unbound')
    if event.metadata_tenant_id != action.tenant_id:
        return _refuse(404, 'tenant mismatch')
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
        return _refuse(404, 'unbound')
    if not event.terminal:
        return jsonify({'ok': True, 'note': 'non-terminal event ignored'}), 200

    # The record first: its unique action_id makes a repeat a no-op, and
    # the guarded transition makes the state move at most once.
    state, code = record_terminal_event(action, event, adapter.name)
    state = verdict_state(action.kind, state)
    moved = transition_action(
        action.id, from_states=('executing', 'unknown'), to_state=state,
        actor='voice:%s' % adapter.name,
        outcome_summary=(code if state == 'failed'
                         else json.dumps({'code': code})))
    if moved:
        return jsonify({'ok': True, 'advanced': True}), 200
    # The action had already left executing: a repeat, or reconcile got
    # there first. The record is kept; the state is not moved, and the
    # answer and the trail say so. A retry could not change that, so this
    # is not a 409.
    status = ProposedAction.query.filter_by(
        id=action.id, tenant_id=action.tenant_id).one().status
    add_audit_event('update', resource_type='ProposedAction',
                    resource_id=action.id, tenant_id=action.tenant_id,
                    agent_id='voice:%s' % adapter.name, outcome='failure',
                    detail='voice webhook not advanced; status=%s' % status)
    db.session.commit()
    return jsonify({'ok': True, 'advanced': False, 'status': status}), 200


def _tokens(text):
    return re.findall(r'[a-z]+|[0-9]+', str(text).lower())


def _norm(text):
    return ' %s ' % ' '.join(_tokens(text))


def _typed(kind, value, zone=None):
    """The value in its declared type, built here, or None. A datetime with
    an offset is read in `zone`, the contact's own, since that is the clock
    the callee spoke by; without a zone its own offset is kept. A naive
    datetime is taken as the callee's local time."""
    if kind == 'bool' and isinstance(value, bool):
        return value
    if kind == 'datetime' and isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is not None and zone is not None:
            parsed = parsed.astimezone(zone)
        return parsed
    return None


def _contact_zone(action):
    contact = action.payload.get('contact')
    name = contact.get('tz') if isinstance(contact, dict) else None
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else None
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _times(words):
    """(hour, minute or None) for every time a quote states in digits: a
    number followed by a two-digit minute, or by am or pm."""
    found, i = [], 0
    while i < len(words):
        word = words[i]
        after = words[i + 1] if i + 1 < len(words) else ''
        then = words[i + 2] if i + 2 < len(words) else ''
        if word.isdigit() and int(word) < 24:
            if len(after) == 2 and after.isdigit() and int(after) < 60:
                found.append((word, after))
                i += 2
                continue
            if after in ('am', 'pm') or (after in ('a', 'p') and then == 'm'):
                found.append((word, None))
        i += 1
    return found


def _bool_carried(value, quote, turn):
    """The quote says the value with an answer word (a yes for true, a no
    for false), and the turn it came from never says the other: no "no"
    and no negation beside a yes, no yes beside a no."""
    want, other = (_YES, _NO | _NEGATIONS) if value else (_NO, _YES)
    return bool(want & set(_tokens(quote))) and not other & set(_tokens(turn))


def _meridiem_ok(value, words):
    """An hour said on a 12-hour clock needs its half of the day said:
    am or morning before noon, pm, afternoon or evening after, and not
    the other."""
    joined = ' %s ' % ' '.join(words)
    said_am = bool(_AM & set(words)) or ' a m ' in joined
    said_pm = bool(_PM & set(words)) or ' p m ' in joined
    return said_pm and not said_am if value.hour >= 12 else (
        said_am and not said_pm)


def _datetime_carried(value, quote):
    """The quote states the value's time and day, each token used once:
    - the hour in digits. 13 and up, or a zero-padded hour with a leading
      0 (03), stands alone as a 24-hour form. 1 to 12 are 12-hour forms
      and need their half of the day said: am or morning before noon; pm,
      afternoon, evening or noon from noon on; and not the other half;
    - the minute: a two-digit number right after the hour must be the
      value's minute, and one is required unless the value is on the hour.
      On the hour, a quote that names another minute (3:30) is refused;
    - the day: the weekday, or the day of the month as a number other than
      the hour and minute tokens;
    - no other time: a quote that states two different times ("3 pm,
      actually 4 pm") states neither.
    A time said only in words carries nothing checkable. The month and
    year are not checked: a quote of "Tuesday" or "the 15th" confirms the
    value's own day, whatever month the provider put on it."""
    words = _tokens(quote)
    hour = value.hour
    unambiguous = ({str(hour)} if hour >= 13
                   else {'%02d' % hour} if hour < 10 else set())
    hours = unambiguous | {str(hour % 12 or 12)}
    for hour_word, minute_word in _times(words):
        if hour_word not in hours:
            return False   # another hour named, as in "3 pm, actually 4"
        if minute_word not in (None, '%02d' % value.minute):
            return False   # another minute, including 3:30 for 3:00
    for i, word in enumerate(words):
        if word not in hours or not (word in unambiguous
                                     or _meridiem_ok(value, words)):
            continue
        after = words[i + 1] if i + 1 < len(words) else ''
        said_minute = len(after) == 2 and after.isdigit() and int(after) < 60
        # Which minute was said is checked once, above, for every time in
        # the quote; here a minute is only required when the value has one.
        if value.minute and not said_minute:
            continue
        rest = words[:i] + words[i + (2 if said_minute else 1):]
        if _WEEKDAYS[value.weekday()] in rest or str(value.day) in rest:
            return True
    return False


def _carried(value, quote, turn):
    if isinstance(value, bool):
        return _bool_carried(value, quote, turn)
    return _datetime_carried(value, quote)


def _serialized(value):
    return value if isinstance(value, bool) else value.isoformat()


def _stored(record):
    """(extracted, turns, flags) from a record, or None when what is
    stored is not the shape the webhook writes. A read then fails closed."""
    try:
        extracted = json.loads(record.outcome_json)
        turns = json.loads(record.transcript_json)
        flags = json.loads(record.flags_json)
    except ValueError:
        return None
    if not (isinstance(extracted, dict) and isinstance(flags, dict)
            and isinstance(turns, list)
            and all(isinstance(t, list) and len(t) == 2
                    and all(isinstance(x, str) for x in t) for t in turns)):
        return None
    return extracted, turns, flags


def typed_outcome(action, extracted, turns):
    """(confirmed, unconfirmed, evaluation). Only the sealed outcome field
    names are considered. A field is confirmed when all of these hold:
    - its value has its declared type, and is rebuilt here, never echoed;
    - its quote is the callee's own words: a normalized, whole-word
      substring of a callee turn, so a quote of the agent's turn confirms
      nothing;
    - the quote carries the value: a yes or a no matching a boolean, with
      no opposite in that turn; a datetime's time and day, each token
      read once (see _datetime_carried, which states what it leaves out).
    Anything else is unconfirmed, which is the honest default. This checks
    that the callee said words that state the value, not that the callee
    was right or that the provider read the whole call correctly.

    `evaluation` says which case applies, so an empty result is never
    mistaken for "the callee said nothing": no_fields_declared (the plan
    asked for none), playbook_version_mismatch (the plan's playbook is not
    the one on this server, so no field is evaluated), or evaluated."""
    names = list(action.payload.get('outcome_fields') or ())
    if not names:
        return {}, [], 'no_fields_declared'
    playbook = action.payload.get('playbook') or {}
    loaded = load_all().get(playbook.get('id'))
    if loaded is None or loaded.version != playbook.get('version'):
        return {}, names, 'playbook_version_mismatch'
    types = dict(_COMMON_TYPES)
    types.update(loaded.outcome)
    callee = [_norm(text) for role, text in turns if role == 'callee']
    zone = _contact_zone(action)
    confirmed, unconfirmed = {}, []
    for name in names:
        value = _typed(types.get(name), extracted.get(name), zone)
        quote = extracted.get(name + '_quote')
        quote = _norm(quote) if isinstance(quote, str) else ''
        if value is not None and quote.strip() and any(
                quote in turn and _carried(value, quote, turn)
                for turn in callee):
            confirmed[name] = _serialized(value)
        else:
            unconfirmed.append(name)
    return confirmed, unconfirmed, 'evaluated'


def _unreadable(tenant, action, what):
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=action.id, outcome='failure',
          detail='%s read refused; reason=unreadable' % what)
    db.session.commit()
    return _error(422, 'The call record could not be read')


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
        # Deliberately unaudited, like the other tenant-token reads here: a
        # miss returns nothing, carries no PHI, and the id is not stored.
        return _error(404, 'No call record')
    stored = _stored(record)
    if stored is None:
        return _unreadable(tenant, action, 'call outcome')
    extracted, turns, stored_flags = stored
    confirmed, unconfirmed, evaluation = typed_outcome(
        action, extracted, turns)
    flags = {k: stored_flags[k] for k in FLAGS
             if isinstance(stored_flags.get(k), bool)}
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=action.id, agent_id=request.headers.get('X-Agent-Id'),
          detail='call outcome read')
    db.session.commit()
    return jsonify({'action_id': action.id, 'status': action.status,
                    'disposition': record.disposition,
                    'duration_s': record.duration_s,
                    'evaluation': evaluation,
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
        # Deliberately unaudited, like the other tenant-token reads here: a
        # miss returns nothing, carries no PHI, and the id is not stored.
        return _error(404, 'No call record')
    stored = _stored(record)
    if stored is None:
        return _unreadable(tenant, action, 'call record')
    extracted, turns, _flags = stored
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=action.id, agent_id='internal-secret',
          detail='call record read')
    db.session.commit()
    return jsonify({
        'action_id': action.id, 'disposition': record.disposition,
        'untrusted': True,
        'transcript': [{'role': role, 'text': text} for role, text in turns],
        'quotes': {k[:-len('_quote')]: v for k, v in extracted.items()
                   if k.endswith('_quote')},
    })
