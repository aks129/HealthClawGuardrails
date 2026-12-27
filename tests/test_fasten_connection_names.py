"""GET /fasten/connections names the health system behind each connection.

The name comes from Fasten's public catalog by the stored id, in the
background: the list never waits for Fasten. Synthetic ids and names; no
test here reaches Fasten.
"""

import http.server
import json
import logging
import signal
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
import requests

from models import db
from r6.fasten import catalog
from r6.fasten.models import FastenConnection
from r6.models import AuditEventRecord

#: The real one, taken before conftest's guard replaces it.
START_WORKER = catalog._start_worker

TENANT = "test-tenant"
OTHER = "private-names-tenant"
BRAND_A = "8d4136dd-31b6-4a65-88a0-7ea22a2b16d6"
BRAND_B = "0b1f4b0e-54a0-4a4e-9f0a-3d2f6f1c7a11"


VERIFIED = datetime(2026, 1, 2, tzinfo=timezone.utc)

#: The two answers' field names and types as the live service gave them to a
#: read-only call by brand_id and one by portal_id, 2026-12-27. The values
#: are synthetic. Some answers also had aliases, logo or portal_website.
_IDENTIFIER = {"system": "urn:example", "use": "official", "value": "x-1"}
LIVE_SHAPE = {
    "brand_id": {
        "brand_ids": [], "brand_website": "https://example.com",
        "id": BRAND_A, "identifiers": [_IDENTIFIER],
        "last_updated": "2026-01-01T00:00:00Z",
        "locations": [{"city": "Springfield", "country": "US",
                       "postal_code": "00000", "state": "ZZ"}],
        "name": "Acme Health", "portal_ids": ["p-1"],
        "telecom": [{"system": "url", "value": "https://example.com"}]},
    "portal_id": {
        "endpoint_ids": ["e-1"], "id": "p-1", "identifiers": [_IDENTIFIER],
        "last_updated": "2026-01-01T00:00:00Z", "name": "Acme Health"},
}


def _answer(field, **changed):
    return {"success": True, "data": {**LIVE_SHAPE[field], **changed}}


class Catalog:
    """Fasten's catalog: one entry for one id, in the shapes above."""

    def __init__(self):
        self.names, self.asked, self.kwargs = {}, [], []
        self.http, self.down, self.hold = 200, False, None
        self.body, self.answer_id = None, None

    def get(self, url, params, **kwargs):
        ids = {k: v for k, v in params.items() if k.endswith("_id")
               and k != "public_id"}
        self.asked.append(ids)
        self.kwargs.append({"url": url, "params": params, **kwargs})
        if self.hold:
            self.hold.wait(10)
        if self.down:
            raise requests.ConnectionError(f"{url}?brand_id={BRAND_A}")
        ((field, entry_id),) = ids.items()
        body = self.body if self.body is not None else _answer(
            field, id=self.answer_id or entry_id,
            name=self.names.get(entry_id))
        return MagicMock(status_code=self.http, json=lambda: body)


@pytest.fixture
def clean(monkeypatch):
    """A key, and nothing remembered from or left for another test."""
    monkeypatch.setenv("FASTEN_PUBLIC_KEY", "public_test_x")
    monkeypatch.setattr(catalog, "_start_worker", START_WORKER)

    def forget():
        catalog._QUEUE.join()
        catalog._CACHE.clear()
        catalog._LOGGED.clear()
    forget()
    yield
    forget()


@pytest.fixture
def fasten(clean, monkeypatch):
    fake = Catalog()
    monkeypatch.setattr(catalog.requests, "get", fake.get)
    yield fake
    if fake.hold:
        fake.hold.set()
    catalog._QUEUE.join()


@pytest.fixture
def clock(monkeypatch):
    """Seconds this test has let pass."""
    passed = [0]
    monkeypatch.setattr(catalog, "_now", lambda: 1000 + passed[0])
    return passed


def _add(org, tenant=TENANT, verified=VERIFIED, **ids):
    db.session.add(FastenConnection(org_connection_id=org, tenant_id=tenant,
                                    webhook_verified_at=verified, **ids))
    db.session.commit()


