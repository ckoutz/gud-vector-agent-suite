"""Household to-dos: an optional due day.

Revision ID: 0052_household_chore_due
Revises: 0051_household_pictures
"""

import sqlalchemy as sa
from alembic import op

revision = "0052_household_chore_due"
down_revision = "0051_household_pictures"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("household_chores", sa.Column("due_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("household_chores", "due_on")
