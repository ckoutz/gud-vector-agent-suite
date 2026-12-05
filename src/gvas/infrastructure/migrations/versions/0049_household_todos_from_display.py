"""household to-dos added on the counter screen: who added or removed one, and notices

Revision ID: 0049_household_todo_display
Revises: 0048_household_chore_rules
"""

import sqlalchemy as sa
from alembic import op

revision = "0049_household_todo_display"
down_revision = "0048_household_chore_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("household_chores", sa.Column("added_by", sa.String(80)))
    op.add_column("household_chores", sa.Column("removed_by", sa.String(80)))
    op.add_column("household_chores", sa.Column("notified_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("household_chores", "notified_at")
    op.drop_column("household_chores", "removed_by")
    op.drop_column("household_chores", "added_by")
