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
    # An every-month sticker is left on its first day; the 31st starting in
    # February becomes Feb 28, never a date that doesn't exist.
    op.execute(
        "UPDATE household_day_stickers SET day = LEAST(day, EXTRACT(DAY FROM "
        "make_date(year, month, 1) + interval '1 month' - interval '1 day')::int) "
        "WHERE repeat = 'month'"
    )
    op.drop_column("household_day_stickers", "skips")
    op.drop_column("household_day_stickers", "repeat")