@contextmanager
def _within(seconds):
    """Fail, rather than hang, a read that waits. An alarm, because a read
    that waits while it holds the lock can only be broken from outside."""
    # SIGALRM: Unix only, and only when the test runs in the main thread.
    def late(*_args):
        raise AssertionError("the list waited for Fasten")
    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def _names(client, settle=True, tenant=TENANT):
    with _within(5):
        resp = client.get("/fasten/connections",
                          headers={"X-Tenant-Id": tenant})
    assert resp.status_code == 200
    if settle:
        catalog._QUEUE.join()
    return {c["org_connection_id"]: c["organization_name"]
            for c in resp.get_json()["connections"]}


def _name_of(client, fasten, raw):
    fasten.names[BRAND_A] = raw
    _add("oc-1", brand_id=BRAND_A)
    _names(client)
    return _names(client)["oc-1"]


def test_two_portals_are_told_apart_and_each_is_asked_for_once(
        client, fasten):
    fasten.names = {BRAND_A: "Acme Health, Inc.", BRAND_B: "Example Clinic"}
    _add("oc-1", brand_id=BRAND_A, portal_id="p-1", endpoint_id="e-1")
    _add("oc-2", brand_id=BRAND_B, connection_status="revoked")
    assert _names(client) == {"oc-1": None, "oc-2": None}
    for _ in range(3):
        assert _names(client) == {"oc-1": "Acme Health, Inc.",
                                  "oc-2": "Example Clinic"}
    assert sorted(a["brand_id"] for a in fasten.asked) == sorted(
        [BRAND_A, BRAND_B])


def test_the_request_is_the_documented_one_and_carries_no_person(
        client, fasten):
    fasten.names[BRAND_A] = "Acme Health"
    _add("oc-1", brand_id=BRAND_A)
    _names(client)
    (sent,) = fasten.kwargs
    assert sent["url"].endswith("/v1/bridge/catalog")
    assert sent["params"] == {"api_mode": "test", "brand_id": BRAND_A,
                              "public_id": "public_test_x"}
    assert set(sent) == {"url", "params", "timeout", "allow_redirects"}
    assert sent["allow_redirects"] is False


def test_live_keys_ask_the_live_catalog(client, fasten, monkeypatch):
    monkeypatch.setenv("FASTEN_PUBLIC_KEY", "public_live_x")
    _add("oc-1", brand_id=BRAND_A)
    _names(client)
    assert fasten.kwargs[0]["params"]["api_mode"] == "live"


@pytest.mark.parametrize("ids, asked", [
    ({"tefca_directory_id": "t-1", "brand_id": BRAND_A},
     [{"brand_id": BRAND_A}]),
    ({"tefca_directory_id": "t-1"}, []),
    ({"brand_id": BRAND_A, "portal_id": "p-1"}, [{"brand_id": BRAND_A}]),
    ({"brand_id": " ", "portal_id": "p-1"}, [{"portal_id": "p-1"}]),
    ({"endpoint_id": "e-1", "platform_type": "epic"}, []),
], ids=str)
def test_which_stored_id_is_asked_about(client, fasten, ids, asked):
    _add("oc-1", **ids)
    assert _names(client) == {"oc-1": None}
    assert fasten.asked == asked


def test_another_tenants_lookup_does_not_show(client, fasten):
    """A name on the first read would say that someone here uses it."""
    fasten.names[BRAND_A] = "Acme Health"
    _add("oc-a", brand_id=BRAND_A)
    _names(client)
    assert _names(client) == {"oc-a": "Acme Health"}
    _add("oc-b", tenant=OTHER, brand_id=BRAND_A)
    assert _names(client, tenant=OTHER) == {"oc-b": None}
    assert _names(client, tenant=OTHER) == {"oc-b": "Acme Health"}


def test_a_connection_no_webhook_confirmed_is_never_looked_up(
        client, fasten):
    fasten.names[BRAND_A] = "Acme Health"
    _add("oc-real", brand_id=BRAND_A)
    resp = client.post("/fasten/connections", headers={"X-Tenant-Id": TENANT},
                       json={"org_connection_id": "oc-made-up",
                             "brand_id": BRAND_B, "portal_id": "p-2"})
    assert resp.status_code == 201
    _names(client)
    assert _names(client) == {"oc-real": "Acme Health", "oc-made-up": None}
    assert fasten.asked == [{"brand_id": BRAND_A}]


