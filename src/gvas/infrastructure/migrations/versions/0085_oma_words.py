"""Household: its own words for Oma's instructions, kept in its settings

Revision ID: 0085_oma_words
Revises: 0084_house_list
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0085_oma_words"
down_revision = "0084_house_list"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_settings",
        sa.Column("oma_words", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
    )


def downgrade() -> None:
    op.drop_column("household_settings", "oma_words")
