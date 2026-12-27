"""The health system's name for a connection, from Fasten's public catalog.

A connection stores the catalog ids Fasten gave us and no name, so two
portals looked the same. `organization_name` answers from memory and never
waits for Fasten: an id not seen yet is looked up by one background thread,
and a later read has the name.

The name is the catalog's public name for the health system. It is never
taken from a FHIR resource, nor from any `display` or `text` field: those
come from the patient's record and can hold a patient's name.

GET /v1/bridge/catalog takes one of tefca_directory_id, brand_id or
portal_id, plus our public id, and answers `data.name`. Fasten asks callers
to cache it and not to call it on every request
(https://docs.connect.fastenhealth.com/api-reference/catalog/get, read
2026-12-27). An endpoint id cannot be looked up there.

The cache is per process and keyed by catalog id: it holds nothing about who
uses a health system, and each worker looks a name up again after a restart.
Which one a person uses is sensitive, so neither ids nor names are logged.
"""

import logging
import os
import queue
import threading
import time
import unicodedata

import requests

from r6.fasten.api import _FASTEN_API_BASE

logger = logging.getLogger(__name__)

TIMEOUT = 5                     # seconds, per request; one attempt
KEEP_SECONDS = 24 * 3600        # then looked up again; the old name stays
FAILED_SECONDS = 600            # before a lookup without an answer is retried
CACHE_MAX = 1000
NAME_MAX = 120

# The order Fasten's docs give for TEFCA; the brand is the health system,
# a portal is one of its sign-in sites.
_ID_FIELDS = ('tefca_directory_id', 'brand_id', 'portal_id')

_LOCK = threading.Lock()
#: (id field, id) -> (monotonic time to look it up again, name or None)
_CACHE: dict[tuple[str, str], tuple[float, str | None]] = {}
_QUEUE: queue.Queue = queue.Queue(maxsize=100)
_WORKER = None


def _not_a_catalog_url(record: logging.LogRecord) -> bool:
    return '/bridge/catalog' not in record.getMessage()


# urllib3 writes request URLs to its own loggers, and ours holds the id.
for _name in ('urllib3.connectionpool', 'urllib3.util.retry'):
    logging.getLogger(_name).addFilter(_not_a_catalog_url)


def organization_name(conn) -> str | None:
    """The catalog's name for this connection's health system, if known.

    None: not looked up yet, no answer, or nothing stored to look up. A
    caller must not read it as "no such health system".
    """
    if not _public_id():
        return None
    key = next(((field, value.strip()) for field in _ID_FIELDS
                if (value := getattr(conn, field)) and value.strip()), None)
    if key is None:
        return None
    now = time.monotonic()
    with _LOCK:
        due, name = _CACHE.get(key, (now, None))
        if due <= now:
            try:
                _start_worker()
                _QUEUE.put_nowait(key)
            except (queue.Full, RuntimeError):
                return name     # not marked as asked: the next read tries
            # Marked before the answer: it is not asked for twice, and a
            # lookup that fails leaves this in place.
            _remember(key, now + FAILED_SECONDS, name)
    return name


def _public_id() -> str:
    return os.environ.get('FASTEN_PUBLIC_KEY', '').strip()


def _remember(key, due, name) -> None:
    """Caller holds _LOCK."""
    if key not in _CACHE and len(_CACHE) >= CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (due, name)


def _start_worker() -> None:
    """Caller holds _LOCK."""
    global _WORKER
    if _WORKER is None or not _WORKER.is_alive():
        worker = threading.Thread(target=_work, name='fasten-catalog',
                                  daemon=True)
        worker.start()
        _WORKER = worker


def _work() -> None:
    while True:
        key = _QUEUE.get()
        try:
            name = _look_up(*key)
            if name:
                with _LOCK:
                    _remember(key, time.monotonic() + KEEP_SECONDS, name)
        except Exception as exc:  # noqa: BLE001 - the thread must live on
            # The type only: the message can hold the URL, and so the id.
            logger.warning('Fasten catalog lookup failed: %s',
                           type(exc).__name__)
        finally:
            _QUEUE.task_done()


def _look_up(field: str, entry_id: str) -> str | None:
    public = _public_id()
    resp = requests.get(
        f'{_FASTEN_API_BASE}/bridge/catalog',
        params={'api_mode': ('test' if public.startswith('public_test_')
                             else 'live'),
                'public_id': public, field: entry_id},
        timeout=TIMEOUT,
        allow_redirects=False,
    )
    if resp.status_code != 200:
        logger.warning('Fasten catalog lookup: http %s', resp.status_code)
        return None
    data = resp.json()['data']
    # An answer about another entry is no answer. The docs do not say which
    # id a TEFCA answer carries, so that one is not compared.
    if field != 'tefca_directory_id' and data['id'] != entry_id:
        logger.warning('Fasten catalog lookup: answer names another entry')
        return None
    return _plain(data['name'])


def _plain(raw) -> str | None:
    """Untrusted text as one short plain line, or None.

    Whoever shows it must still escape it.
    """
    if not isinstance(raw, str) or '<' in raw or '>' in raw:
        return None
    # Whitespace first, so a newline separates words; then every control,
    # format (text direction, zero width) and unassigned character goes.
    text = ''.join(c for c in ' '.join(raw.split())
                   if unicodedata.category(c)[0] != 'C')
    return ' '.join(text.split())[:NAME_MAX].strip() or None
