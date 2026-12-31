"""Household: who a kitchen timer texts when it ends, sent once each

Revision ID: 0090_household_timer_texts
Revises: 0089_household_connector
"""

import sqlalchemy as sa
from alembic import op

revision = "0090_household_timer_texts"
down_revision = "0089_household_connector"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_timer_texts",
        sa.Column(
            "timer_id",
            sa.Uuid(),
            sa.ForeignKey("household_timers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "member_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("outcome", sa.String(20), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_household_timer_texts_member_at", "household_timer_texts", ["member_id", "at"]
    )


def downgrade() -> None:
    op.drop_index("ix_household_timer_texts_member_at", "household_timer_texts")
    op.drop_table("household_timer_texts")
