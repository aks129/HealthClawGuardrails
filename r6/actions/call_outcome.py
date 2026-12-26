"""The outcome read of a delegated call.

GET /r6/actions/<id>/outcome takes a tenant-bound token, so the agent can
read it. A call's transcript is callee speech: untrusted input that may be
written to steer a model. The read carries the disposition, the typed fields
that are quoted (see typed_outcome for what that checks and what it does
not), the names of the fields that are not, whether the callee may have
advised urgent care (see _urgent_care_possible), and a fixed caveat. No string
the callee spoke. The words are served only by
r6/actions/call_transcript.py, which refuses this token; its docstring says
what that relies on the client for. No other module
under r6/ names the transcript's columns, and a test checks that
(test_only_these_modules_touch_the_call_text).
"""
import json
import re
import unicodedata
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

#: Sent with every answer, so a reader that sees only the JSON has it.
CAVEAT = (
    'Quoted means the callee said words that match the value. It is not '
    'confirmed: the words may answer another question or be corrected later '
    'in the call. A yes counts only when the whole turn holds the yes and '
    'nothing else but words from a short fixed list of plain words and '
    'other yes words such as "correct", with no question mark, no '
    'exclamation mark and no "no" or negation. A no counts only when the turn '
    'holds nothing but the no: "No, we are closed." is not read as a no. For '
    'a time, only the hour, the minute and the weekday or day of the month '
    'were compared; the week, month and year were not. A time without an '
    'offset is the local time of the office that was called. A field in '
    'not_quoted is unknown, not false: the call was not found to state it. '
    'possible_urgent_care_advice true means the provider marked this call as '
    'one where the callee advised urgent care, and that is not confirmed. '
    'False does not mean no such advice was given: see '
    'callee_advised_urgent_care in quoted or not_quoted. When '
    'possible_urgent_care_advice is true, or callee_advised_urgent_care is '
    'true in quoted, tell the person at once, so they can call the business '
    'now. '
    'Check with the business before acting on it.')

#: The one field a reader is told of when it is marked but not quoted.
URGENT_CARE = 'callee_advised_urgent_care'

#: Typeset characters read as their plain forms.
_TYPESET = str.maketrans({
    '\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"',
    '\u2013': '-', '\u2014': '-', '\u2026': '.', '\u00a0': ' ',
    '\u202f': ' '})
#: The only characters a text that states anything may hold. Another script,
#: an emoji or a symbol can turn an answer round, and none of them is read.
_READABLE = re.compile(r'''[A-Za-z0-9 \t\r\n.,;:!?'"()-]*''')
#: Answer words: a quote states a boolean only with one of these.
_YES = frozenset({'yes', 'yeah', 'yep', 'yup', 'correct', 'absolutely',
                  'definitely'})
_NO = frozenset({'no', 'nope', 'nah'})
#: Words for a half of the day.
_AM = frozenset({'am', 'morning', 'midnight'})
_PM = frozenset({'pm', 'afternoon', 'evening', 'noon'})
#: The only other words a turn that states a time may hold ("?" is not one,
#: so a question is refused where it is punctuated). A refusal, a
#: correction, a number in words, another day: each needs a word that is not
#: here, so none has to be listed. Never add a word that by itself could turn
#: a time down, as "work" in "I have work" or "appointment" does. That holds
#: for single words only: together, plain words can still hedge ("we'll
#: see"), a known limit.
_PLAIN = frozenset(
    'yes yeah yep yup sure ok okay great good fine perfect thanks thank '
    'please hi hello i we you it that then there s ll re m a an the and '
    'is are will be can do have see come by at on in for of o clock open '
    'free available opening slot works'.split())
#: All that may stand between an hour and its half: "3 in the afternoon",
#: "afternoon at 3", "3 o'clock in the morning".
_BETWEEN = frozenset({'in', 'the', 'at', 'on', 'o', 'clock'})
#: The hour a word names by itself. No other hour may stand beside it.
_NAMED_HOURS = {'noon': 12, 'midnight': 0}
_ORDINALS = frozenset({'st', 'nd', 'rd', 'th'})
_WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday',
             'saturday', 'sunday')
_MONTHS = ('january', 'february', 'march', 'april', 'may', 'june', 'july',
           'august', 'september', 'october', 'november', 'december')


