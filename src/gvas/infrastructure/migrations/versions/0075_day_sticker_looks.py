"""household_day_stickers: how a sticker sits on a day (turned and sized)

Revision ID: 0075_day_sticker_looks
Revises: 0074_day_sticker_months
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0075_day_sticker_looks"
down_revision = "0074_day_sticker_months"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_day_stickers",
        sa.Column("looks", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column("household_day_stickers", "looks")
