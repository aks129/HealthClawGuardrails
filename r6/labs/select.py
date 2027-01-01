"""Which of a person's stored results the labs check reads when there are
more than it interprets — pure selection (no Flask/DB).

Results used to be the 200 most recently IMPORTED. An import writes vitals
and labs in any order, so 1,000 vitals written after four older cholesterol
results left no cholesterol to answer with. Chosen per test, by test date.

Two bounds on the work: the choice is made from at most OBSERVATION_READ_CAP
of the person's rows, and at most RESULT_CAP are interpreted, redacted and
returned. The creatinine trend check reads every row read, not the choice: the
result a rise is measured from may not be among those kept.
"""

import re
from datetime import datetime, timezone

from r6.labs.interpret import LOINC_RANGES
from r6.safe_read import as_dict, codes

#: Most of one person's stored Observations one call chooses from, newest
#: import first. `Observation/$interpret` says when a chart holds more
#: (`summary.read_capped`). The visit brief reads to the same cap and does
#: not say so.
OBSERVATION_READ_CAP = 10_000
#: Most results one call interprets and returns.
RESULT_CAP = 200

#: One test under several LOINC codes counts once. Whole-blood creatinine is
#: here because the creatinine trend check must see that it exists to say why
#: it was not used (r6/labs/trend.py).
_SAME_TEST = {"18262-6": "13457-7", "17856-6": "4548-4",
              "38483-4": "2160-0"}
#: Charted but not scored: a blood pressure panel, or its two parts.
_BLOOD_PRESSURE = ("85354-9", "55284-4", "8480-6", "8462-4")
#: LDL with no method named. Neither scored nor charted: it only counts as a
#: screening, so it must not take the places of the LDL results that are.
_LDL = "2089-1"
#: LOINC code -> the test it is a result of.
TRACKED = {**{code: code for code in (*LOINC_RANGES, *_BLOOD_PRESSURE, _LDL)},
           **_SAME_TEST}
#: Newest results every tracked test keeps whatever else the chart holds.
PER_TEST = RESULT_CAP // len(set(TRACKED.values()))

_UNDATED = datetime.min.replace(tzinfo=timezone.utc)
_PARTIAL_DATE = re.compile(r"\d{4}(-\d{2})?")


def _tested_at(obs):
    """When the test was done, for ordering only: a partial date counts from
    its first day and a time with no offset as UTC. With no readable date the
    result sorts as the oldest."""
    obs = as_dict(obs)
    for raw in (obs.get("effectiveDateTime"), obs.get("effectiveInstant"),
                as_dict(obs.get("effectivePeriod")).get("start"),
                obs.get("issued")):
        if not isinstance(raw, str):
            continue
        if _PARTIAL_DATE.fullmatch(raw):
            raw = f"{raw}-01-01" if len(raw) == 4 else f"{raw}-01"
        try:
            when = datetime.fromisoformat(raw)
        except ValueError:
            continue
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    return _UNDATED


def _test_of(obs):
    """(test, tracked) for one result; untracked results group by code."""
    found = codes(as_dict(obs).get("code"))
    for code in found:
        if code in TRACKED:
            return TRACKED[code], True
    return (found[0] if found else None), False


def newest_by_test(observations):
    """At most RESULT_CAP results, newest test first.

    Each tracked test's newest PER_TEST results are kept first. What is left
    goes round every test in turn, tracked or not, newest first, so no one
    test can take the rest. Equal test dates keep the order given.
    """
    ordered = sorted(observations, key=_tested_at, reverse=True)
    seen, turns = {}, []
    for i, obs in enumerate(ordered):
        test, tracked = _test_of(obs)
        nth = seen.get(test, 0)
        seen[test] = nth + 1
        turns.append((not (tracked and nth < PER_TEST), nth, i))
    return [ordered[i] for i in sorted(i for *_, i in sorted(turns)[:RESULT_CAP])]
