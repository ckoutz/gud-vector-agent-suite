"""household screen settings: status tags, per-screen settings, change log

Revision ID: 0046_household_screen_settings
Revises: 0045_household_member_aliases
"""

import sqlalchemy as sa
from alembic import op

revision = "0046_household_screen_settings"
down_revision = "0045_household_member_aliases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_status_tags",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("trigger", sa.String(40), nullable=False),
        sa.Column(
            "member_id", sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
        ),
        sa.Column("color", sa.String(7), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("away", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )  # fmt: skip
    op.create_index(
        "ix_household_status_tags_business_id", "household_status_tags", ["business_id"]
    )
    op.create_table(
        "household_screen_settings",
        sa.Column(
            "link_id", sa.Uuid(),
            sa.ForeignKey("household_display_links.id", ondelete="CASCADE"), primary_key=True,
        ),
        sa.Column(
            "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("values", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )  # fmt: skip
    op.create_index(
        "ix_household_screen_settings_business_id", "household_screen_settings", ["business_id"]
    )
    op.create_table(
        "household_screen_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "link_id", sa.Uuid(),
            sa.ForeignKey("household_display_links.id", ondelete="SET NULL"),
        ),
        sa.Column("by", sa.String(80), nullable=False),
        sa.Column("what", sa.String(240), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )  # fmt: skip
    op.create_index(
        "ix_household_screen_changes_business_id", "household_screen_changes", ["business_id"]
    )


def downgrade() -> None:
    op.drop_table("household_screen_changes")
    op.drop_table("household_screen_settings")
    op.drop_table("household_status_tags")
