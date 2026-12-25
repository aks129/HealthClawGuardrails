"""An export that came back with nothing in it still finishes.

The success webhook used to be dropped when it listed no download links, so
no job was made. A client that polls job status then read "not started" and
waited for good. These deliveries go through the real signature check, in the
envelope of a live delivery (tests/test_fasten_webhook_shape.py).
"""
import base64
import hashlib
import hmac
import json
import time

import pytest

from models import db
from r6.fasten import reaper, routes
from r6.fasten.ingester import stream_ingest
from r6.fasten.models import FastenConnection, FastenJob, TenantClosure
from r6.models import AuditEventRecord
from r6.stepup import generate_step_up_token

KEY = b"synthetic-webhook-key"
TENANT, ORG, TASK = "empty-export-t", "oc-empty", "task-empty"
LINKS = [{"content_type": "application/fhir+ndjson", "export_type": "jsonl",
          "url": "https://export.invalid/x.jsonl"}]
#: The `stats` of Fasten's documented example of this event, shortened:
#: https://docs.connect.fastenhealth.com/webhooks/events (read 2026-12-25).
DOCUMENTED_STATS = {"total_resources": 12, "total_by_resource_type": {
    "AllergyIntolerance": 1, "Condition": 7, "Patient": 1}}


@pytest.fixture
def runs(app, client, monkeypatch):
    """A registered connection; the ingest runs inline. Yields the links of
    each ingest that started."""
    monkeypatch.setenv("FASTEN_WEBHOOK_SECRET",
                       "whsec_" + base64.b64encode(KEY).decode())
    assert client.post("/fasten/connections", headers={"X-Tenant-Id": TENANT},
                       json={"org_connection_id": ORG,
                             "platform_type": "epic"}).status_code == 201
    started = []

    def launch(job_id, links, tenant_id, task_id):
        started.append(links)
        if not links:   # with links the job stays as the test sets it
            stream_ingest(app, job_id, links, tenant_id)

    monkeypatch.setattr(routes, "_launch_ingest", launch)
    return started


def _deliver(client, kind="success", key=KEY, **fields):
    data = {"org_connection_id": ORG, "task_id": TASK, **fields}
    body = json.dumps({"api_mode": "live", "date": "2026-07-07T23:31:09Z",
                       "id": "evt-1", "type": f"patient.ehi_export_{kind}",
                       "data": {k: v for k, v in data.items()
                                if v is not ...}})
    ts = str(int(time.time()))
    sig = base64.b64encode(hmac.new(key, f"m1.{ts}.{body}".encode(),
                                    hashlib.sha256).digest()).decode()
    return client.post("/fasten/webhook", data=body, headers={
        "webhook-id": "m1", "webhook-timestamp": ts,
        "webhook-signature": "v1," + sig}).status_code


def _jobs():
    db.session.expire_all()
    return [(j.task_id, j.status, j.ingested_resources, j.failure_reason)
            for j in FastenJob.query.order_by(FastenJob.id)]


def _job(**fields):
    db.session.add(FastenJob(**{"task_id": TASK, "org_connection_id": ORG,
                                "tenant_id": TENANT, **fields}))
    db.session.commit()


EMPTY = [(TASK, "complete", 0, None)]


@pytest.mark.parametrize("fields", [
    {"download_links": []},
    {"download_links": None},
    {"download_links": [], "stats": {"total_resources": 0}},
], ids=["empty-list", "null", "empty-list-and-zero-total"])
def test_an_empty_export_is_a_finished_job(client, runs, fields):
    """MUTATION: drop the empty export with the malformed ones again."""
    assert _deliver(client, **fields) == 200
    assert _jobs() == EMPTY
    read = client.get("/fasten/jobs", headers={
        "X-Tenant-Id": TENANT,
        "X-Step-Up-Token": generate_step_up_token(TENANT)}).get_json()["jobs"]
    assert [(j["status"], j["ingested_resources"]) for j in read] == [
        ("complete", 0)]


def test_the_audit_rows_hold_an_id_and_counts_only(client, runs):
    """MUTATION: put a field of the payload in the audit detail."""
    _deliver(client, download_links=[], note="Synthetic Person, diabetes")
    rows = AuditEventRecord.query.filter(
        AuditEventRecord.tenant_id == TENANT,
        AuditEventRecord.event_type.like("fasten_import%")).order_by(
        AuditEventRecord.recorded).all()
    assert [(r.event_type, r.outcome, r.detail) for r in rows] == [
        ("fasten_import_start", "success", f"job={TASK} links=0"),
        ("fasten_import_complete", "success",
         f"job={TASK} ingested=0 skipped=0 refused=0 failed=0")]


