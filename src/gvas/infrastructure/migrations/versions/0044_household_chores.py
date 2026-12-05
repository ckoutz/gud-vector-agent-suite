"""household chores for the counter screen's stickies (new table only)

Revision ID: 0044_household_chores
Revises: 0043_household_reminders
"""

import sqlalchemy as sa
from alembic import op

revision = "0044_household_chores"
down_revision = "0043_household_reminders"
branch_labels = None
depends_on = None

_TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "household_chores",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "member_id", sa.Uuid(), sa.ForeignKey("scheduling_resources.id", ondelete="SET NULL")
        ),
        sa.Column("text", sa.String(120), nullable=False),
        sa.Column("created_at", _TZ, nullable=False),
        sa.Column("done_at", _TZ),
        sa.Column("done_by", sa.String(80)),
        sa.Column("removed_at", _TZ),
    )
    op.create_index("ix_household_chores_business_id", "household_chores", ["business_id"])


def downgrade() -> None:
    op.drop_index("ix_household_chores_business_id", table_name="household_chores")
    op.drop_table("household_chores")
