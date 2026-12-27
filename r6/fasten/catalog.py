"""The health system's name for a connection, from Fasten's public catalog.

A connection stores the catalog ids Fasten gave us and no name, so two
portals looked the same. `organization_name` answers from memory and never
waits for Fasten: an id not seen yet is looked up by one background thread,
and a later read has the name.

Reads only `data.name` from Fasten's catalog. Do not fill a gap from a FHIR
resource or from any `display` or `text` field: those come from the
patient's record and can hold a patient's name.

GET /v1/bridge/catalog takes a brand_id or a portal_id, plus our public_id and
an api_mode: test for a `public_test_` key, else live.
Fasten asks callers to cache it and not to call it on every request
(https://docs.connect.fastenhealth.com/api-reference/catalog/get, read
2026-12-27). It also takes a TEFCA directory id; we have not seen such an
answer and could not check that it is about the id asked, so we do not ask.

Which health system a person uses is sensitive. The cache is keyed by tenant
as well as id, so one tenant's read never shows that another looked the same
id up. It is in memory only and lost on restart. Ids and names are never
logged. Only a connection a signed Fasten webhook confirmed is looked up: a
row anyone can register must not spend our calls to Fasten.
"""

import logging
import os
import queue
import threading
import time
import unicodedata

import requests

# TODO: give this a public name once #1416, which is changing api.py, lands.
from r6.fasten.api import _FASTEN_API_BASE

logger = logging.getLogger(__name__)

TIMEOUT = 5                     # seconds, per request; one attempt
KEEP_SECONDS = 24 * 3600        # then looked up again; the old name stays
FAILED_SECONDS = 600            # before a lookup without an answer is retried
CACHE_MAX = 1000
NAME_MAX = 120

# The brand is the health system, a portal is one of its sign-in sites.
_ID_FIELDS = ('brand_id', 'portal_id')

_now = time.monotonic           # tests replace this, not the process's clock

_LOCK = threading.Lock()
#: (tenant, id field, id) -> (when to look it up again, name or None)
_CACHE: dict[tuple[str, str, str], tuple[float, str | None]] = {}
_QUEUE: queue.Queue = queue.Queue(maxsize=100)
_WORKER = None
_LOGGED: set[str] = set()       # messages already logged by this process


def _not_a_catalog_url(record: logging.LogRecord) -> bool:
    return '/bridge/catalog' not in record.getMessage()


# urllib3 writes request URLs to its own loggers, and ours holds the id.
for _name in ('urllib3.connectionpool', 'urllib3.util.retry'):
    logging.getLogger(_name).addFilter(_not_a_catalog_url)


def organization_name(conn) -> str | None:
    """The catalog's name for this connection's health system, if known.

    None: not looked up yet, no answer, or nothing we can look up. A caller
    must not read it as "no such health system".
    """
    if conn.webhook_verified_at is None:
        return None
    key = next(((conn.tenant_id, field, value.strip()) for field in _ID_FIELDS
                if (value := getattr(conn, field)) and value.strip()), None)
    if key is None:
        return None
    now = _now()
    with _LOCK:
        if not _public_id():
            _log_once('FASTEN_PUBLIC_KEY not set: connections have no name')
            return None
        due, name = _CACHE.get(key, (now, None))
        if due <= now:
            try:
                _start_worker()
                _QUEUE.put_nowait(key)
            # Neither is marked as asked, so the next read tries again.
            except queue.Full:
                return name
            except RuntimeError:
                _log_once('Fasten catalog thread did not start: connections '
                          'have no new names')
                return name
            # Marked before the answer: it is not asked for twice, and a
            # lookup that fails leaves this in place.
            _remember(key, now + FAILED_SECONDS, name)
    return name


def _public_id() -> str:
    return os.environ.get('FASTEN_PUBLIC_KEY', '').strip()


def _log_once(message: str) -> None:
    """Caller holds _LOCK."""
    if message not in _LOGGED:
        _LOGGED.add(message)
        logger.warning(message)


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
            name = _look_up(*key[1:])
            if name is not None:
                with _LOCK:
                    _, old = _CACHE.get(key, (0, None))
                    _remember(key, _now() + KEEP_SECONDS, name or old)
        except Exception as exc:  # noqa: BLE001 - the thread must live on
            # The type only: the message can hold the URL, and so the id.
            logger.warning('Fasten catalog lookup failed: %s',
                           type(exc).__name__)
        finally:
            _QUEUE.task_done()


def _look_up(field: str, entry_id: str) -> str | None:
    """The name; '' when Fasten answered without a usable one; None when it
    gave no answer, which is asked for again sooner."""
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
    if data['id'] != entry_id:  # about another entry: no answer
        logger.warning('Fasten catalog lookup: answer names another entry')
        return None
    name = _plain(data.get('name'))
    if name is None:
        logger.warning('Fasten catalog lookup: answer has no usable name')
    return name or ''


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
