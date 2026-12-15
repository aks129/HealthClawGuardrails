"""The outcome read of a delegated call.

GET /r6/actions/<id>/outcome takes a tenant-bound token, so the agent can
read it. A call's transcript is callee speech: untrusted input that may be
written to steer a model. The read carries the disposition, the typed fields
that are quoted (see typed_outcome for what that checks and what it does
not), the names of the fields that are not, and the flags. No string the
callee spoke. The transcript itself is served nowhere.
"""
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import jsonify, request

from models import db
from r6.access import Scope, audit, require_grant
from r6.actions.call_records import CallRecord
from r6.actions.call_routes import KIND
from r6.actions.models import ProposedAction
from r6.actions.playbooks import QUOTE_SUFFIX, load_all, outcome_schema
from r6.actions.routes import _error, _tenant_or_none, actions_blueprint

#: The disclosure monitor's flags. Only these keys, with boolean values,
#: are ever read back from a record.
FLAGS = ('disclosed_before_business_confirmed', 'disclosed_on_voicemail',
         'keypad_matches_disclosure')

#: Answer words: a quote states a boolean only with one of these.
_YES = frozenset({'yes', 'yeah', 'yep', 'yup', 'correct', 'absolutely',
                  'definitely'})
_NO = frozenset({'no', 'nope', 'nah'})
#: "no problem", "no idea", "no worries": that "no" answers nothing.
_NOT_A_NO = frozenset({'problem', 'idea', 'worries'})
#: Negations. Never an answer ("don't know" says neither), but a turn that
#: has one cannot carry a yes. "t" is what a contraction such as "can't"
#: leaves after normalizing.
_NEGATIONS = frozenset({'not', 'never', 'cannot', 't'})
#: Words that put an hour said on a 12-hour clock in its half of the day.
_AM = frozenset({'am', 'morning', 'midnight'})
_PM = frozenset({'pm', 'afternoon', 'evening', 'noon', 'tonight'})
#: The hour a word names by itself. No other hour may stand beside it.
_NAMED_HOURS = {'noon': 12, 'midnight': 0}
_ORDINALS = frozenset({'st', 'nd', 'rd', 'th'})
#: Numbers said in words. None is read, so any of them is unaccounted for.
_NUMBER_WORDS = frozenset(
    'zero one two three four five six seven eight nine ten eleven twelve '
    'thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty '
    'thirty forty fifty first second third fourth fifth sixth seventh '
    'eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth '
    'sixteenth seventeenth eighteenth nineteenth twentieth thirtieth '
    'half quarter'.split())
_WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday',
             'saturday', 'sunday')
_MONTHS = ('january', 'february', 'march', 'april', 'may', 'june', 'july',
           'august', 'september', 'october', 'november', 'december')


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
            if parsed.tzinfo is not None and zone is not None:
                parsed = parsed.astimezone(zone)
        except (ValueError, OverflowError):   # overflow: year 1 or 9999
            return None
        return parsed
    return None


def _contact_zone(action):
    contact = action.payload.get('contact')
    name = contact.get('tz') if isinstance(contact, dict) else None
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else None
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _answers(text):
    """The words of a text that can answer, without the "no" of a "no
    problem", "no idea" or "no worries"."""
    words = _tokens(text)
    return {word for word, after in zip(words, words[1:] + [''])
            if not (word == 'no' and after in _NOT_A_NO)}


def _bool_carried(value, quote, turn):
    """The quote says the value with an answer word (a yes for true, a no
    for false), it is an answer in the turn too, and the turn never says the
    other: no "no" and no negation beside a yes, no yes beside a no."""
    want, other = (_YES, _NO | _NEGATIONS) if value else (_NO, _YES)
    return bool(want & _answers(quote) and want & _answers(turn)
                and not other & set(_tokens(turn)))


def _halves(words):
    """The halves of the day the words name. The "am" of "I am" is a verb."""
    found = set()
    for i, word in enumerate(words):
        before = words[i - 1] if i else ''
        if word in _AM and not (word == 'am' and before == 'i'):
            found.add('am')
        elif word in _PM:
            found.add('pm')
        elif word == 'm' and before in ('a', 'p'):
            found.add(before + 'm')
    return found


