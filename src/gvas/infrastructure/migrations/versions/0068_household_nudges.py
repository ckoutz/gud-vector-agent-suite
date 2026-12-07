"""household nudges: texts Oma starts herself (morning summary, appointment and
to-do nudges), each sent once, at most a few a day

Revision ID: 0068_household_nudges
Revises: 0067_household_private
"""

import sqlalchemy as sa
from alembic import op

revision = "0068_household_nudges"
down_revision = "0067_household_private"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_nudges",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("counts", sa.Boolean(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_nudges")
