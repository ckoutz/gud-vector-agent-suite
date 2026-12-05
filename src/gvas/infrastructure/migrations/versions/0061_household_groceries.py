"""household grocery list: one shared list with checkboxes

Revision ID: 0061_household_groceries
Revises: 0060_household_timers
"""

import sqlalchemy as sa
from alembic import op

revision = "0061_household_groceries"
down_revision = "0060_household_timers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_grocery_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("text", sa.String(80), nullable=False),
        sa.Column("added_by", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("household_grocery_items")
