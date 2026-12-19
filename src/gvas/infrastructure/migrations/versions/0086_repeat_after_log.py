"""Household: a reminder can count its next time from each time it's logged
done, and a log keeps the next time it moved (for undo)

Revision ID: 0086_repeat_after_log
Revises: 0085_oma_words
"""

import sqlalchemy as sa
from alembic import op

revision = "0086_repeat_after_log"
down_revision = "0085_oma_words"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_reminders",
        sa.Column("follows_log", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("household_logs", sa.Column("due_was", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("household_logs", "due_was")
    op.drop_column("household_reminders", "follows_log")
