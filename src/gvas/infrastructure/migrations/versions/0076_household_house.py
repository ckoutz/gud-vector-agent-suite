"""household_house_items and the weekly house text settings

Revision ID: 0076_household_house
Revises: 0075_day_sticker_looks
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0076_household_house"
down_revision = "0075_day_sticker_looks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_settings",
        sa.Column("house_on", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "household_settings",
        sa.Column("house_day", sa.Integer(), nullable=False, server_default=sa.text("5")),
    )
    op.add_column("household_settings", sa.Column("house_week", postgresql.JSONB()))
    op.create_table(
        "household_house_items",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("key", sa.String(40), primary_key=True),
        sa.Column("on", sa.Boolean()),
        sa.Column("every_months", sa.Integer()),
        sa.Column("last_done", sa.Date()),
        sa.Column("done_by", sa.String(80), nullable=False, server_default=""),
        sa.Column("fixed", sa.Boolean()),
        sa.Column("prev_done", sa.Date()),
        sa.Column("snoozed_until", sa.Date()),
        sa.Column("asked_on", sa.Date()),
        sa.Column("picked_on", sa.Date()),
        sa.Column("not_sure", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_house_items")
    op.drop_column("household_settings", "house_week")
    op.drop_column("household_settings", "house_day")
    op.drop_column("household_settings", "house_on")
