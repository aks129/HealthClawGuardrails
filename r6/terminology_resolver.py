"""Runtime resolution for codes the static label table does not carry.

Why this exists
---------------
``r6/terminology.py`` was deliberately a plain dict — "not a terminology
service, not a network call, not a cache" — because a dict cannot time out and
cannot fail in production. That reasoning still holds for the read path, and
nothing here changes it: the dict is still consulted first and still answers
without touching the network.

What changed is evidence. Measured against a live MEDENT import on 2026-08-04
(tenant with 52 Conditions, 26 distinct codes): **1 of 15 distinct ICD-10-CM
codes and 0 of 11 SNOMED codes had a label**. The one hit was E78.5, and it
produced the agent's entire answer — it reported "High Cholesterol" as the
patient's key health focus because that was the only row the table could
translate. A hand-curated table of 121 labels cannot cover a real EHR export,
and the honest "a record is here I could not read" fallback, applied to 25 of
26 conditions, is not a product.

So the miss path — and only the miss path — now consults the public
terminology services ``r6/curatr.py`` already talks to. RxNorm is the one
exception: it goes to ``r6/rxnav.py``, which sends only a well-formed code
and names only an Active concept, by rule.

Three properties this must never lose
-------------------------------------
1. **It cannot break a read.** Every failure mode — disabled, over budget,
   unknown system, timeout, malformed response, unexpected exception —
   returns ``None``, which is exactly what the static table returned before.
   The caller's existing "unreadable record" path handles it.

2. **It cannot make a read slow.** A cold cache with 26 unknown codes and a
   5s timeout each would add minutes to a chat message. Work is capped per
   request (``PER_REQUEST_MAX_LOOKUPS``) and by wall clock
   (``PER_REQUEST_BUDGET_SECONDS``); past either, misses stay misses and are
   resolved on a later request. A partially-labelled answer now beats a
   complete one after a timeout. The clock is read before each request, so
   the ceiling is the budget plus one timeout (about 5s). The intake
   review is the one exception (``settle_names``): 4s plus one timeout, for
   the page and again for the submit. Reading the stored names, at most
   once in 30 seconds in a process, is outside these limits.

3. **It cannot leak PHI.** Only ``(system, code)`` is sent. No tenant, no
   patient, no agent id, no free text. A code's meaning is a property of the
   code, not of the patient — the same argument that justifies the static
   table.

The privacy cost, stated plainly
--------------------------------
This is a disclosure, just a narrow one. Querying NLM or tx.fhir.org reveals
which clinical codes exist somewhere in this deployment — not whose they are,
but the set is clinical information that previously never left the box. It is
therefore **opt-in**: with ``TERMINOLOGY_LOOKUP_ENABLED`` unset, this module
does nothing at all and behaviour is byte-identical to before. Deployments
that cannot accept that disclosure should point ``r6/curatr.py`` at a
self-hosted terminology server instead of enabling this against public ones.

Names are remembered in memory and in the database
--------------------------------------------------
Memory first. It alone was not enough: a deploy emptied it and each web
worker filled its own, so with the budget above one page named different
conditions on two loads (#1364). ``r6/terminology_labels.py`` keeps the names
in a table with no tenant, patient or date in it. A read never writes there:
a write on the caller's session that rolled back would discard the caller's
work, the exact defect shape of #202. A background thread writes, on its own
connection, and also resolves the codes a read had no budget for.

The thread changes what a service can observe. It asks for one imported
record's new codes together, and up to three times for a code the service did
not answer for. A code it named is asked for once per deployment, where before
it was once per process. "No name" is not stored, so that code is still asked
for once per process.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from flask import has_request_context, request

from r6 import curatr as _curatr_mod
from r6 import rxnav as _rxnav_mod
from r6 import terminology_labels as _labels_mod

logger = logging.getLogger(__name__)

ENABLED_ENV = "TERMINOLOGY_LOOKUP_ENABLED"
_TRUE_VALUES = frozenset({"1", "true", "yes"})

# Per-request ceilings. Both are deliberately small: this runs inside a
# patient-facing read, and a label is a nicety while a timely answer is not.
PER_REQUEST_MAX_LOOKUPS = 8
PER_REQUEST_BUDGET_SECONDS = 0.4

# The intake review page gets more (`settle_names`): the person answers for
# each row on it, and submitting builds the same rows again.
SETTLE_MAX_LOOKUPS = 200
SETTLE_BUDGET_SECONDS = 4.0

# Systems r6/curatr.py knows how to route. Anything else is an immediate miss
# rather than a wasted round trip.
RESOLVABLE_SYSTEMS = frozenset({
    "http://hl7.org/fhir/sid/icd-10-cm",
    "http://hl7.org/fhir/sid/icd-10",
    "http://www.nlm.nih.gov/research/umls/rxnorm",
    "http://snomed.info/sct",
    "http://loinc.org",
})

# (system, code) -> label, or None for a resolved miss. Negative entries are
# cached too: an unknown code must not be re-queried on every message.
_CACHE: dict[tuple[str, str], str | None] = {}
_CACHE_LOCK = threading.Lock()

# Stored names another worker added are read again at most this often, and
# only when a code is missing from memory.
STORED_REFRESH_SECONDS = 30.0
_NEXT_LOAD = 0.0

# A service that failed is left alone by reads for this long. A failure is
# not an answer and is not cached, so without this every read during an
# outage would wait for its timeout. The background thread keeps trying and
# lifts the pause as soon as the service answers.
PAUSE_SECONDS = 60.0
_PAUSED_UNTIL: dict[str, float] = {}

# The background thread's waits, in seconds, before each try at one code.
WAITING_DELAYS = (0, 2, 10)

_ENGINE = None
_ENGINE_LOCK = threading.Lock()


def enabled() -> bool:
    """Whether runtime lookup is switched on for this deployment."""
    return os.environ.get(ENABLED_ENV, "").strip().lower() in _TRUE_VALUES


def _engine():
    """One CuratrEngine per process; it owns a pooled requests session."""
    global _ENGINE
    if _ENGINE is None:
        with _ENGINE_LOCK:
            if _ENGINE is None:
                _ENGINE = _curatr_mod.CuratrEngine()
    return _ENGINE


_RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"

_BUDGET_KEY = "r6.terminology_budget"


def _budget_state():
    """Per-request (lookups_used, deadline), or None outside a request.

    Outside a request context there is no budget to enforce — that path is
    scripts and tests, not a patient waiting on a message.

    Stored on ``request.environ`` rather than ``flask.g`` on purpose. ``g`` is
    scoped to the APP context, not the request: whenever an app context
    outlives several requests — a worker, a CLI command, a test that pushes
    one itself — a ``g``-based budget is spent once and never refills, and
    every later request silently stops resolving. ``environ`` is created per
    request by the server, so it cannot leak between them.
    """
    if not has_request_context():
        return None
    environ = request.environ
    state = environ.get(_BUDGET_KEY)
    if state is None:
        state = {"used": 0, "max": PER_REQUEST_MAX_LOOKUPS,
                 "deadline": time.monotonic() + PER_REQUEST_BUDGET_SECONDS}
        environ[_BUDGET_KEY] = state
    return state


def _budget_allows() -> bool:
    state = _budget_state()
    if state is None:
        return True
    if state["used"] >= state["max"]:
        return False
    return time.monotonic() < state["deadline"]


def settle_names() -> None:
    """Give this request the larger budget, so that a page a person answers
    for is named as fully as the service allows before it is shown."""
    state = _budget_state()
    if state is not None:
        state["max"] = SETTLE_MAX_LOOKUPS
        state["deadline"] = time.monotonic() + SETTLE_BUDGET_SECONDS


def _budget_spend() -> None:
    state = _budget_state()
    if state is not None:
        state["used"] += 1


def _budget_take() -> bool:
    """Spend one unit if there is room and time left; say whether it was.

    Handed to r6/rxnav.py for a remapped code's second request, so the cap
    counts outbound requests and the deadline is checked before each one.
    """
    if not _budget_allows():
        return False
    _budget_spend()
    return True


def resolve(system: str, code: str) -> str | None:
    """A label for this code from a terminology service, or None.

    None is always a valid answer and is what every failure returns. Callers
    treat it exactly as they treated a static-table miss.
    """
    if not enabled():
        return None
    if not system or not code:
        return None
    if system not in RESOLVABLE_SYSTEMS:
        return None
    # A code that is not shaped like one is never sent, never spends the
    # budget and is never kept: free text arrives in code slots, and a
    # service that refuses one would look like an outage.
    if not _labels_mod.well_formed(system, code):
        return None

    key = (system, code)
    known, label = _remembered(key)
    if known:
        return label

    in_request = has_request_context()
    if in_request and (time.monotonic() < _PAUSED_UNTIL.get(system, 0.0)
                       or not _budget_allows()):
        # Not cached as a miss: the code is unresolved because we ran out of
        # room, not because the terminology server said no. Caching it here
        # would make one slow request poison the label forever. The
        # background thread takes it from here.
        _labels_mod.later(key)
        return None

    _budget_spend()
    try:
        label = _ask(system, code)
    except _rxnav_mod.NoRoom:
        # Our budget ended, not the service: no pause.
        _labels_mod.later(key)
        return None
    except Exception:  # noqa: BLE001 — a label is never worth failing a read
        # The system only: a code slot can hold free text.
        logger.debug("terminology lookup failed (system %s)",
                     system, exc_info=True)
        if in_request:
            _PAUSED_UNTIL[system] = time.monotonic() + PAUSE_SECONDS
            _labels_mod.later(key)
        return None

    _remember(key, label)
    if label:
        _labels_mod.later(key, label)
    return label


def resolve_waiting(system: str, code: str) -> str | None:
    """For the background thread: a new name for this code, to be stored, or
    None when it is already known, has none, or the service stays away.
    Nobody waits on it, so it has no budget and tries more than once."""
    if not enabled() or system not in RESOLVABLE_SYSTEMS:
        return None
    for delay in WAITING_DELAYS:
        if delay:
            time.sleep(delay)
        if _remembered((system, code))[0]:
            return None
        try:
            label = _ask(system, code)
        except (_NoAnswer, _rxnav_mod.Unavailable):
            continue
        except Exception as exc:  # noqa: BLE001 — as in resolve
            _labels_mod._say("code name lookup failed", exc)
            continue
        _PAUSED_UNTIL.pop(system, None)
        _remember((system, code), label)
        return label
    return None


class _NoAnswer(Exception):
    """The service was not reached, or did not answer the question."""


def _ask(system: str, code: str) -> str | None:
    """The service's name for a code, or None when it says there is none.
    Raises when it did not answer: only an answer may be remembered."""
    if system == _RXNORM:
        # RxNorm goes to r6/rxnav.py, which names only an Active concept and
        # by rule (a brand by its generic). It raises Unavailable itself; a
        # concept with no label is an answer.
        concept = _rxnav_mod.fetch(code, may_follow=_budget_take)
        return concept.label if concept is not None else None
    result = _engine()._lookup_code(system, code)
    if not isinstance(result, dict) or "valid" not in result:
        raise _NoAnswer
    display = result.get("display")
    if result["valid"] and isinstance(display, str) and display.strip():
        return display.strip()[:_labels_mod.LABEL_MAX]
    return None


def _remembered(key: tuple[str, str]) -> tuple[bool, str | None]:
    """(whether we have an answer for this code, the name or None)."""
    global _NEXT_LOAD
    with _CACHE_LOCK:
        if key in _CACHE:
            return True, _CACHE[key]
        if time.monotonic() < _NEXT_LOAD:
            return False, None
        _NEXT_LOAD = time.monotonic() + STORED_REFRESH_SECONDS
    stored = _labels_mod.load()
    with _CACHE_LOCK:
        _CACHE.update(stored)
        return key in _CACHE, _CACHE.get(key)


def _remember(key: tuple[str, str], label: str | None) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = label


def cache_size() -> int:
    with _CACHE_LOCK:
        return len(_CACHE)


def reset_cache() -> None:
    """Drop the process cache, as a restart does. The stored names stay. For
    tests and for a deliberate refresh."""
    global _NEXT_LOAD
    with _CACHE_LOCK:
        _CACHE.clear()
        _PAUSED_UNTIL.clear()
        _NEXT_LOAD = 0.0
