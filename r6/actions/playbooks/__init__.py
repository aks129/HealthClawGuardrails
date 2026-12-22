"""Call playbooks: reviewed data files that say what a delegated call may ask,
which facts it may share, and what it may agree to.

A playbook is strict JSON in this directory, one file per playbook, named by
its id. It is data, never code: change control is code review, and nothing
authors or extends a playbook at runtime. The schema is closed at every
level, so an unknown key is a refusal rather than an ignored extra. That is
what keeps the words of the opening line, the call rules and the voicemail
text out of reach of any one playbook: there is no key that could carry
them. One key, "identifies", chooses between the two fixed openings.

Every slot is a disclosure. If a value reaches the voice agent, it is a
declared slot and the approval card lists it.
"""
from __future__ import annotations

import json
import re
import string
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

PLAYBOOK_DIR = Path(__file__).resolve().parent
#: A playbook is a short file. A larger one is refused on its size, before
#: a byte of it is read.
MAX_FILE_BYTES = 64 * 1024

SLOT_TYPES = ('enum', 'date', 'time_windows', 'rx_number', 'person_name',
              'phone', 'member_id', 'payer_name')
SOURCES = ('profile', 'record', 'stated')
#: Only these types may come from what the assistant says the person said.
STATED_TYPES = ('enum', 'date', 'time_windows', 'rx_number')
#: Identity types: only the person's own attestation (`profile`) fills them.
IDENTITY_TYPES = ('person_name', 'phone', 'member_id', 'payer_name')
#: Words that mark a slot as an identity fact, whatever its type: a birth
#: date, a name, a chart or account number, an insurance identifier.
#: Matched against every word of the slot's name and label, so `dob`,
#: `birth_date` and a "Date of birth" label are caught alike. A slot that
#: matches may take only `profile`: never the record, never the assistant.
IDENTITY_WORDS = frozenset((
    'birth', 'birthday', 'birthdate', 'born', 'dob', 'legal', 'name',
    'member', 'subscriber', 'payer', 'insurer', 'insurance', 'policy',
    'group', 'ssn', 'social', 'mrn', 'chart', 'medicare', 'medicaid',
    'account'))
#: Fragments matched inside the run-together letters of a name or label,
#: so a compound spelling (`dateofbirth`, `bday`, `patientname`) is caught
#: as well as the separate words.
IDENTITY_FRAGMENTS = ('birth', 'bday', 'dob', 'name', 'mrn', 'ssn',
                      'medicare', 'medicaid', 'member', 'subscriber',
                      'insur', 'payer', 'policy', 'account')
#: Facts every person-identified call carries, whatever the playbook. Not
#: slots, and no playbook may declare one.
PREAMBLE_FACTS = ('preferred_name', 'callback_phone')
#: Who a call says is calling. 'person' (the default) names the person and
#: gives their callback number from PREAMBLE_FACTS. 'service' names the
#: operator's service and gives its calling line instead; it names no one
#: else and gives none of the person's details. Such a playbook may hold
#: only enum slots the assistant states (a choice from the playbook's own
#: list) and no commitments.
IDENTIFIES = ('person', 'service')
CALLEE_KINDS = ('clinic', 'dentist', 'pharmacy', 'other')
OUTCOME_TYPES = ('enum', 'datetime', 'bool')
#: Outcome fields the engine appends to every call: name -> (type, enum
#: values). Kept in this order after the playbook's own fields.
COMMON_OUTCOME = MappingProxyType({
    'reached': ('enum', ('human', 'voicemail', 'ivr', 'none')),
    'business_confirmed': ('bool', ()),
    'callee_advised_urgent_care': ('bool', ()),
    'follow_up': ('enum', ('none', 'person_to_call', 'office_will_call',
                           'unknown')),
})
COMMON_OUTCOME_FIELDS = tuple(COMMON_OUTCOME)
#: Each outcome field `f` has a sibling `f_quote` for the callee's words.
QUOTE_SUFFIX = '_quote'

