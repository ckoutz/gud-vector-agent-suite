"""household private items: a to-do or reminder kept to one person (shared when empty)

Revision ID: 0067_household_private
Revises: 0066_household_ask_yes
"""

import sqlalchemy as sa
from alembic import op

revision = "0067_household_private"
down_revision = "0066_household_ask_yes"
branch_labels = None
depends_on = None

_TABLES = ("household_chores", "household_reminders")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "private_to",
                sa.Uuid(),
                sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
                nullable=True,
            ),
        )


def downgrade() -> None:
    # The older release has no private items: take them out rather than share them.
    for table in _TABLES:
        rows = sa.table(table, sa.column("private_to"))
        op.execute(rows.delete().where(rows.c.private_to.is_not(None)))
        op.drop_column(table, "private_to")
