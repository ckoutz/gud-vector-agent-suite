"""household recurring chores: rules and who has each one on a day (new tables only)

Revision ID: 0048_household_chore_rules
Revises: 0047_household_member_text_events
"""

import sqlalchemy as sa
from alembic import op

revision = "0048_household_chore_rules"
down_revision = "0047_household_member_text_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_chore_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("text", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("people", sa.String(400), nullable=False),
        sa.Column("weekdays", sa.Integer(), nullable=False),
        sa.Column("turn", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "household_chore_days",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "rule_id",
            sa.Uuid(),
            sa.ForeignKey("household_chore_rules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column(
            "member_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="SET NULL"),
        ),
        sa.Column("note", sa.String(80), nullable=False, server_default=""),
        sa.Column("done_at", sa.DateTime(timezone=True)),
        sa.Column("done_by", sa.String(80)),
        sa.UniqueConstraint("rule_id", "day"),
    )


def downgrade() -> None:
    op.drop_table("household_chore_days")
    op.drop_table("household_chore_rules")
