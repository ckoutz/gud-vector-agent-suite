"""household morning_texts: whether Oma texts the morning summary and nudges (on by default)

Revision ID: 0070_household_morning_texts
Revises: 0069_household_dinner
"""

import sqlalchemy as sa
from alembic import op

revision = "0070_household_morning_texts"
down_revision = "0069_household_dinner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_settings",
        sa.Column("morning_texts", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("household_settings", "morning_texts")