@pytest.mark.parametrize("field", sorted(LIVE_SHAPE))
def test_the_live_shape_gives_the_name(client, fasten, field):
    fasten.body = _answer(field)
    _add("oc-1", **{field: fasten.body["data"]["id"]})
    _names(client)
    assert _names(client) == {"oc-1": "Acme Health"}


def test_the_list_does_not_wait_for_fasten(client, fasten):
    fasten.hold = threading.Event()
    fasten.names[BRAND_A] = "Acme Health"
    _add("oc-1", brand_id=BRAND_A)
    # Both reads are answered while Fasten still holds the first request open,
    # and the request in flight is not made twice.
    assert _names(client, settle=False) == {"oc-1": None}
    assert _names(client, settle=False) == {"oc-1": None}
    assert catalog._QUEUE.unfinished_tasks == 1
    fasten.hold.set()
    catalog._QUEUE.join()
    assert _names(client) == {"oc-1": "Acme Health"}
    assert len(fasten.asked) == 1


@pytest.mark.parametrize("fault", [
    {"http": 404}, {"http": 302}, {"down": True}, {"answer_id": BRAND_B},
    {"body": []}, {"body": {"data": None}}, {"body": {"data": [1]}},
    {"body": {"data": {"name": "Acme Health"}}},
], ids=str)
def test_a_failed_lookup_gives_no_name_and_is_not_repeated_at_once(
        client, fasten, fault):
    vars(fasten).update(fault)
    assert _name_of(client, fasten, "Acme Health") is None
    assert _names(client) == {"oc-1": None}
    assert len(fasten.asked) == 1


def test_a_failed_lookup_is_tried_again_later(client, fasten, clock):
    fasten.down = True
    assert _name_of(client, fasten, "Acme Health") is None
    fasten.down = False
    clock[0] += catalog.FAILED_SECONDS + 1
    _names(client)
    assert _names(client) == {"oc-1": "Acme Health"}


def test_a_known_name_is_refreshed_and_outlives_a_failed_refresh(
        client, fasten, clock):
    assert _name_of(client, fasten, "Acme Health") == "Acme Health"
    fasten.down = True
    clock[0] += catalog.KEEP_SECONDS + 1
    assert _names(client) == {"oc-1": "Acme Health"}
    assert _names(client) == {"oc-1": "Acme Health"}
    fasten.down, fasten.names[BRAND_A] = False, "Acme Health Network"
    clock[0] += catalog.FAILED_SECONDS + 1
    _names(client)
    assert _names(client) == {"oc-1": "Acme Health Network"}
    assert len(fasten.asked) == 3


@pytest.mark.parametrize("raw, shown", [
    ("  Acme\n\tHealth\x00\x1b ", "Acme Health"),
    ("Acme\u202e\u200b Health\u2028", "Acme Health"),
    ("St. Mary's & Sons Clínica", "St. Mary's & Sons Clínica"),
    ("A" * 500, "A" * 120),
    ("<b>Acme</b>", None), ("Acme <img src=x", None),
    ("", None), (" \n\x00", None), (None, None), (7, None),
    ({"text": "Acme"}, None),
], ids=repr)
def test_the_name_is_untrusted_text(client, fasten, raw, shown):
    assert _name_of(client, fasten, raw) == shown


@pytest.mark.parametrize("raw", ["<b>Acme</b>", None, 7], ids=repr)
def test_an_answer_without_a_usable_name_is_logged_and_kept(
        client, fasten, clock, caplog, raw):
    assert _name_of(client, fasten, raw) is None
    assert caplog.text.count("answer has no usable name") == 1
    assert BRAND_A not in caplog.text and "Acme" not in caplog.text
    clock[0] += 11 * 60                 # a failure would be asked again
    assert _names(client) == {"oc-1": None}
    assert len(fasten.asked) == 1
    clock[0] += catalog.KEEP_SECONDS
    _names(client)
    assert len(fasten.asked) == 2


def test_an_answer_without_a_usable_name_does_not_remove_a_good_one(
        client, fasten, clock):
    assert _name_of(client, fasten, "Acme Health") == "Acme Health"
    fasten.names[BRAND_A] = None
    clock[0] += catalog.KEEP_SECONDS + 1
    _names(client)
    assert _names(client) == {"oc-1": "Acme Health"}
    assert len(fasten.asked) == 2


