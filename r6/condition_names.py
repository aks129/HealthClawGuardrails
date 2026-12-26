"""One row for a condition that a portal sends in two code systems (#1364).

A portal often sends a problem coded in ICD-10-CM and again in SNOMED CT, so
a list showed the same name twice. The visit brief (r6/brief/engine.py) and
the intake review (r6/sdc/populate.py) both join such rows here.
"""

from __future__ import annotations

from r6.safe_read import as_dict, as_list
from r6.terminology import ICD10, SNOMED, canonical_system


def _codes(concept) -> frozenset[str]:
    return frozenset(str(as_dict(c).get("code"))
                     for c in as_list(as_dict(concept).get("coding")))


def _status(record: dict) -> tuple[frozenset[str], frozenset[str]]:
    return (_codes(record.get("clinicalStatus")),
            _codes(record.get("verificationStatus")))


def _one(values):
    """The only value there is, or None when there are none or several."""
    values = set(values)
    return values.pop() if len(values) == 1 else None


def join_same_name(rows: list[tuple[str | None, list[dict]]]
                   ) -> list[tuple[str | None, list[dict]]]:
    """`rows` are (the name shown, the records behind it). Two become one
    when the name and both statuses are the same, letter for letter, and one
    is coded only in ICD-10-CM and the other only in SNOMED CT. The joined
    row keeps the place of the first and holds every record of both.

    When a third row has the same name, and those statuses on any of its
    records, none are joined: two codes of one system are two conditions, and
    we cannot tell which of them the other system's entry repeats. A row
    without a name is never joined, nor one whose records differ in status.
    `name` must be the server's own label, never a source's words.
    """
    alike: dict[tuple, list[int]] = {}
    system: dict[int, str | None] = {}
    mixed: set[int] = set()
    for n, (name, records) in enumerate(rows):
        statuses = {_status(r) for r in records}
        if len(statuses) > 1:
            mixed.add(n)
        system[n] = _one(
            canonical_system(as_dict(c).get("system")) for r in records
            for c in as_list(as_dict(r.get("code")).get("coding")))
        for status in statuses if name else ():
            alike.setdefault((name, status), []).append(n)
    out: list = list(rows)
    for same in alike.values():
        if (len(same) == 2 and not mixed.intersection(same)
                and {system[n] for n in same} == {ICD10, SNOMED}):
            first, second = same
            out[first] = (rows[first][0], rows[first][1] + rows[second][1])
            out[second] = None
    return [row for row in out if row is not None]
