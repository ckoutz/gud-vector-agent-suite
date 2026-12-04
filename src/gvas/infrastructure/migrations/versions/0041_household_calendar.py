"""household calendar (counter display, step 1): outside links can copy
events for display, a read-only copy of those events, and household members

Revision ID: 0041_household_calendar
Revises: 0040_scheduling_team
"""

import sqlalchemy as sa
from alembic import op

revision = "0041_household_calendar"
down_revision = "0040_scheduling_team"
branch_labels = None
depends_on = None

_TZ = sa.DateTime(timezone=True)
LINKS = "scheduling_external_links"


def upgrade() -> None:
    op.add_column(
        LINKS, sa.Column("read_events", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(LINKS, sa.Column("read_calendar_id", sa.String(255)))
    op.create_table(
        "scheduling_external_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "link_id",
            sa.Uuid(),
            sa.ForeignKey(f"{LINKS}.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_id", sa.String(1024), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("all_day", sa.Boolean(), nullable=False),
        sa.Column("starts_on", sa.Date()),
        sa.Column("ends_on", sa.Date()),
        sa.Column("starts_at", _TZ),
        sa.Column("ends_at", _TZ),
    )
    op.create_index(
        "ix_scheduling_external_events_link_id", "scheduling_external_events", ["link_id"]
    )
    op.create_table(
        "household_members",
        sa.Column(
            "resource_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("is_group", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("ring_rank", sa.Integer(), nullable=False),
        sa.Column("work_blocks", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_household_members_business_id", "household_members", ["business_id"])


def downgrade() -> None:
    op.drop_index("ix_household_members_business_id", table_name="household_members")
    op.drop_table("household_members")
    op.drop_index("ix_scheduling_external_events_link_id", table_name="scheduling_external_events")
    op.drop_table("scheduling_external_events")
    op.drop_column(LINKS, "read_calendar_id")
    op.drop_column(LINKS, "read_events")
