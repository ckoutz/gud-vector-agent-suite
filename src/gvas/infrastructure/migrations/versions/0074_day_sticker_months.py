"""household_day_stickers: every month, and one day taken off a repeating sticker

Revision ID: 0074_day_sticker_months
Revises: 0073_household_day_stickers
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0074_day_sticker_months"
down_revision = "0073_household_day_stickers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("household_day_stickers", sa.Column("repeat", sa.String(8)))
    op.add_column(
        "household_day_stickers",
        sa.Column("skips", postgresql.ARRAY(sa.Date()), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("household_day_stickers", "skips")
    op.drop_column("household_day_stickers", "repeat")
