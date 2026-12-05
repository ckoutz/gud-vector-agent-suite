"""household events added on the counter screen (new table only)

Revision ID: 0050_household_display_events
Revises: 0049_household_todo_display
"""

import sqlalchemy as sa
from alembic import op

revision = "0050_household_display_events"
down_revision = "0049_household_todo_display"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_display_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "member_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="SET NULL"),
        ),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("starts", sa.String(20), nullable=False),
        sa.Column("ends", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(80), nullable=False),
        sa.Column("undone_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_table("household_display_events")
