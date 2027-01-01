"""Whether several Patient rows match as one person — pure (no Flask/DB).

A second portal adds a second Patient row. The rows count as one person only
when every one of them agrees on birth date, sex, last name and first given
name, and no middle names conflict. Two people who agree on all of that would
be read as one: nothing in a Patient row could tell them apart. Anything
missing or different is a no, because a wrong yes gives a person somebody
else's gaps and a wrong no only leaves the check undone.

The answer is a bare yes or no. Which field differed, and every value, stays
here: nothing in this module logs, raises with or returns one.
"""

import re
import unicodedata
from datetime import date
from itertools import combinations

from r6.safe_read import as_dict, as_list, string_field

#: What a client puts in `?include=` to say it shows the person that records
#: were read together, and the name of the brief's part that says it.
READ_TOGETHER = "read-together"

#: More rows than this are not compared, and are not one person.
MAX_ROWS = 10

_FULL_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SEXES = frozenset({"male", "female", "other"})
#: Which name is the current one, best first. A name whose `use` is none of
#: these (old, maiden, nickname, temp, anonymous) is never compared.
_CURRENT_USES = ("official", "usual", "")


def asks_to_read_together(args):
    """Whether the request's query names READ_TOGETHER in `include`.

    `include` is a list of names, comma-separated or repeated; one we do not
    know is ignored. A client that does not ask might not show the warning,
    so for it no rows are compared at all."""
    return READ_TOGETHER in {name.strip() for value in args.getlist("include")
                             for name in value.split(",")}


def _plain(value):
    """Letters and digits only, without case or accents; "" if not text.

    Only the accents of U+0300 to U+036F go. Other marks are part of the
    name: without its vowel signs Reema and Roma are one word in Hindi."""
    if not isinstance(value, str):
        return ""
    return "".join(
        c for c in unicodedata.normalize("NFKD", value.casefold())
        if c.isalnum() or (unicodedata.category(c) in ("Mn", "Mc")
                           and not "\u0300" <= c <= "\u036f"))


def _current_name(patient):
    """(last, first, middle names), or None when the row has no one current name."""
    names = [n for n in as_list(patient.get("name")) if isinstance(n, dict)]
    for use in _CURRENT_USES:
        found = set()
        for name in names:
            if (name.get("use") or "") == use:
                given = [_plain(g) for g in as_list(name.get("given"))]
                found.add((_plain(name.get("family")),
                           given[0] if given else "",
                           tuple(filter(None, given[1:]))))
        if found:
            name = found.pop()
            return name if not found and name[0] and name[1] else None
    return None


def _identity(patient):
    """((birth date, sex, last, first), middle names), or None if any is missing."""
    patient = as_dict(patient)
    born, sex = string_field(patient, "birthDate"), string_field(patient, "gender")
    name = _current_name(patient)
    # A year or a month alone is not a birth date two rows can agree on.
    if not _FULL_DATE.fullmatch(born) or sex not in _SEXES or name is None:
        return None
    try:
        date.fromisoformat(born)
    except ValueError:
        return None
    return (born, sex, *name[:2]), name[2]


def _agree(one, other):
    """Two middle names agree when equal, or when one is the other's initial.
    A longer shared start is not enough: "Ann" and "Anna" are two names."""
    return one == other or (
        1 in (len(one), len(other)) and one[0] == other[0])


def same_person(patients):
    """True when all of these Patient resources match on every compared field.

    Middle names may be absent, or an initial, but must not conflict: twins
    can share a first given name and differ only there.
    """
    if not 1 < len(patients) <= MAX_ROWS:
        return False
    found = [_identity(p) for p in patients]
    if None in found:
        return False
    return len({key for key, _ in found}) == 1 and all(
        _agree(one, other)
        for (_, a), (_, b) in combinations(found, 2)
        for one, other in zip(a, b))
