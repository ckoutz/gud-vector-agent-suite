"""household members: whether texted-in events go on the member's own calendar

Revision ID: 0047_household_member_text_events
Revises: 0046_household_settings
"""

import sqlalchemy as sa
from alembic import op

revision = "0047_household_member_text_events"
down_revision = "0046_household_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_members",
        sa.Column("text_events", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("household_members", "text_events")
