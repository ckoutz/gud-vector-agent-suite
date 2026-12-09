"""Pinboard cards put back on the board from the shelf by hand

Revision ID: 0078_card_boarded_at
Revises: 0077_sticker_categories
"""

import sqlalchemy as sa
from alembic import op

revision = "0078_card_boarded_at"
down_revision = "0077_sticker_categories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("household_pictures", sa.Column("boarded_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("household_pictures", "boarded_at")
