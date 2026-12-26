"""Code names kept across restarts: terminology_labels.

Revision ID: 0017_terminology_labels
Revises: 0016_caller_settings

r6/terminology_labels.py. What a terminology service calls a code. No
tenant, patient, count or date: a row says what a code means, never who has
it or when it was seen.
"""

from alembic import op
import sqlalchemy as sa


revision = "0017_terminology_labels"
down_revision = "0016_caller_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "terminology_labels" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "terminology_labels",
        sa.Column("system", sa.String(128), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("label", sa.String(512), nullable=False),
        sa.Column("rules", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint(
            "system", "code", name="pk_terminology_labels"),
    )


def downgrade() -> None:
    if "terminology_labels" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("terminology_labels")