def test_a_repeat_changes_nothing_and_nothing_retries_it(
        client, runs, monkeypatch):
    """MUTATION: re-run a finished empty job when the event repeats."""
    for _ in range(3):
        assert _deliver(client, download_links=[]) == 200
    assert _jobs() == EMPTY and runs == [[]]

    monkeypatch.setenv("FASTEN_PUBLIC_KEY", "public_x")
    monkeypatch.setenv("FASTEN_PRIVATE_KEY", "private_x")
    monkeypatch.setattr(reaper, "ZOMBIE_MIN_AGE", -reaper.ZOMBIE_MIN_AGE)
    monkeypatch.setattr(reaper, "trigger_ehi_export", lambda *a: pytest.fail(
        "asked for a fresh export"))
    assert reaper.reap_zombie_jobs() == 0
    assert client.post(f"/fasten/jobs/{TASK}/retry", headers={
        "X-Tenant-Id": TENANT,
        "X-Step-Up-Token": generate_step_up_token(TENANT)}).status_code == 409
    assert _jobs() == EMPTY


@pytest.mark.parametrize("status,count,reason", [
    ("complete", 12, None), ("ingesting", 12, None), ("pending", 0, None),
    ("failed", 0, "http error")])
def test_an_empty_event_never_replaces_an_export_that_had_links(
        client, runs, status, count, reason):
    """MUTATION: let an empty event reset a job that has links."""
    _job(status=status, ingested_resources=count, failure_reason=reason,
         download_links_json=json.dumps(["https://export.invalid/x.jsonl"]))
    assert _deliver(client, download_links=[]) == 200
    assert _jobs() == [(TASK, status, count, reason)] and runs == []


def test_an_empty_event_leaves_another_export_alone(client, runs):
    """MUTATION: find the existing job by its connection, not its task."""
    _job(task_id="task-old", status="complete", ingested_resources=12)
    _deliver(client, download_links=[])
    assert _jobs() == [("task-old", "complete", 12, None)] + EMPTY


def test_a_job_waiting_for_a_fresh_export_is_finished_by_an_empty_one(
        client, runs):
    """The boot reaper leaves a pending job with no links.
    MUTATION: ignore an empty event for every existing job."""
    _job(status="pending")
    _deliver(client, download_links=[])
    assert _jobs() == EMPTY


def test_links_that_come_later_for_the_same_export_are_imported(client, runs):
    """MUTATION: skip every complete job, the empty one too."""
    _deliver(client, download_links=[])
    _deliver(client, download_links=LINKS)
    assert _jobs() == [(TASK, "pending", 0, None)]
    assert runs == [[], ["https://export.invalid/x.jsonl"]]


def test_links_run_a_failed_export_again(client, runs):
    """MUTATION: skip a failed job as if it were complete."""
    _job(status="failed", failure_reason="http error")
    _deliver(client, download_links=LINKS)
    assert _jobs() == [(TASK, "pending", 0, None)]
    assert runs == [["https://export.invalid/x.jsonl"]]


def test_a_link_in_the_deprecated_field_is_still_a_link(client, runs):
    """MUTATION: call an event empty without looking at `download_link`."""
    _job(status="pending",
         download_links_json=json.dumps(["https://export.invalid/old"]))
    _deliver(client, download_links=[],
             download_link="https://export.invalid/new")
    assert _jobs() == [(TASK, "pending", 0, None)]
    assert runs == [["https://export.invalid/new"]]


@pytest.mark.parametrize("rescue", ["retry", "reaper"])
def test_a_stopped_empty_import_is_picked_up(client, runs, monkeypatch, rescue):
    """A repeat of the event does not restart it; these two do.
    MUTATION: refuse a retry whose stored list of links is empty."""
    _job(status="downloading", download_links_json="[]")
    _deliver(client, download_links=[])
    assert _jobs() == [(TASK, "downloading", 0, None)] and runs == []
    if rescue == "retry":
        assert client.post(f"/fasten/jobs/{TASK}/retry", headers={
            "X-Tenant-Id": TENANT, "X-Step-Up-Token":
                generate_step_up_token(TENANT)}).status_code == 202
    else:
        monkeypatch.setenv("FASTEN_PUBLIC_KEY", "public_x")
        monkeypatch.setenv("FASTEN_PRIVATE_KEY", "private_x")
        monkeypatch.setattr(reaper, "ZOMBIE_MIN_AGE", -reaper.ZOMBIE_MIN_AGE)
        monkeypatch.setattr(reaper, "trigger_ehi_export",
                            lambda *a: {"task_id": TASK})
        assert reaper.reap_zombie_jobs() == 1
        _deliver(client, download_links=[])
    assert _jobs() == EMPTY


