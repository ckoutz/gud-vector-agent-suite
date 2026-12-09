"""Ours sticker categories, and who added each sticker

Revision ID: 0077_sticker_categories
Revises: 0076_household_house
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0077_sticker_categories"
down_revision = "0076_household_house"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_my_stickers",
        sa.Column("category", sa.String(40), nullable=False, server_default=""),
    )
    op.add_column(
        "household_my_stickers",
        sa.Column(
            "added_by",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="SET NULL"),
        ),
    )
    op.add_column("household_settings", sa.Column("sticker_categories", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("household_settings", "sticker_categories")
    op.drop_column("household_my_stickers", "added_by")
    op.drop_column("household_my_stickers", "category")
