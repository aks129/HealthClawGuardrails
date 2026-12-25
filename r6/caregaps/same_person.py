"""Whether several Patient rows are one person — pure comparison (no Flask/DB).

A second portal adds a second Patient row. The rows are one person only when
every one of them agrees on birth date, sex, last name and first given name.
Anything missing or different is a no: a wrong yes gives a person somebody
else's gaps, and a wrong no only asks them to say who they mean.

The answer is a bare yes or no. Which field differed, and every value, stays
here: nothing in this module logs, raises with or returns one.
"""

import unicodedata
from datetime import date
from itertools import combinations

from r6.safe_read import as_dict, as_list, string_field

#: More rows than this are not compared, and are not one person.
MAX_ROWS = 10

_SEXES = frozenset({"male", "female", "other"})
#: Which name is the current one, best first. A name whose `use` is none of
#: these (old, maiden, nickname, temp, anonymous) is never compared.
_CURRENT_USES = ("official", "usual", "")


def _plain(value):
    """Letters and digits only, without case or accents; "" if not text."""
    if not isinstance(value, str):
        return ""
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                   if c.isalnum())


def _current_name(patient):
    """(last, first, middle), or None when the row has no one current name."""
    names = [n for n in as_list(patient.get("name")) if isinstance(n, dict)]
    for use in _CURRENT_USES:
        found = set()
        for name in names:
            if (name.get("use") or "") == use:
                given = [_plain(g) for g in as_list(name.get("given"))]
                found.add((_plain(name.get("family")),
                           given[0] if given else "", "".join(given[1:])))
        if found:
            name = found.pop()
            return name if not found and name[0] and name[1] else None
    return None


def _identity(patient):
    """((birth date, sex, last, first), middle), or None if any is missing."""
    patient = as_dict(patient)
    born, sex = string_field(patient, "birthDate"), string_field(patient, "gender")
    name = _current_name(patient)
    try:
        # A year or a month alone is not a birth date two rows can agree on.
        date.fromisoformat(born)
    except ValueError:
        return None
    if len(born) != 10 or sex not in _SEXES or name is None:
        return None
    return (born, sex, *name[:2]), name[2]


def same_person(patients):
    """True when all of these Patient resources are certainly one person.

    Middle names may be absent or shortened, but must not conflict: twins can
    share a first given name and differ only there.
    """
    if not 1 < len(patients) <= MAX_ROWS:
        return False
    found = [_identity(p) for p in patients]
    if None in found:
        return False
    middles = [middle for _, middle in found if middle]
    return len({key for key, _ in found}) == 1 and all(
        a.startswith(b) or b.startswith(a)
        for a, b in combinations(middles, 2))
