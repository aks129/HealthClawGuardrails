"""Record the W3C trace id on AuditEvents: audit_events.trace_id.

Revision ID: 0015_audit_trace_id
Revises: 0014_delegation_facts

A request that carries a `traceparent` header writes that trace's 32-hex id
on the AuditEvents it causes, so audit rows match the traces of the agent
runs behind them (r6/trace_context.py). Nullable with no backfill: earlier
rows were written without one.

The column is added with plain ADD COLUMN, not a table rebuild. On SQLite a
batch alter that rebuilds the table drops the append-only triggers installed
by 0009 (see that revision's note); ADD COLUMN does not touch them, and
tests/test_audit_trace_id.py checks they are still there.
"""

from alembic import op
import sqlalchemy as sa


revision = "0015_audit_trace_id"
down_revision = "0014_delegation_facts"
branch_labels = None
depends_on = None

_INDEX = "ix_audit_events_trace_id"


def _columns():
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("audit_events")}


def upgrade() -> None:
    if "trace_id" in _columns():
        return
    op.add_column("audit_events", sa.Column("trace_id", sa.String(32), nullable=True))
    op.create_index(_INDEX, "audit_events", ["trace_id"])


def downgrade() -> None:
    if "trace_id" not in _columns():
        return
    op.drop_index(_INDEX, table_name="audit_events")
    op.drop_column("audit_events", "trace_id")
