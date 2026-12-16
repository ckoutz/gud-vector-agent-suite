"""Household: its own house list, kept in its settings instead of the code

Revision ID: 0084_house_list
Revises: 0083_pilot_payments
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0084_house_list"
down_revision = "0083_pilot_payments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_settings",
        sa.Column("house_list", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
    )


def downgrade() -> None:
    op.drop_column("household_settings", "house_list")
