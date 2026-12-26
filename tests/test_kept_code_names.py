"""Code names that outlive a deploy (#1364).

The resolver remembered names in process memory only and may make 8 lookups
in a read. So after every deploy, and in each web worker, the same page
named 8 codes, then 16, then 24. One failed lookup was also kept as "this
code has no name" until the next restart.

`reset_cache()` stands in for a restart or for the other worker: both start
with empty memory and the same database. `drain()` is the background
thread's work, done here because no thread runs under test.
"""

import json
import os
import pathlib
import threading

import flask
import pytest
from sqlalchemy import func, insert, select

from models import db
from r6 import rxnav, terminology, terminology_labels, terminology_resolver
from r6.terminology_labels import TerminologyLabel
from tests.approval_helpers import approval_headers, propose_headers

ICD10 = terminology.ICD10
CODES = [f"L{n}.9" for n in range(20, 46)]
_CANARY = "Zqcanary Patientname"


class _Service:
    """Stands in for CuratrEngine. `down` answers as it does on a timeout."""

    def __init__(self):
        self.calls, self.down = [], False

    def _lookup_code(self, system, code):
        self.calls.append(code)
        return None if self.down else {
            "valid": True, "display": f"Name of {code}"}


@pytest.fixture
def service(monkeypatch):
    service = _Service()
    monkeypatch.setenv(terminology_resolver.ENABLED_ENV, "true")
    monkeypatch.setattr(terminology_resolver, "_engine", lambda: service)
    monkeypatch.setattr(terminology_resolver.time, "sleep", lambda _s: None)
    monkeypatch.setattr(terminology_labels, "_QUEUE",
                        type(terminology_labels._QUEUE)(maxsize=5000))
    monkeypatch.setattr(terminology_labels, "_WAITING", set())
    monkeypatch.setattr(terminology_labels, "_said", set())
    terminology_resolver.reset_cache()
    yield service
    terminology_resolver.reset_cache()


@pytest.fixture
def app(tmp_path):
    """An app whose database takes more than one connection, as any real one
    does. The in-memory SQLite the suite uses by default does not."""
    from main import create_app
    url = os.environ["SQLALCHEMY_DATABASE_URI"]
    if ":memory:" in url:
        url = f"sqlite:///{tmp_path / 'labels.db'}"
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": url,
                      "LEGACY_BOOT_ON_CREATE": False})
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def _load_page(app):
    with app.test_request_context("/"):
        return sum(terminology.lookup(ICD10, c) is not None for c in CODES)


def _stored():
    """The rows, counted without load(), which reads a failure as none."""
    with db.engine.connect() as connection:
        return connection.execute(
            select(func.count()).select_from(TerminologyLabel)).scalar()


def test_a_page_names_every_code_after_a_restart(app, service):
    """MUTATION: return {} from terminology_labels.load -> red.
    MUTATION: have resolve() save the name itself -> red (a read never
    writes)."""
    assert _load_page(app) == terminology_resolver.PER_REQUEST_MAX_LOOKUPS
    assert _stored() == 0
    terminology_labels.drain()
    assert _load_page(app) == len(CODES)

    terminology_resolver.reset_cache()
    service.calls.clear()
    assert _load_page(app) == len(CODES)
    assert service.calls == []


def test_a_failed_lookup_is_not_kept_as_no_name(app, service):
    """MUTATION: return None instead of raising _NoAnswer -> red."""
    service.down = True
    assert _load_page(app) == 0
    assert len(service.calls) == 1, "an outage must cost a read one timeout"
    assert _load_page(app) == 0
    assert len(service.calls) == 1

    service.down = False
    terminology_labels.drain()
    # MUTATION: do not lift the pause in resolve_waiting -> red.
    assert terminology_resolver._PAUSED_UNTIL == {}
    assert _load_page(app) == len(CODES)


def test_no_room_for_a_second_request_is_not_an_outage(app, service,
                                                       monkeypatch):
    """MUTATION: drop the NoRoom branch in resolve() -> red. A remapped code
    late in one read stopped RxNorm names for every read for a minute."""
    concept = {"status": "Remapped", "remapped": ["2"]}
    monkeypatch.setattr(rxnav, "history", lambda code, session=None: concept)
    monkeypatch.setattr(terminology_resolver, "PER_REQUEST_MAX_LOOKUPS", 1)
    with app.test_request_context("/"):
        assert terminology_resolver.resolve(terminology.RXNORM, "1") is None
    assert terminology_resolver._PAUSED_UNTIL == {}
    assert (terminology.RXNORM, "1") in terminology_labels._WAITING


