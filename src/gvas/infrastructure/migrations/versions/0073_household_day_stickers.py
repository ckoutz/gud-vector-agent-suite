"""household_day_stickers: stickers on calendar days, and a yearly date's own sticker

Revision ID: 0073_household_day_stickers
Revises: 0072_household_yearly
"""

import sqlalchemy as sa
from alembic import op

revision = "0073_household_day_stickers"
down_revision = "0072_household_yearly"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_day_stickers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("year", sa.Integer()),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("household_yearly", sa.Column("sticker", sa.String(40)))


def downgrade() -> None:
    op.drop_column("household_yearly", "sticker")
    op.drop_table("household_day_stickers")