def _words(text):
    """The text as lower-case words and numbers, with '|' for the end of a
    sentence (from '.', ':', ';' and line breaks), ',' for a lesser break
    (from ',', '(', ')', '"' and '-'), and '?' and '!' kept as themselves.
    None when it holds anything _READABLE does not: a character dropped
    here is one no check below can see. "p.m." and "p m" are the word
    pm."""
    text = text.translate(_TYPESET)
    if not _READABLE.fullmatch(text):
        return None
    text = re.sub(r'(?<![a-z])([ap])\.?\s*m(?![a-z])', r'\1m', text.lower())
    # A dot or colon inside a number (3.15, 3:15) is no break.
    found = re.findall(r'[a-z]+|[0-9]+|[,()"?;!\r\n-]|[.:](?![0-9])', text)
    return ['|' if w in '.:;\r\n' else ',' if w in ',()"-' else w
            for w in found]


def _norm(words):
    return ' %s ' % ' '.join(w for w in words or () if w.isalnum())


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


def _answered(words, want, plain):
    """Whether the words, a quote or a whole turn, answer with a word from
    `want`: they hold one, and nothing else but words from `plain`, other
    words from `want` (such as "correct", which is not plain), and the ','
    and '|' tokens _words makes of commas, brackets, quotation marks,
    dashes, full stops, colons, semicolons and line breaks. Every sentence
    is read, and a question mark or an exclamation mark anywhere refuses
    them."""
    return bool(want & set(words)) and all(
        w in plain or w in want or w in (',', '|') for w in words)


def _bool_carried(value, quote, turn):
    """The quote and the whole turn each answer with the value, as
    _answered reads an answer. A yes may stand with _PLAIN words: "Yes, we
    are open." answers; "Yes?", "Yes...?", "Yes!?", "Yes. Who is calling?",
    "Yes. Sorry, wrong number." and "Yes. This is the clinic." do not. A no
    or a negation ("not", "can't") is not a plain word, so none can stand
    beside a yes. A no may stand with no other word at all: "No." and "No,
    no." answer. Plain words can affirm together ("No, we can do that"), so
    a no beside them is refused, and so is a real no such as "No, we are
    closed"."""
    want, plain = (_YES, _PLAIN) if value else (_NO, frozenset())
    return bool(_answered(quote, want, plain)
                and _answered(turn, want, plain))


def _half(words, i):
    """The half of the day words[i] names, or None. A greeting ("good
    morning") names none, nor does the verb of "I am" and "am I"."""
    word = words[i]
    before = words[i - 1] if i else ''
    if before == 'good' or (word == 'am' and 'i' in (before, *words[i+1:i+2])
                            and not before.isdigit()):
        return None
    return 'am' if word in _AM else 'pm' if word in _PM else None


def _half_beside(words, first, last, weekday):
    """Whether a half of the day is said right beside the hour that fills
    words[first] to words[last]: after it, with nothing but _BETWEEN and the
    value's weekday in between and no comma ("3 on Tuesday afternoon"), or
    before it, with nothing but _BETWEEN and commas in between ("Tuesday
    afternoon, at 3"). A sentence end between them always refuses it: "We
    are open in the morning. Tuesday at 3", "Tuesday at 3. In the morning
    we ...", and so does a comma after the hour: "Tuesday at 3, in the
    morning". """
    i = last + 1
    while i < len(words) and words[i] in _BETWEEN | {weekday}:
        i += 1
    if i < len(words) and _half(words, i):
        return True
    i = first - 1
    while i >= 0 and words[i] in _BETWEEN | {','}:
        i -= 1
    return i >= 0 and bool(_half(words, i))


def _stated(value, words):
    """Which of 'hour' and 'day' the words state for this value, or None
    when they hold any number, half of the day or other word that neither the
    value nor _PLAIN accounts for. The value's month is a word for it only
    beside its day ("May 4", "4th of May"): "we may" is not. Every number must
    be one of:
    - the value's day: an ordinal (15th), or the number after its month;
    - its hour on a 12-hour clock (3), with the value's half of the day said
      right beside it for it to count as stated;
    - its hour on a 24-hour clock (15:00, 03:00), with the minute;
    - its minute: the two digits right after an hour. An hour said without
      one is on the hour, so 3 is not 3:15 and 3:30 is not 3:00."""
    half = 'pm' if value.hour >= 12 else 'am'
    weekday = _WEEKDAYS[value.weekday()]
    month = _MONTHS[value.month - 1]
    known = _PLAIN | _ORDINALS | _AM | _PM | {weekday, ',', '|', '!'}
    if (value.second or value.microsecond   # no one says the seconds
            or any(not (w.isdigit() or w in known or w == month and (
                ''.join(words[i+1:i+2]).isdigit()
                or words[max(i-1, 0):i] == ['of']))
                for i, w in enumerate(words))
            or {_half(words, i) for i in range(len(words))} - {half, None}
            or any(word in words and value.hour != hour
                   for word, hour in _NAMED_HOURS.items())):
        return None
    stated = {'day'} if weekday in words else set()
    i = 0
    while i < len(words):
        first = i
        word = words[i]
        before = words[i - 1] if i else ''
        after = words[i + 1] if i + 1 < len(words) else ''
        i += 1
        if not word.isdigit():
            continue
        if after in _ORDINALS or before == month:
            if word not in (str(value.day), '%02d' % value.day):
                return None
            stated.add('day')
            continue
        minute = after if len(after) == 2 and after.isdigit() else None
        if (minute or '00') != '%02d' % value.minute:
            return None
        if minute:
            i += 1
        if word == str(value.hour % 12 or 12):
            if _half_beside(words, first, i - 1, weekday):
                stated.add('hour')
        elif not minute or word != '%02d' % value.hour:
            return None
        else:
            stated.add('hour')
    return stated