def test_a_code_the_service_never_answers_for_is_given_up(app, service):
    """MUTATION: add a try to WAITING_DELAYS -> red."""
    service.down = True
    terminology_labels.later((ICD10, "L40.9"))
    terminology_labels.drain()
    assert len(service.calls) == 3
    assert _stored() == 0


def test_the_table_says_what_a_code_means_and_nothing_else():
    assert {c.name for c in TerminologyLabel.__table__.columns} == {
        "system", "code", "label", "rules"}


def _put(system, code, label, rules=terminology_labels.LABEL_RULES):
    with db.engine.begin() as connection:
        connection.execute(insert(TerminologyLabel).values(
            system=system, code=code, label=label, rules=rules))


def test_a_stored_absence_statement_is_still_refused(app, service):
    """The guard in terminology.lookup runs after the stored name is read.
    MUTATION: drop the _ABSENCE_WORDING check there -> red."""
    _put(terminology.SNOMED, "987654321", "No known allergy")
    assert terminology.lookup(terminology.SNOMED, "987654321") is None


def test_a_name_from_older_naming_rules_is_asked_for_again(app, service):
    _put(ICD10, "L40.9", "Old name", rules=0)
    assert terminology.lookup(ICD10, "L40.9") == "Name of L40.9"
    terminology_labels.drain()
    assert terminology_labels.load() == {(ICD10, "L40.9"): "Name of L40.9"}


def test_storing_a_name_leaves_the_callers_work_alone(app, service,
                                                      monkeypatch):
    """#202: neither a write nor a failed one may touch the session.
    MUTATION: have _save execute on db.session and commit -> red."""
    from r6.models import R6Resource

    def _add(rid):
        db.session.add(R6Resource(
            resource_type="Condition", resource_id=rid, tenant_id="t1",
            resource_json=json.dumps({"resourceType": "Condition"})))

    _add("kept")
    terminology_labels.later((ICD10, "L40.9"), "Psoriasis")
    with monkeypatch.context() as m:
        m.setattr(terminology_labels, "insert", None)   # the write fails
        terminology_labels.drain()
    assert _stored() == 0
    db.session.commit()

    _add("undone")
    terminology_labels.later((ICD10, "L40.9"), "Psoriasis")
    terminology_labels.drain()
    db.session.rollback()
    assert _stored() == 1
    assert [r.id for r in R6Resource.query.filter_by(tenant_id="t1")] == [
        "kept"]


def test_a_store_that_fails_says_so_once(app, service, monkeypatch, caplog):
    """MUTATION: log the first failure at DEBUG -> red."""
    monkeypatch.setattr(terminology_labels, "insert", None)
    for code in ("L40.9", "L41.9"):
        terminology_labels.later((ICD10, code), "Name")
    with caplog.at_level("WARNING"):
        terminology_labels.drain()
    assert [r.getMessage() for r in caplog.records] == [
        "code name not stored (TypeError)"]


def test_a_code_another_worker_stored_first_is_no_failure(
        app, service, monkeypatch, caplog):
    """MUTATION: drop the IntegrityError branch in _finish -> red."""
    from sqlalchemy.exc import IntegrityError

    saves = []

    def _taken(*_a):
        saves.append(1)
        raise IntegrityError("", {}, Exception())

    monkeypatch.setattr(terminology_labels, "_save", _taken)
    terminology_labels.later((ICD10, "L40.9"), "Name")
    with caplog.at_level("WARNING"):
        terminology_labels.drain()
    assert caplog.records == [] and len(saves) == 1


def test_a_fault_of_ours_in_the_thread_is_not_taken_for_an_outage(
        app, service, monkeypatch, caplog):
    """MUTATION: drop the _say in resolve_waiting -> red."""
    monkeypatch.setattr(service, "_lookup_code", None)
    terminology_labels.later((ICD10, "L40.9"))
    with caplog.at_level("WARNING"):
        terminology_labels.drain()
    assert [r.getMessage() for r in caplog.records] == [
        "code name lookup failed (TypeError)"]


@pytest.mark.parametrize("system,code", [
    (ICD10, _CANARY), (terminology.LOINC, _CANARY), (terminology.LOINC, "718"),
    (terminology.SNOMED, "12"), (terminology.RXNORM, "x")])
