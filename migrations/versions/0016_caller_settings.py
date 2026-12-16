"""Caller settings: caller_settings.

Revision ID: 0016_caller_settings
Revises: 0015_call_records

r6/actions/caller_settings.py. The operator's greeting and voicemail texts
for delegated calls, one row for the whole deployment. No row means the
shipped texts.
"""

from alembic import op
import sqlalchemy as sa


revision = "0016_caller_settings"
down_revision = "0015_call_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "caller_settings" in tables:
        return
    op.create_table(
        "caller_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("greeting_body", sa.String(200), nullable=True),
        sa.Column("voicemail_message", sa.String(200), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_caller_settings"),
    )


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "caller_settings" not in tables:
        return
    op.drop_table("caller_settings")
