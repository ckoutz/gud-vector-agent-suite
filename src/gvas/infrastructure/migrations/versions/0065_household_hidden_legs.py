"""household hidden legs: a "This plane next" leg taken off the plane panel

Revision ID: 0065_household_hidden_legs
Revises: 0064_household_picture_paper
"""

import sqlalchemy as sa
from alembic import op

revision = "0065_household_hidden_legs"
down_revision = "0064_household_picture_paper"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_hidden_legs",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("leg_id", sa.String(80), primary_key=True),
        sa.Column("hidden_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_hidden_legs")