def test_what_is_not_shaped_like_a_code_is_never_sent(
        app, service, monkeypatch, system, code):
    """MUTATION: drop the well_formed check in resolve -> red."""
    # RxNorm goes to rxnav, not through the stand-in service.
    monkeypatch.setattr(rxnav, "fetch", lambda code, **_k:
                        service.calls.append(code))
    with app.test_request_context("/"):
        assert terminology_resolver.resolve(system, code) is None
    assert service.calls == [] and terminology_resolver._PAUSED_UNTIL == {}


def test_a_full_queue_drops_the_code_and_does_not_block(app, service,
                                                        monkeypatch):
    """MUTATION: note the code as waiting when the queue is full -> red."""
    monkeypatch.setattr(terminology_labels, "_QUEUE",
                        type(terminology_labels._QUEUE)(maxsize=1))
    terminology_labels.later((ICD10, "L40.9"))
    terminology_labels.later((ICD10, "L41.9"))
    assert terminology_labels._WAITING == {(ICD10, "L40.9")}


def _threads():
    return [t for t in threading.enumerate() if t.name == "terminology-labels"]


def test_only_an_app_we_made_for_real_use_starts_the_thread(service):
    """MUTATION: drop the KEEP_CODE_NAMES_THREAD check in _start -> red. A
    bare Flask app in some other test would reach the network."""
    with flask.Flask(__name__).test_request_context("/"):
        terminology_labels.later((ICD10, "L40.9"))
    assert not terminology_labels._QUEUE.empty()
    assert _threads() == []


@pytest.mark.parametrize("testing", [True, False])
def test_create_app_turns_the_thread_on_for_real_use(tmp_path, testing):
    """MUTATION: drop the setting in create_app -> red. Without it no name
    is ever kept, and nothing says so."""
    from main import create_app
    app = create_app({"TESTING": testing, "LEGACY_BOOT_ON_CREATE": False,
                      "SQLALCHEMY_DATABASE_URI":
                      f"sqlite:///{tmp_path / 'flag.db'}"})
    assert app.config["KEEP_CODE_NAMES_THREAD"] is not testing


def test_the_thread_names_and_stores_a_waiting_code(app, service):
    app.config.update(TESTING=False, KEEP_CODE_NAMES_THREAD=True)
    terminology_labels.later((ICD10, "L40.9"))
    [thread] = _threads()
    terminology_labels._QUEUE.put(None)
    thread.join(10)
    assert not thread.is_alive()
    assert terminology_labels.load() == {(ICD10, "L40.9"): "Name of L40.9"}