_ID = re.compile(r'[a-z][a-z0-9-]{1,39}')
_NAME = re.compile(r'[a-z][a-z0-9_]{0,31}')
# Spoken or shown text: one line, no braces, no control characters.
_TEXT = re.compile(r"[A-Za-z0-9 .,;:'?()/&-]+")


class PlaybookError(ValueError):
    """A playbook file that does not meet the schema. Never loaded."""


@dataclass(frozen=True)
class Choice:
    say: str   # spoken to the callee, addressing them ("your opening hours")
    show: str  # shown on the approval card ("Opening hours")


@dataclass(frozen=True)
class Slot:
    name: str
    type: str
    sources: tuple[str, ...]
    label: str
    required: bool
    choices: Mapping[str, Choice]  # enum value -> its fixed phrases


@dataclass(frozen=True)
class Commitment:
    id: str
    label: str
    rule: str


@dataclass(frozen=True)
class Playbook:
    id: str
    version: int
    title: str
    callee_kinds: tuple[str, ...]
    slots: Mapping[str, Slot]
    require_any: tuple[tuple[str, ...], ...]
    commitments: tuple[Commitment, ...]
    request_template: str
    outcome: Mapping[str, str]  # field -> type, in declared order
    outcome_values: Mapping[str, tuple[str, ...]]  # enum field -> values
    identifies: str = 'person'


def _fail(where, why):
    raise PlaybookError('%s: %s' % (where, why))


def _keys(obj, where, required, optional=()):
    if not isinstance(obj, dict):
        _fail(where, 'must be an object')
    unknown = set(obj) - set(required) - set(optional)
    if unknown:
        _fail(where, 'unknown key(s) %s' % ','.join(sorted(unknown)))
    missing = set(required) - set(obj)
    if missing:
        _fail(where, 'missing key(s) %s' % ','.join(sorted(missing)))


def _text(value, where, limit):
    if not isinstance(value, str) or not _TEXT.fullmatch(value) \
            or len(value) > limit:
        _fail(where, 'must be one line of plain text, at most %d' % limit)
    return value


def _name(value, where):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        _fail(where, 'must match %s' % _NAME.pattern)
    return value


def _subset(value, allowed, where, least=1):
    """A list of distinct strings, all in `allowed`, at least `least`."""
    if (not isinstance(value, list) or len(value) < least
            or not all(isinstance(v, str) and v in allowed for v in value)
            or len(set(value)) != len(value)):
        _fail(where, 'must be %d or more distinct of %s'
              % (least, ','.join(allowed)))
    return tuple(value)


def placeholders(template, where='request_template'):
    """The slot names a template uses. Only bare `{name}` fields are
    allowed: no attribute or index access, conversion or format spec, and
    no escaped braces, which would render as a literal brace."""
    if not isinstance(template, str) or len(template) > 200:
        _fail(where, 'must be a string of at most 200 characters')
    names = []
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        _fail(where, str(exc))
    for literal, field, spec, conversion in parsed:
        # The text between placeholders; an escaped `{{` arrives as `{`.
        if literal and not _TEXT.fullmatch(literal):
            _fail(where, 'text outside placeholders must be one line of '
                  'plain text, with no braces')
        if field is None:
            continue
        if spec or conversion or not _NAME.fullmatch(field):
            _fail(where, 'placeholder {%s} is not a bare slot name' % field)
        names.append(field)
    return names


def _is_identity(name, label):
    text = ('%s %s' % (name, label)).lower()
    if set(re.split(r'[^a-z]+', text)) & IDENTITY_WORDS:
        return True
    compounds = (re.sub(r'[^a-z]', '', name.lower()),
                 re.sub(r'[^a-z]', '', label.lower()))
    return any(f in c for f in IDENTITY_FRAGMENTS for c in compounds)


