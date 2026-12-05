"""household kitchen timers: named timers the counter screen counts down

Revision ID: 0060_household_timers
Revises: 0059_chore_rule_before_status
"""

import sqlalchemy as sa
from alembic import op

revision = "0060_household_timers"
down_revision = "0059_chore_rule_before_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_timers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("label", sa.String(40), nullable=False),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_by", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("household_timers")
