"""Code names kept across restarts, and the thread that keeps them (#1364).

`r6/terminology_resolver.py` remembers names in process memory. That was
empty after every deploy and separate in every web worker, so one page named
different conditions on two loads. This module keeps the names in the
database. It holds what a code means and nothing about who has it: no
tenant, no patient, no count and no date.

A read never writes here (#202: a failed write on the caller's session would
discard the caller's work). It hands the code to one background thread,
which writes on a connection of its own. The same thread asks the
terminology service about codes a read had no budget for, and about the
codes of newly imported records.
"""

from __future__ import annotations

import logging
import queue
import re
import threading

from flask import current_app
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from models import db

logger = logging.getLogger(__name__)

#: The version of our own naming rules (r6/rxnav.py names a brand by its
#: generic, for one). Raise it when they change: names stored under another
#: version are not used, and are asked for again.
LABEL_RULES = 1

SYSTEM_MAX, CODE_MAX, LABEL_MAX = 128, 64, 512


class TerminologyLabel(db.Model):
    """What a terminology service calls one code. Never upstream text."""
    __tablename__ = 'terminology_labels'

    system = db.Column(db.String(SYSTEM_MAX), primary_key=True)
    code = db.Column(db.String(CODE_MAX), primary_key=True)
    label = db.Column(db.String(LABEL_MAX), nullable=False)
    rules = db.Column(db.Integer, nullable=False)


#: The shape of a code in each system. Free text arrives in code slots, so
#: only a well-formed code is ever sent, queued or stored. That leaves out a
#: real code in the wrong case, such as "l40.9".
_ICD10 = re.compile(r"[A-Z][0-9][0-9A-Z](?:\.?[0-9A-Z]{1,4})?")
_SHAPES = {
    "http://hl7.org/fhir/sid/icd-10-cm": _ICD10,
    "http://hl7.org/fhir/sid/icd-10": _ICD10,
    "http://www.nlm.nih.gov/research/umls/rxnorm":
        re.compile(r"[0-9]{1,8}"),
    "http://snomed.info/sct": re.compile(r"[1-9][0-9]{5,17}"),
    "http://loinc.org": re.compile(r"(?:L[AP])?[0-9]{1,7}-[0-9]"),
}

_QUEUE: queue.Queue = queue.Queue(maxsize=5000)
_WAITING: set[tuple[str, str]] = set()
_LOCK = threading.Lock()
_thread: threading.Thread | None = None
_said: set[tuple[str, type]] = set()


def _say(what: str, exc: Exception) -> None:
    """Log a failure, loudly the first time each kind happens in a process:
    without the store, names are lost at every deploy and nothing else shows
    it. The error's type only; its text can hold the code."""
    kind = (what, type(exc))
    logger.log(logging.DEBUG if kind in _said else logging.WARNING,
               "%s (%s)", what, type(exc).__name__)
    _said.add(kind)


def _engine():
    """The database engine, or None when a connection of our own would be
    the caller's: an in-memory SQLite has one connection, and closing ours
    would roll back the caller's work."""
    engine = db.engine
    return None if isinstance(engine.pool, StaticPool) else engine


def load() -> dict[tuple[str, str], str]:
    """Every stored name, or {} when they cannot be read."""
    try:
        engine = _engine()
        if engine is None:
            return {}
        with engine.connect() as connection:
            rows = connection.execute(
                select(TerminologyLabel.system, TerminologyLabel.code,
                       TerminologyLabel.label)
                .where(TerminologyLabel.rules == LABEL_RULES)).all()
        return {(system, code): label for system, code, label in rows}
    except Exception as exc:  # noqa: BLE001 — a label is never worth a read
        _say("stored code names not read", exc)
        return {}


def _save(key: tuple[str, str], label: str) -> None:
    engine = _engine()
    if engine is None:
        return
    system, code = key
    with engine.begin() as connection:
        connection.execute(delete(TerminologyLabel).where(
            TerminologyLabel.system == system, TerminologyLabel.code == code))
        connection.execute(insert(TerminologyLabel).values(
            system=system, code=code, label=label, rules=LABEL_RULES))


def well_formed(system: str, code: str) -> bool:
    """Whether this is shaped like a code of this system."""
    shape = _SHAPES.get(system)
    return shape is not None and shape.fullmatch(code) is not None


def later(key: tuple[str, str], label: str | None = None) -> None:
    """Have the thread store `label` for this code, or find one first when
    none is given. Never blocks: a full queue drops the code, and the next
    read that wants it asks again."""
    if not well_formed(*key):
        return
    with _LOCK:
        if label is None and key in _WAITING:
            return
        try:
            _QUEUE.put_nowait((key, label))
        except queue.Full:
            return
        _WAITING.add(key)
    _start()


def _start() -> None:
    """Start the thread on first use, in an app that `create_app` made and
    not for a test. A test drains the queue itself, and must not reach the
    network behind its own back."""
    global _thread
    if not current_app or current_app.testing \
            or not current_app.config.get("KEEP_CODE_NAMES_THREAD"):
        return
    with _LOCK:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(
                target=_run, args=(current_app._get_current_object(),),
                name='terminology-labels', daemon=True)
            _thread.start()
            logger.info("the thread that keeps code names has started")


def _run(app) -> None:
    while True:
        item = _QUEUE.get()
        if item is None:
            return
        with app.app_context():
            _finish(*item)


def _finish(key: tuple[str, str], label: str | None) -> None:
    from r6 import terminology_resolver
    try:
        if label is None:
            label = terminology_resolver.resolve_waiting(*key)
        if label:
            _save(key, label)
    except IntegrityError:
        pass    # another worker stored the same code at the same moment
    except Exception as exc:  # noqa: BLE001 — the thread outlives one code
        _say("code name not stored", exc)
    finally:
        with _LOCK:
            _WAITING.discard(key)


def drain() -> None:
    """Do the waiting work now, in this thread. For tests."""
    while True:
        try:
            item = _QUEUE.get_nowait()
        except queue.Empty:
            return
        _finish(*item)