def test_the_migrated_widths_fit_what_is_stored(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect
    root = pathlib.Path(__file__).resolve().parents[1]
    url = f"sqlite:///{tmp_path / 'widths.db'}"
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["database_url"] = url
    command.upgrade(config, "head")
    engine = create_engine(url)
    widths = {c["name"]: getattr(c["type"], "length", None)
              for c in inspect(engine).get_columns("terminology_labels")}
    engine.dispose()
    t = terminology_labels
    assert widths == {"system": t.SYSTEM_MAX, "code": t.CODE_MAX,
                      "label": t.LABEL_MAX, "rules": None}
    assert max(map(len, t._SHAPES)) <= t.SYSTEM_MAX
    assert t.CODE_MAX >= 18   # the longest code a shape allows, a SNOMED id


def _import(resource, tenant="t1"):
    from r6.fasten.ingester import _ingest_one
    assert _ingest_one(resource, tenant, source=None)[0] == "ok"
    db.session.commit()


def test_an_import_names_its_codes_before_anyone_reads_them(app, service):
    """MUTATION: drop the _SHAPES check in later() -> red: the free text is
    asked about."""
    _import({"resourceType": "Condition", "id": "c1", "code": {
        "text": _CANARY, "coding": [
            {"system": ICD10, "code": "L40.9", "display": _CANARY},
            {"system": ICD10, "code": "I10"},          # in our own table
            {"system": ICD10, "code": _CANARY},        # free text
            {"system": "urn:local", "code": "L41.9"},  # not a public system
            {"system": terminology.SNOMED, "code": "716186003"}]}})
    assert service.calls == [], "an import must not wait for names"
    terminology_labels.drain()
    assert service.calls == ["L40.9"]
    assert terminology_labels.load() == {(ICD10, "L40.9"): "Name of L40.9"}


def test_an_import_does_not_fail_over_a_name(app, service, monkeypatch):
    """MUTATION: drop the try in name_soon -> red."""
    monkeypatch.setattr(terminology_labels, "later", None)
    _import({"resourceType": "Condition", "id": "c1", "code": {
        "coding": [{"system": ICD10, "code": "L40.9"}]}})


def test_nothing_is_queued_when_lookups_are_off(app, service, monkeypatch):
    """MUTATION: drop the enabled() check in name_soon -> red."""
    monkeypatch.delenv(terminology_resolver.ENABLED_ENV)
    _import({"resourceType": "Condition", "id": "c1", "code": {
        "coding": [{"system": ICD10, "code": "L40.9"}]}})
    assert terminology_labels._QUEUE.empty()


# --- the intake review --------------------------------------------------------

def _staged_review(client, headers, conditions, other=()):
    from r6.models import R6Resource
    records = [{"resourceType": "Patient", "id": "p1",
                "birthDate": "1970-01-01"}] + [
        {"resourceType": "Condition", "id": f"c{n}",
         "subject": {"reference": "Patient/p1"},
         "code": {"coding": [{"system": ICD10, "code": code}]}}
        for n, code in enumerate(conditions)] + list(other)
    for record in records:
        db.session.add(R6Resource(
            resource_type=record["resourceType"], resource_id=record["id"],
            tenant_id=headers["X-Tenant-Id"],
            resource_json=json.dumps(record)))
    db.session.commit()
    proposed = client.post("/r6/actions/propose", headers=propose_headers(
        headers), json={"kind": "form-fill", "payload": {
            "to": "Intake portal", "questionnaire": "healthclaw-intake",
            "body": "new patient intake form"}})
    action_id = proposed.get_json()["id"]
    assert client.post(f"/r6/actions/{action_id}/commit", headers=headers
                       ).status_code == 202
    return f"/r6/actions/{action_id}/review", action_id


def test_the_first_review_page_after_a_deploy_names_every_row(
        app, service, client, auth_headers):
    """MUTATION: drop settle_names() from _draft_qr -> red."""
    url, _ = _staged_review(client, auth_headers, CODES)
    page = client.get(url, headers=auth_headers).get_data(as_text=True)
    assert [c for c in CODES if f"Name of {c}" not in page] == []


def test_the_review_page_stops_asking_when_its_time_is_up(app, service,
                                                          monkeypatch):
    """MUTATION: raise SETTLE_BUDGET_SECONDS -> red."""
    now = [1000.0]
    monkeypatch.setattr(terminology_resolver.time, "monotonic",
                        lambda: now[0])
    real = service._lookup_code

    def _slow(system, code):
        now[0] += 1.5
        return real(system, code)

    monkeypatch.setattr(service, "_lookup_code", _slow)
    with app.test_request_context("/"):
        terminology_resolver.settle_names()
        for code in CODES:
            terminology.lookup(ICD10, code)
    assert len(service.calls) == 3   # begun at 0, 1.5 and 3 of 4 seconds


def test_records_the_form_does_not_list_never_use_up_the_time(
        app, service, client, auth_headers, monkeypatch):
    """MUTATION: read Observation first in _CONTENT_TYPES -> red."""
    monkeypatch.setattr(terminology_resolver, "SETTLE_MAX_LOOKUPS", 5)
    readings = [
        {"resourceType": "Observation", "id": f"o{n}", "status": "final",
         "subject": {"reference": "Patient/p1"},
         "code": {"coding": [{"system": ICD10, "code": code}]}}
        for n, code in enumerate(CODES)]
    url, _ = _staged_review(client, auth_headers, ["M10.9"], readings)
    page = client.get(url, headers=auth_headers).get_data(as_text=True)
    assert "Name of M10.9" in page


def test_a_name_found_after_the_page_was_shown_does_not_lose_the_answers(
        app, service, client, auth_headers):
    """The service is down when the page is shown and back when the person
    submits. The row they answered for is the same record. Whether the form
    may carry a name they did not see is the owner's to decide (#1367), so
    it is not asserted here."""
    from r6.models import R6Resource
    service.down = True
    url, action_id = _staged_review(client, auth_headers, ["L40.9"])
    page = client.get(url, headers=auth_headers).get_data(as_text=True)
    assert "Name of" not in page

    service.down = False
    terminology_labels.drain()
    answer = client.post(
        url, json={"nka": True, "condition-0": "confirm"},
        headers=approval_headers(app, auth_headers, action_id))
    assert answer.status_code == 200, answer.get_data(as_text=True)
    stored = R6Resource.query.filter_by(
        resource_type="QuestionnaireResponse").one().resource_json
    assert "Condition/c0" in stored