def _stated(value, words):
    """Which of 'hour' and 'day' the words state for this value, or None
    when they hold any number, half of the day or weekday it does not
    account for. Every number must be one of:
    - the value's day: an ordinal (15th), or the number after its month;
    - its hour on a 12-hour clock (3), with the value's half of the day said
      somewhere in the words for it to count as stated;
    - its hour on a 24-hour clock (15:00, 03:00), with the minute;
    - its minute: the two digits right after an hour. An hour said without
      one is on the hour, so 3 is not 3:15 and 3:30 is not 3:00."""
    half = 'pm' if value.hour >= 12 else 'am'
    halves = _halves(words)
    if (halves - {half} or _NUMBER_WORDS & set(words)
            or any(word in words and value.hour != hour
                   for word, hour in _NAMED_HOURS.items())
            or (set(_WEEKDAYS) - {_WEEKDAYS[value.weekday()]}) & set(words)):
        return None
    stated = {'day'} if _WEEKDAYS[value.weekday()] in words else set()
    i = 0
    while i < len(words):
        word = words[i]
        before = words[i - 1] if i else ''
        after = words[i + 1] if i + 1 < len(words) else ''
        i += 1
        if not word.isdigit():
            continue
        if after in _ORDINALS or before == _MONTHS[value.month - 1]:
            if int(word) != value.day:
                return None
            stated.add('day')
            continue
        minute = after if len(after) == 2 and after.isdigit() else None
        if int(minute or 0) != value.minute:
            return None
        if minute:
            i += 1
        if word == str(value.hour % 12 or 12):
            stated |= {'hour'} if halves else set()
        elif not minute or word != '%02d' % value.hour:
            return None
        else:
            stated.add('hour')
    return stated


def _datetime_carried(value, quote, turn):
    """The quote and the whole callee turn each state the value's hour and
    day, and neither holds a number, half of the day or weekday the value
    does not account for (see _stated). So a correction in the turn, such as
    "3 pm, actually 4" or "9 pm, sorry, 9 am", leaves the field not quoted,
    whichever half the extractor quoted. This fails closed: an unrelated
    number, or "Good morning" beside an afternoon time, does the same.

    What it does not catch: a correction with no number, half of the day or
    weekday in it ("no, tomorrow"), and the month and year, which are not
    checked. A number that happens to be the value's hour reads as the hour,
    whatever it counts."""
    both = {'hour', 'day'}
    return (_stated(value, _tokens(quote)) == both
            and _stated(value, _tokens(turn)) == both)


def _carried(value, quote, turn):
    if isinstance(value, bool):
        return _bool_carried(value, quote, turn)
    return _datetime_carried(value, quote, turn)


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
    """(quoted, not_quoted, evaluation). Only the sealed outcome field
    names are considered. A field is quoted when all of these hold:
    - its value has its declared type, and is rebuilt here, never echoed;
    - its quote is the callee's own words: a normalized, whole-word
      substring of a callee turn, so a quote of the agent's turn does not
      count;
    - the quote carries the value: a yes or a no matching a boolean, with
      no opposite in that turn; a datetime's time and day, with nothing in
      the turn that names another (see _datetime_carried).
    Anything else is not quoted, which is the honest default.

    Quoted is not confirmed. It says the callee spoke words that state the
    value, not that they spoke them about this field: "Yes, we are open
    today" quotes a true callee_advised_urgent_care if the extractor put it
    there. Nothing here checks which question a "yes" answered, that the
    callee was right, or that the provider read the call correctly. Do not
    act on a quoted value without a person reading the call.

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
    # Every field's type from the one owner, the playbook's and the
    # engine's alike. Enum fields are never quoted (_typed has no enum).
    types = {f['name']: f['type'] for f in outcome_schema(loaded)['fields']
             if not f['name'].endswith(QUOTE_SUFFIX)}
    callee = [_norm(text) for role, text in turns if role == 'callee']
    zone = _contact_zone(action)
    quoted, not_quoted = {}, []
    for name in names:
        value = _typed(types.get(name), extracted.get(name), zone)
        quote = extracted.get(name + QUOTE_SUFFIX)
        quote = _norm(quote) if isinstance(quote, str) else ''
        if value is not None and quote.strip() and any(
                quote in turn and _carried(value, quote, turn)
                for turn in callee):
            quoted[name] = _serialized(value)
        else:
            not_quoted.append(name)
    return quoted, not_quoted, 'evaluated'


def _action_and_record(tenant, action_id):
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
    action, record = _action_and_record(tenant, action_id)
    if record is None:
        # Deliberately unaudited, like the other tenant-token reads here: a
        # miss writes no row and its body names nothing stored
        # (test_a_miss_is_unaudited_and_names_nothing).
        return _error(404, 'No call record')
    stored = _stored(record)
    if stored is None:
        audit(tenant=tenant, event_type='read',
              resource_type='ProposedAction', resource_id=action.id,
              outcome='failure',
              detail='call outcome read refused; reason=unreadable')
        db.session.commit()
        return _error(422, 'The call record could not be read')
    extracted, turns, stored_flags = stored
    quoted, not_quoted, evaluation = typed_outcome(action, extracted, turns)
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
                    'quoted': quoted, 'not_quoted': not_quoted,
                    'flags': flags})
