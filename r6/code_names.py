"""Names for ICD-10-CM, RxNorm and CVX codes, from a file shipped with the app.

The file is read only and the same in every worker, so a code keeps one name
until a deploy brings a new file, and nothing is sent anywhere to find it. It
is built by scripts/build_code_names.py from public files of the CDC and the
National Library of Medicine; THIRD_PARTY_NOTICES.md has their notices and
how current the names are. It holds no SNOMED CT and no LOINC.

A missing or damaged file is never worth failing a read: codes are then named
as they were before there was a file (r6/terminology.py), and it is logged
once. The review page of a form then has only our own table, since it never
asks the live service (tests/actions/test_review_fixed_names.py).
"""

from __future__ import annotations

import logging
import pathlib
import sqlite3
import threading

logger = logging.getLogger(__name__)

#: Not *.db: .gitignore and .dockerignore leave those out.
PATH = pathlib.Path(__file__).parent / "data" / "code_names.sqlite3"

_LOCAL = threading.local()
_said = False


def _query(sql: str, args: tuple = ()) -> list[tuple]:
    """Rows from the file, opened once in each thread; [] if it cannot be
    read."""
    global _said
    try:
        db = getattr(_LOCAL, "db", None)
        if db is None:
            db = _LOCAL.db = sqlite3.connect(
                f"{PATH.as_uri()}?mode=ro&immutable=1", uri=True)
        return db.execute(sql, args).fetchall()
    except sqlite3.Error as exc:
        if not _said:
            _said = True
            logger.warning("the shipped code names cannot be read (%s)",
                           type(exc).__name__)
        return []


def name_of(system: str, code: str) -> str | None:
    """The shipped name of a code, or None."""
    rows = _query("SELECT name FROM names WHERE source = (SELECT id FROM "
                  "sources WHERE system = ?) AND code = ?", (system, code))
    return rows[0][0] if rows else None


def sources() -> list[dict]:
    """What the file was built from, for the notice on the About page."""
    return [dict(zip(("system", "title", "publisher", "version"), row))
            for row in _query("SELECT system, title, publisher, version "
                              "FROM sources ORDER BY id")]
