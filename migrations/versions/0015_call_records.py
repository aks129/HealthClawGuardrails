"""Delegated call records: call_records.

Revision ID: 0015_call_records
Revises: 0014_delegation_facts

r6/actions/call_records.py. What a delegated call's provider reported when
it ended, one row per action. Purged with the tenant.
"""

from alembic import op
import sqlalchemy as sa


revision = "0015_call_records"
down_revision = "0014_delegation_facts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "call_records" in tables:
        return
    op.create_table(
        "call_records",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("action_id", sa.String(64), nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_ref", sa.String(128), nullable=True),
        sa.Column("disposition", sa.String(32), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("duration_s", sa.Integer(), nullable=True),
        sa.Column("transcript_json", sa.Text(), nullable=False),
        sa.Column("outcome_json", sa.Text(), nullable=False),
        sa.Column("flags_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_call_records"),
        sa.UniqueConstraint("action_id", name="uq_call_records_action_id"),
    )
    op.create_index("ix_call_records_tenant_id", "call_records",
                    ["tenant_id"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "call_records" not in tables:
        return
    op.drop_index("ix_call_records_tenant_id", table_name="call_records")
    op.drop_table("call_records")