def _datetime_carried(value, quote, turn):
    """The quote and the whole callee turn each state the value's hour and
    day, and neither holds a word or number that _stated cannot account for.
    So "3 pm, actually 4", "we can't do 3 pm" and "3 pm is gone" all leave
    the field not quoted, whichever part the extractor quoted. This fails
    closed: most turns that say more than the time do the same.

    What it does not catch: a correction or refusal in a later turn, and a
    question with no question mark. The week, month and year are not
    compared: "Tuesday at 3 pm" states that hour of any Tuesday, and "the
    15th" the 15th of any month. CAVEAT says so in the answer."""
    both = {'hour', 'day'}
    return _stated(value, quote) == both and _stated(value, turn) == both


def _carried(value, quote, turn):
    if isinstance(value, bool):
        return _bool_carried(value, quote, turn)
    return _datetime_carried(value, quote, turn)


def _serialized(value):
    return value if isinstance(value, bool) else value.isoformat()


def _stored(record):
    """(extracted, turns) from a record, or None when what is stored is not
    the shape the webhook writes. A read then fails closed."""
    try:
        extracted = json.loads(record.outcome_json)
        turns = json.loads(record.transcript_json)
    except ValueError:
        return None
    if not (isinstance(extracted, dict) and isinstance(turns, list)
            and all(isinstance(t, list) and len(t) == 2
                    and all(isinstance(x, str) for x in t) for t in turns)):
        return None
    return extracted, turns


def _spoken(words):
    """Whether a turn, as _words reads it, holds speech. Blank, "..." and "?"
    are silence or audio the provider could not make out. A turn that cannot
    be read may hold words, so it counts."""
    return words is None or bool(_norm(words).strip())


def _loose(texts):
    """The words of the texts, run together, in any script. Only to find
    whose words a quote is: no value is read from them."""
    joined = unicodedata.normalize('NFKC', ' '.join(texts)).casefold()
    return ' %s ' % ' '.join(re.findall(r'\w+', joined))


def _agent_was_answered(quote, turns):
    """Whether, after the agent said the quote's words, the next callee turn
    that holds speech is anything but a plain no ("No."). Each time the agent
    said them is looked at. "I cannot say." counts: a false alarm is the
    safer error. A callee who says no and corrects it in a later turn is
    missed, a known limit, and so is one who never spoke again."""
    said, waiting = [], False
    for role, text in turns:
        if role == 'agent':
            before = len(_loose(said))
            said.append(text)
            now = _loose(said)
            # Said in this turn, or ending in it.
            if quote in now and now.rfind(quote) + len(quote) > before:
                waiting = True
        elif role == 'callee' and waiting and _spoken(_words(text)):
            if not _answered(_words(text) or (), _NO, frozenset()):
                return True
            waiting = False
    return False


def _urgent_care_possible(action, extracted, turns, quoted):
    """Whether the provider marked advice to get urgent care that `quoted`
    does not hold. A missed "go to the emergency room" can hurt someone and a
    false alarm costs a phone call, so what cannot be checked counts:
    - words that do not read as a plain yes, as most real advice does not;
    - a turn or a quote with characters that are not read;
    - no quote, or one found in nobody's turn, since the provider may leave
      it out or reword it;
    - a playbook that has changed since, because this field is the engine's
      own and is the same in every version;
    - a quote of the agent's question or read-back ("So she should go to the
      emergency room?") that the callee answered with anything but a plain
      no (see _agent_was_answered).
    It does not count when the callee said nothing. Never carries the words,
    and holds for this field alone."""
    if (URGENT_CARE not in (action.payload.get('outcome_fields') or ())
            or extracted.get(URGENT_CARE) is not True
            or URGENT_CARE in quoted):
        return False
    callee = [text for role, text in turns if role == 'callee']
    if not any(_spoken(_words(text)) for text in callee):
        return False
    quote = extracted.get(URGENT_CARE + QUOTE_SUFFIX)
    quote = _loose([quote]) if isinstance(quote, str) else ''
    agent = _loose(text for role, text in turns if role == 'agent')
    return (not quote.strip() or quote in _loose(callee)
            or quote not in agent or _agent_was_answered(quote, turns))


