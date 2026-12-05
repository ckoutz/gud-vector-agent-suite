"""household members: whether chores and to-dos may go to the member (off for a pet)

Revision ID: 0053_household_member_chores
Revises: 0052_household_chore_due
"""

import sqlalchemy as sa
from alembic import op

revision = "0053_household_member_chores"
down_revision = "0052_household_chore_due"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_members",
        sa.Column("does_chores", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("household_members", "does_chores")