def _slot(name, raw):
    where = 'slots.%s' % name
    _name(name, where)
    if name in PREAMBLE_FACTS:
        _fail(where, 'shadows a fact a person-identified call already '
              'carries')
    _keys(raw, where, ('type', 'sources', 'label', 'required'), ('choices',))
    kind = raw['type']
    if kind not in SLOT_TYPES:
        _fail(where, 'type must be one of %s' % ','.join(SLOT_TYPES))
    sources = _subset(raw['sources'], SOURCES, where + '.sources')
    label = _text(raw['label'], where, 40)
    if (kind in IDENTITY_TYPES or _is_identity(name, label)) \
            and sources != ('profile',):
        _fail(where, 'an identity fact comes only from the profile')
    if 'stated' in sources and kind not in STATED_TYPES:
        _fail(where, 'a %s cannot come from the assistant' % kind)
    if not isinstance(raw['required'], bool):
        _fail(where, 'required must be true or false')
    choices = {}
    if kind == 'enum':
        raw_choices = raw.get('choices')
        if not isinstance(raw_choices, dict) or not raw_choices:
            _fail(where, 'an enum needs choices')
        for value, phrases in raw_choices.items():
            at = '%s.choices.%s' % (where, _name(value, where + '.choices'))
            _keys(phrases, at, ('say', 'show'))
            choices[value] = Choice(_text(phrases['say'], at, 80),
                                    _text(phrases['show'], at, 80))
    elif 'choices' in raw:
        _fail(where, 'only an enum has choices')
    return Slot(name, kind, sources, label, raw['required'],
                MappingProxyType(choices))


def _outcome(raw):
    if not isinstance(raw, dict):
        _fail('outcome', 'must be an object')
    fields, values_of = {}, {}
    for name, spec in raw.items():
        where = 'outcome.%s' % name
        _name(name, where)
        if name in COMMON_OUTCOME_FIELDS:
            _fail(where, 'is added by the engine to every call')
        if name.endswith(QUOTE_SUFFIX):
            _fail(where, 'the %s suffix is kept for the callee\'s words'
                  % QUOTE_SUFFIX)
        _keys(spec, where, ('type',), ('values',))
        if spec['type'] not in OUTCOME_TYPES:
            _fail(where, 'type must be one of %s' % ','.join(OUTCOME_TYPES))
        if (spec['type'] == 'enum') != ('values' in spec):
            _fail(where, 'values are required for an enum, and only for one')
        if 'values' in spec:
            values = spec['values']
            if not isinstance(values, list) or not values:
                _fail(where, 'values must be a non-empty list')
            for value in values:
                _name(value, where + '.values')
            values_of[name] = tuple(values)
        fields[name] = spec['type']
    return MappingProxyType(fields), MappingProxyType(values_of)


def outcome_schema(playbook):
    """The extraction schema a call plan seals: every outcome field, the
    playbook's then the engine's, with its type and any enum values, each
    followed by `<field>_quote`, a string for the callee's exact words. The
    one owner of the outcome field list: the plan's `outcome_fields` and
    the script's are both read from it."""
    typed = [(name, kind, playbook.outcome_values.get(name, ()))
             for name, kind in playbook.outcome.items()]
    typed += [(name, kind, values)
              for name, (kind, values) in COMMON_OUTCOME.items()]
    fields = []
    for name, kind, values in typed:
        field = {'name': name, 'type': kind}
        if kind == 'enum':
            field['values'] = list(values)
        fields += [field, {'name': name + QUOTE_SUFFIX, 'type': 'string'}]
    return {'fields': fields}


def outcome_field_names(schema):
    """The outcome field names in a schema, without their quote siblings."""
    return [f['name'] for f in schema['fields']
            if not f['name'].endswith(QUOTE_SUFFIX)]