def typed_outcome(action, extracted, turns):
    """(quoted, not_quoted, evaluation). Only the sealed outcome field
    names are considered. A field is quoted when all of these hold:
    - its value has its declared type, and is rebuilt here, never echoed;
    - its quote is the callee's own words: a run of whole words in a callee
      turn, so a quote of the agent's turn does not count;
    - neither holds a character that is not read (see _READABLE);
    - the quote carries the value: for a boolean, the quote and the whole
      turn answer with it, with no question or exclamation mark, and hold
      nothing else but answer words of that kind ("correct") and, for a
      yes, plain words (see _bool_carried); for a datetime, its time and
      day, with nothing else in the turn but plain words (see
      _datetime_carried).
    Enum fields (the engine's reached and follow_up) are never quoted: _typed
    builds no enum, so they are always in not_quoted.
    Anything else is not quoted, which is the honest default.

    Quoted is not confirmed. It says the callee spoke words that match the
    value, not that they spoke them about this field: "Yes, we are open"
    quotes a true callee_advised_urgent_care if the extractor put it there.
    Nothing here checks which question a "yes" answered, that the callee
    was right, or that the provider read the call correctly. This
    read does not carry the words, so its reader can check a quoted value
    only with the business. CAVEAT says so in the answer.

    `evaluation` says which case applies, so an empty result is never
    mistaken for "the callee said nothing": no_fields_declared (the plan
    asked for none), playbook_version_mismatch (the plan's playbook is not
    the one on this server, so no field is evaluated), no_callee_speech (the
    record holds no words of the callee's: no one answered, the provider sent
    none or only punctuation, or the tenant had disconnected),
    no_readable_callee_speech (the callee spoke, but no turn of theirs holds
    only characters that are read, see _READABLE: another language, or a
    name with an accent), no_values_extracted (no field could be compared
    with the call: none has a value _typed can build together with a quote
    that holds a word; an enum, a value of the wrong type, one that no zone
    can hold and a value with no quote all count as none), or evaluated."""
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
    said = [_words(text) for role, text in turns if role == 'callee']
    callee = [words for words in said if _spoken(words)]
    if not callee:
        return {}, names, 'no_callee_speech'
    callee = [words for words in callee if words is not None]
    if not callee:
        return {}, names, 'no_readable_callee_speech'
    zone = _contact_zone(action)
    # The fields that can be compared with the call: a value built here and
    # a quote that holds a word. Nothing else is compared.
    checkable = {}
    for name in names:
        value = _typed(types.get(name), extracted.get(name), zone)
        quote = extracted.get(name + QUOTE_SUFFIX)
        quote = _words(quote) if isinstance(quote, str) else None
        if value is not None and _norm(quote).strip():
            checkable[name] = (value, quote)
    if not checkable:
        return {}, names, 'no_values_extracted'
    quoted, not_quoted = {}, []
    for name in names:
        value, quote = checkable.get(name, (None, None))
        if value is not None and any(
                _norm(quote) in _norm(turn) and _carried(value, quote, turn)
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
              agent_id=request.headers.get('X-Agent-Id'), outcome='failure',
              detail='call outcome read refused; reason=unreadable')
        db.session.commit()
        return _error(422, 'The call record could not be read')
    extracted, turns = stored
    quoted, not_quoted, evaluation = typed_outcome(action, extracted, turns)
    audit(tenant=tenant, event_type='read', resource_type='ProposedAction',
          resource_id=action.id, agent_id=request.headers.get('X-Agent-Id'),
          detail='call outcome read')
    db.session.commit()
    return jsonify({'action_id': action.id, 'status': action.status,
                    'disposition': record.disposition,
                    'duration_s': record.duration_s,
                    'evaluation': evaluation,
                    'quoted': quoted, 'not_quoted': not_quoted,
                    'possible_urgent_care_advice': _urgent_care_possible(
                        action, extracted, turns, quoted),
                    'caveat': CAVEAT})