@pytest.mark.parametrize("fields", [
    {"download_links": ...}, {"download_links": {}}, {"download_links": ""},
    {"download_links": [{}]}, {"download_links": [{"url": ""}]},
    {"download_links": [], "task_id": ...},
    {"download_links": [], "task_id": {"a": 1}},
    {"download_links": [], "org_connection_id": ...},
    {"download_links": [], "org_connection_id": "oc-unknown"},
    {"download_links": [], "stats": DOCUMENTED_STATS},
    {"download_links": [], "stats": {
        "total_resources": DOCUMENTED_STATS["total_resources"]}},
    {"download_links": [], "stats": {
        "total_by_resource_type":
            DOCUMENTED_STATS["total_by_resource_type"]}},
], ids=["no-field", "object", "text", "entry-without-url", "blank-url",
        "no-task", "task-not-text", "no-connection", "unknown-connection",
        "stats-count-records", "total-only-counts-records",
        "types-count-records"])
def test_a_malformed_event_records_nothing(client, runs, fields):
    """MUTATION: treat any event without a usable link as empty."""
    assert _deliver(client, **fields) == 200
    assert _jobs() == [] and runs == []


def test_an_unsigned_event_records_nothing(client, runs):
    """MUTATION: skip the signature check."""
    assert _deliver(client, key=b"someone-else", download_links=[]) == 401
    assert _jobs() == [] and runs == []


def test_a_failed_export_still_reads_failed(client, runs):
    """The reason is the one Fasten documents for no records in TEFCA mode.
    An empty success after it does not turn it into a finish.
    MUTATION: let an empty event reset a failed job."""
    _deliver(client, "failed", failure_reason="tefca_no_documents_found")
    failed = [(TASK, "failed", 0, "tefca_no_documents_found")]
    assert _jobs() == failed
    _deliver(client, download_links=[])
    assert _jobs() == failed and runs == []


@pytest.mark.parametrize("how", ["closed", "revoked"])
def test_an_empty_export_after_access_ended_makes_no_job(client, runs, how):
    """MUTATION: finish an empty export before the access check."""
    if how == "closed":
        db.session.add(TenantClosure(tenant_id=TENANT))
    else:
        FastenConnection.query.filter_by(
            org_connection_id=ORG).one().connection_status = "revoked"
    db.session.commit()
    assert _deliver(client, download_links=[]) == 200
    assert _jobs() == [] and runs == []
    assert AuditEventRecord.query.filter_by(
        tenant_id=TENANT, event_type="fasten_import_refused").count() == 1


@pytest.mark.parametrize("stats", [..., {"total_resources": 0}],
                         ids=["no-count", "counted-zero"])
def test_a_linked_chat_is_told_only_what_was_seen(
        client, runs, monkeypatch, stats):
    """MUTATION: send the ordinary import message for an empty export."""
    sent = []
    monkeypatch.setattr("r6.telegram_push.notify_tenant",
                        lambda tenant, text: sent.append((tenant, text)))
    _deliver(client, download_links=[], stats=stats)
    assert sent == [(TENANT, "*Import finished*\nNo records came through from "
                             "your health system this time. That doesn't mean "
                             "you have none.")]


@pytest.mark.parametrize("stats,line", [
    (..., "no links, and no count to check"),
    ("12", "no links, and no count to check"),
    *[({"total_resources": bad, "total_by_resource_type": {"Condition": bad}},
       "no links, and no count to check")
      for bad in ("", "n/a", "0", "12", -1, 1.5, True, None, [7])],
    ({"total_resources": "n/a", "total_by_resource_type": {"Condition": 7}},
     "no links, but stats count records"),
    ({"total_resources": 7, "total_by_resource_type": {"Condition": "n/a"}},
     "no links, but stats count records"),
    ({"total_resources": 0, "total_by_resource_type": {"Condition": "n/a"}},
     None),
    ({"total_resources": 0}, None),
    ({"total_by_resource_type": {"Condition": 0}}, None),
    (DOCUMENTED_STATS, "no links, but stats count records"),
], ids=["missing", "not-an-object", "blank", "n/a", "text-0", "text-12",
        "negative", "decimal", "true", "null", "list", "type-counted",
        "total-counted", "zero-beside-unreadable", "zero", "zero-by-type",
        "counted"])
def test_the_log_says_once_when_the_count_is_absent_or_disagrees(
        client, runs, caplog, stats, line):
    """MUTATION: say nothing when there was no count; log a counted export as
    missing fields too; or read text, a negative, a decimal or True as a
    count."""
    _deliver(client, download_links=[], stats=stats)
    said = [r.getMessage() for r in caplog.records
            if r.name == "r6.fasten.routes" and r.levelname == "WARNING"]
    assert said == ([f"Fasten export_success: {line}"] if line else [])
    assert len(_jobs()) == (0 if line and "but stats" in line else 1)
