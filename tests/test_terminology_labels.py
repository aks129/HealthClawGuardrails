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

import pytest
from sqlalchemy import insert

from models import db
from r6 import terminology, terminology_labels, terminology_resolver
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


def test_a_page_names_every_code_after_a_restart(app, service):
    """MUTATION: return {} from terminology_labels.load -> red."""
    assert _load_page(app) == terminology_resolver.PER_REQUEST_MAX_LOOKUPS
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
    assert _load_page(app) == len(CODES)


def test_a_code_the_service_never_answers_for_is_given_up(app, service):
    service.down = True
    terminology_labels.later((ICD10, "L40.9"))
    terminology_labels.drain()
    assert len(service.calls) == len(terminology_resolver.WAITING_DELAYS)
    assert terminology_labels.load() == {}


def test_the_table_says_what_a_code_means_and_nothing_else():
    assert {c.name for c in TerminologyLabel.__table__.columns} == {
        "system", "code", "label", "rules"}


def _put(system, code, label, rules=terminology_labels.LABEL_RULES):
    with db.engine.begin() as connection:
        connection.execute(insert(TerminologyLabel).values(
            system=system, code=code, label=label, rules=rules))


def test_a_stored_absence_statement_is_still_refused(app, service):
    """The guard in terminology.lookup runs after the stored name is read."""
    _put(terminology.SNOMED, "987654321", "No known allergy")
    assert terminology.lookup(terminology.SNOMED, "987654321") is None


def test_a_name_from_older_naming_rules_is_asked_for_again(app, service):
    _put(ICD10, "L40.9", "Old name", rules=0)
    assert terminology.lookup(ICD10, "L40.9") == "Name of L40.9"
    terminology_labels.drain()
    assert terminology_labels.load() == {(ICD10, "L40.9"): "Name of L40.9"}


def test_storing_a_name_leaves_the_callers_work_alone(app, service,
                                                      monkeypatch):
    """#202: neither a write nor a failed one may touch the session."""
    from r6.models import R6Resource
    db.session.add(R6Resource(
        resource_type="Condition", resource_id="c1", tenant_id="t1",
        resource_json='{"resourceType":"Condition","id":"c1"}'))
    terminology_labels.later((ICD10, "L40.9"), "Psoriasis")

    def _broken(*_a):
        raise RuntimeError("write failed")

    with monkeypatch.context() as m:
        m.setattr(terminology_labels, "_save", _broken)
        terminology_labels.drain()
    assert terminology_labels.load() == {}
    db.session.commit()
    assert R6Resource.query.filter_by(tenant_id="t1").count() == 1


def _import(resource, tenant="t1"):
    from r6.fasten.ingester import _ingest_one
    assert _ingest_one(resource, tenant, source=None)[0] == "ok"
    db.session.commit()


def test_an_import_names_its_codes_before_anyone_reads_them(app, service):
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


def test_nothing_is_queued_when_lookups_are_off(app, service, monkeypatch):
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
    submits. The row they answered for is the same record; the form carries
    the name found since."""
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
    assert "Name of L40.9" in stored and "Condition/c0" in stored