def test_no_public_key_asks_nothing_and_says_so_once(
        client, fasten, monkeypatch, caplog):
    monkeypatch.delenv("FASTEN_PUBLIC_KEY")
    assert _name_of(client, fasten, "Acme Health") is None
    assert fasten.asked == []
    assert caplog.text.count("FASTEN_PUBLIC_KEY not set") == 1
    assert BRAND_A not in caplog.text


def test_the_cache_and_the_queue_are_bounded(client, fasten, monkeypatch):
    monkeypatch.setattr(catalog, "CACHE_MAX", 3)
    for n in range(6):
        fasten.names[f"b-{n}"] = f"Clinic {n}"
        _add(f"oc-{n}", brand_id=f"b-{n}")
    _names(client)
    assert len(catalog._CACHE) == 3

    def full(_key):
        raise catalog.queue.Full
    catalog._CACHE.clear()
    monkeypatch.setattr(catalog._QUEUE, "put_nowait", full)
    assert set(_names(client).values()) == {None}
    assert catalog._CACHE == {}         # not remembered as asked
    assert 0 < catalog._QUEUE.maxsize <= 100


def test_a_thread_that_cannot_start_does_not_break_the_list(
        client, fasten, monkeypatch, caplog):
    def refuse():
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(catalog, "_start_worker", refuse)
    _add("oc-1", brand_id=BRAND_A)
    for _ in range(2):
        assert _names(client, settle=False) == {"oc-1": None}
    assert caplog.text.count("thread did not start") == 1
    assert BRAND_A not in caplog.text


def test_nobody_without_the_tenants_credential_gets_a_name(
        client, fasten, monkeypatch):
    monkeypatch.setenv("READ_AUTH_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_TENANTS", TENANT)
    fasten.names[BRAND_A] = "Acme Health"
    _add("oc-mine", brand_id=BRAND_A)
    _names(client)
    _add("oc-theirs", tenant=OTHER, brand_id=BRAND_A)
    resp = client.get("/fasten/connections", headers={"X-Tenant-Id": OTHER})
    assert resp.status_code == 401
    assert "Acme" not in resp.get_data(as_text=True)
    assert set(_names(client)) == {"oc-mine"}
    assert len(fasten.asked) == 1


def test_neither_the_name_nor_the_id_reaches_the_logs_or_the_audit(
        client, fasten, caplog):
    caplog.set_level(logging.DEBUG)
    audited = AuditEventRecord.query.count()
    assert _name_of(client, fasten, "Acme Health") == "Acme Health"
    catalog._CACHE.clear()
    fasten.down = True                  # the exception text holds the id
    _names(client)
    # What urllib3 would write on a retry; we ask for none.
    logging.getLogger("urllib3.util.retry").debug(
        "Incremented /v1/bridge/catalog?brand_id=%s", BRAND_A)
    assert "ConnectionError" in caplog.text
    assert BRAND_A not in caplog.text and "Acme" not in caplog.text
    assert AuditEventRecord.query.count() == audited


def test_the_real_http_library_does_not_log_the_id(
        client, clean, monkeypatch, caplog):
    """A real request to a local server. First without the filter, to show
    that this urllib3 does write the id at DEBUG; then with it."""
    paths = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            body = json.dumps(_answer("brand_id")).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(catalog, "_FASTEN_API_BASE",
                        f"http://127.0.0.1:{server.server_port}/v1")
    caplog.set_level(logging.DEBUG)
    _add("oc-1", brand_id=BRAND_A)
    try:
        with monkeypatch.context() as unfiltered:
            unfiltered.setattr(logging.getLogger("urllib3.connectionpool"),
                               "filters", [])
            _names(client)
        assert BRAND_A in caplog.text
        caplog.clear()
        catalog._CACHE.clear()
        _names(client)
        assert _names(client) == {"oc-1": "Acme Health"}
    finally:
        server.shutdown()
        server.server_close()
    assert len(paths) == 2 and all(
        p.startswith("/v1/bridge/catalog?") and BRAND_A in p for p in paths)
    assert "Starting new HTTP connection" in caplog.text
    assert BRAND_A not in caplog.text and "Acme" not in caplog.text
