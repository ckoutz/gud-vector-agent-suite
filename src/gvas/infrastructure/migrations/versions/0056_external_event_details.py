"""outside events keep their location and description (the screen's detail card);
the screen's edits and deletes are logged

Revision ID: 0056_external_event_details
Revises: 0055_household_screen_settings
"""

import sqlalchemy as sa
from alembic import op

revision = "0056_external_event_details"
down_revision = "0055_household_screen_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("scheduling_external_events", sa.Column("location", sa.String(1024)))
    op.add_column("scheduling_external_events", sa.Column("description", sa.Text()))
    op.create_table(
        "household_display_event_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "member_id", sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="SET NULL"),
        ),
        sa.Column("external_id", sa.String(1024), nullable=False),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_by", sa.String(80), nullable=False),
    )  # fmt: skip
    op.create_index(
        "ix_household_display_event_changes_business_id",
        "household_display_event_changes", ["business_id"],
    )  # fmt: skip


def downgrade() -> None:
    op.drop_index(
        "ix_household_display_event_changes_business_id", "household_display_event_changes"
    )
    op.drop_table("household_display_event_changes")
    op.drop_column("scheduling_external_events", "description")
    op.drop_column("scheduling_external_events", "location")