def parse_playbook(raw, expected_id):
    """Validate one decoded playbook against the closed schema."""
    _keys(raw, expected_id, ('id', 'version', 'title', 'callee_kinds',
                             'slots', 'commitments', 'request_template',
                             'outcome'), ('require_any', 'identifies'))
    if not isinstance(raw['id'], str) or not _ID.fullmatch(raw['id']):
        _fail('id', 'must match %s' % _ID.pattern)
    if raw['id'] != expected_id:
        _fail('id', 'must equal the file name')
    version = raw['version']
    if type(version) is not int or version < 1:
        _fail('version', 'must be a positive integer')
    kinds = _subset(raw['callee_kinds'], CALLEE_KINDS, 'callee_kinds')
    if not isinstance(raw['slots'], dict):
        _fail('slots', 'must be an object')
    slots = {n: _slot(n, s) for n, s in raw['slots'].items()}
    groups = raw.get('require_any', [])
    if not isinstance(groups, list):
        _fail('require_any', 'must be a list')
    groups = [_subset(g, tuple(slots), 'require_any', least=2)
              for g in groups]
    commitments = []
    if not isinstance(raw['commitments'], list):
        _fail('commitments', 'must be a list')
    for i, c in enumerate(raw['commitments']):
        where = 'commitments.%d' % i
        _keys(c, where, ('id', 'label', 'rule'))
        commitments.append(Commitment(_name(c['id'], where),
                                      _text(c['label'], where, 60),
                                      _text(c['rule'], where, 200)))
    identifies = raw.get('identifies', 'person')
    if identifies not in IDENTIFIES:
        _fail('identifies', 'must be one of %s' % ','.join(IDENTIFIES))
    if identifies == 'service':
        # None of the person's details: no profile or record value, no
        # stated value of its own, and nothing agreed in their name.
        for slot in slots.values():
            if slot.type != 'enum' or slot.sources != ('stated',):
                _fail('slots.%s' % slot.name, 'a service-identified call '
                      'takes only enum slots the assistant states')
        if commitments:
            _fail('commitments', 'a service-identified call agrees to '
                  'nothing')
    template = raw['request_template']
    for name in placeholders(template):
        # A placeholder must always have a value to fill it.
        if name not in slots or not slots[name].required:
            _fail('request_template',
                  '{%s} is not a declared, required slot' % name)
    return Playbook(raw['id'], version, _text(raw['title'], 'title', 80),
                    kinds, MappingProxyType(slots), tuple(groups),
                    tuple(commitments), template, *_outcome(raw['outcome']),
                    identifies=identifies)


def _no_duplicates(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise PlaybookError('duplicate key %s' % key)
        seen[key] = value
    return seen


def _no_constants(token):
    raise PlaybookError('%s is not JSON' % token)


def load_playbook(path):
    """Read and validate one playbook file. Raises PlaybookError, and only
    PlaybookError, for any file that is not a valid playbook."""
    path = Path(path)
    where = path.name
    if path.suffix != '.json' or path.is_symlink() or not path.is_file():
        _fail(where, 'must be a regular .json file, not a link')
    try:
        # The size is checked before anything is read.
        if path.stat().st_size > MAX_FILE_BYTES:
            _fail(where, 'larger than %d bytes' % MAX_FILE_BYTES)
        data = path.read_bytes()
    except OSError as exc:
        _fail(where, 'unreadable (%s)' % type(exc).__name__)
    if len(data) > MAX_FILE_BYTES:  # grew between the stat and the read
        _fail(where, 'larger than %d bytes' % MAX_FILE_BYTES)
    try:
        raw = json.loads(data.decode('utf-8'),
                         object_pairs_hook=_no_duplicates,
                         parse_constant=_no_constants)
    except PlaybookError:
        raise
    # Bad UTF-8, bad JSON and an integer past the digit limit are all
    # ValueError; nesting too deep to parse is RecursionError.
    except (ValueError, RecursionError) as exc:
        _fail(where, 'not strict JSON (%s)' % type(exc).__name__)
    return parse_playbook(raw, path.stem)


def load_all(directory=PLAYBOOK_DIR):
    """Every playbook in `directory`, by id. One bad file fails them all."""
    return {p.stem: load_playbook(p)
            for p in sorted(Path(directory).glob('*.json'))}
