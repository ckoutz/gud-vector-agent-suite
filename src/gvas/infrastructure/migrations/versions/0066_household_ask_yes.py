"""household ask_yes: whether Oma asks YES before small changes (off by default)

Revision ID: 0066_household_ask_yes
Revises: 0065_household_hidden_legs
"""

import sqlalchemy as sa
from alembic import op

revision = "0066_household_ask_yes"
down_revision = "0065_household_hidden_legs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_settings",
        sa.Column("ask_yes", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("household_settings", "ask_yes")
