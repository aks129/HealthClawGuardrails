"""AuditEvents carry the W3C trace id of the request that wrote them.

An agent run under an observability platform has a trace. The audit rows its
reads and writes leave in HealthClaw have, until now, nothing to join them to
it. The platform sends `traceparent`; HealthClaw stores the 32-hex trace id on
the row (`audit_events.trace_id`, migration 0015).

What is pinned here, one property per test:

* a well-formed header is stored, as the trace id only;
* anything else is ignored: the request still succeeds and the column is
  null, so the header cannot fail a request or put text in an audit row;
* the column is not a second copy in `detail` (PHI-free `detail` is a rule of
  its own, and the id is not free text);
* the append-only triggers survive the migration that adds the column;

Not covered: that a real OpenTelemetry SDK or Agent Manager sends this header
to HealthClaw. The live check is in the PR text.

Synthetic data only.
"""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text

from r6.models import AuditEventRecord
from r6.trace_context import parse_traceparent, valid_traceparent
from tests.test_database_migrations import (
    _audit_statements_refused, _config, _insert_audit_row)

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"
GOOD = f"00-{TRACE}-{SPAN}-01"


def _read(client, tenant_headers, **extra):
    return client.get("/r6/fhir/Patient", headers={**tenant_headers, **extra})


def _traces(tenant_id):
    return [r.trace_id for r in AuditEventRecord.query.filter_by(
        tenant_id=tenant_id).order_by(AuditEventRecord.recorded).all()]


def test_a_read_with_a_traceparent_records_its_trace_id(
        client, tenant_headers, tenant_id):
    """MUTATION: drop trace_id=current_trace_id() in _new_audit_event -> red."""
    resp = _read(client, tenant_headers, traceparent=GOOD)
    assert resp.status_code == 200
    traces = _traces(tenant_id)
    assert traces and set(traces) == {TRACE}


def test_a_read_without_one_records_none(client, tenant_headers, tenant_id):
    assert _read(client, tenant_headers).status_code == 200
    traces = _traces(tenant_id)
    assert traces and set(traces) == {None}


@pytest.mark.parametrize("header", [
    "",
    "not-a-traceparent",
    f"00-{TRACE.upper()}-{SPAN}-01",           # the spec says lowercase hex
    f"00-{'0' * 32}-{SPAN}-01",                # all-zero trace id
    f"00-{TRACE}-{'0' * 16}-01",               # all-zero parent id
    f"ff-{TRACE}-{SPAN}-01",                   # version ff is invalid
    f"01-{TRACE}-{SPAN}-01",                   # a version we do not parse
    f"00-{TRACE}-{SPAN}",                      # missing flags
    f"00-{TRACE[:-1]}-{SPAN}-01",              # short trace id
    f"00-{TRACE}-{SPAN}-01-extra",
    f"00-{TRACE}-{SPAN}-01; DROP TABLE audit_events",
    "00-" + "a" * 5000,
])
def test_a_malformed_traceparent_is_ignored_not_an_error(
        client, tenant_headers, tenant_id, header):
    """The header is caller-controlled. It must neither fail the request nor
    reach the audit row. MUTATION: replace the fullmatch in parse_traceparent
    with a prefix match -> the `-extra` and `; DROP` cases go red."""
    resp = _read(client, tenant_headers, traceparent=header)
    assert resp.status_code == 200
    assert set(_traces(tenant_id)) == {None}


def test_the_trace_id_is_not_copied_into_the_detail_text(
        client, tenant_headers, tenant_id):
    _read(client, tenant_headers, traceparent=GOOD)
    for row in AuditEventRecord.query.filter_by(tenant_id=tenant_id).all():
        assert TRACE not in (row.detail or "")
        assert SPAN not in (row.detail or "")


def test_only_the_trace_id_is_kept_not_the_parent_span_or_flags(
        client, tenant_headers, tenant_id):
    _read(client, tenant_headers, traceparent=GOOD)
    row = AuditEventRecord.query.filter_by(tenant_id=tenant_id).first()
    assert row.trace_id == TRACE and len(row.trace_id) == 32


def test_the_fhir_projection_shows_the_trace_id_only_when_there_is_one(
        client, tenant_headers, tenant_id):
    _read(client, tenant_headers, traceparent=GOOD)
    _read(client, tenant_headers)
    with_trace = AuditEventRecord.query.filter_by(
        tenant_id=tenant_id, trace_id=TRACE).first().to_fhir_json()
    without = AuditEventRecord.query.filter_by(
        tenant_id=tenant_id, trace_id=None).first().to_fhir_json()
    assert with_trace["extension"] == [{
        "url": "https://healthclaw.io/fhir/StructureDefinition/audit-trace-id",
        "valueString": TRACE}]
    assert "extension" not in without


def test_trace_context_parsing_is_pure():
    assert parse_traceparent(GOOD) == (TRACE, SPAN)
    assert valid_traceparent(f"  {GOOD} ") == GOOD
    assert valid_traceparent(None) is None
    assert valid_traceparent(42) is None


# --- the migration ------------------------------------------------------------

def test_the_migration_adds_the_column_and_keeps_the_append_only_triggers(
        tmp_path):
    """On SQLite a batch alter rebuilds audit_events and drops the 0009
    triggers; 0015 uses ADD COLUMN so they stay. MUTATION: rebuild the table
    in 0015 (batch_alter_table(..., recreate="always")) -> UPDATE/DELETE are
    allowed again -> red."""
    url = f"sqlite:///{tmp_path / 'trace.db'}"
    config = _config(url)
    engine = create_engine(url)

    command.upgrade(config, "0014_delegation_facts")
    _insert_audit_row(engine, "evt-before")
    command.upgrade(config, "head")

    columns = {c["name"]: c for c in inspect(engine).get_columns("audit_events")}
    assert columns["trace_id"]["nullable"] is True
    assert columns["trace_id"]["type"].length == 32
    assert "ix_audit_events_trace_id" in {
        i["name"] for i in inspect(engine).get_indexes("audit_events")}
    with engine.connect() as connection:       # no backfill
        assert connection.execute(text(
            "SELECT trace_id FROM audit_events WHERE id = 'evt-before'"
        )).scalar_one() is None
    assert _audit_statements_refused(engine, "evt-before") == {
        "UPDATE": True, "DELETE": True}

    command.upgrade(config, "head")             # re-run is a no-op
    command.downgrade(config, "0014_delegation_facts")
    assert "trace_id" not in {
        c["name"] for c in inspect(engine).get_columns("audit_events")}
    command.upgrade(config, "head")
    assert _audit_statements_refused(engine, "evt-before") == {
        "UPDATE": True, "DELETE": True}
    engine.dispose()


def test_the_orm_model_and_the_migrated_schema_agree(tmp_path):
    url = f"sqlite:///{tmp_path / 'agree.db'}"
    command.upgrade(_config(url), "head")
    engine = create_engine(url)
    migrated = {c["name"] for c in inspect(engine).get_columns("audit_events")}
    assert migrated == {c.name for c in AuditEventRecord.__table__.columns}
    engine.dispose()
