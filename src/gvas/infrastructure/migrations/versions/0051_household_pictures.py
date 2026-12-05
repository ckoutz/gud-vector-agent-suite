"""Household cork board pictures.

Revision ID: 0051_household_pictures
Revises: 0050_household_display_events
"""

import sqlalchemy as sa
from alembic import op

revision = "0051_household_pictures"
down_revision = "0050_household_display_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_pictures",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "member_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("media_type", sa.String(40), nullable=False),
        sa.Column("has_image", sa.Boolean(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("event_day", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("shelved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pinned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(80), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_household_pictures_business_id", "household_pictures", ["business_id"])


def downgrade() -> None:
    op.drop_index("ix_household_pictures_business_id", table_name="household_pictures")
    op.drop_table("household_pictures")
