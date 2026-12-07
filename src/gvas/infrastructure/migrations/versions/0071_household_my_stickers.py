"""household_my_stickers: stickers texted in, kept for the tray's Mine tab

Revision ID: 0071_household_my_stickers
Revises: 0070_household_morning_texts
"""

import sqlalchemy as sa
from alembic import op

revision = "0071_household_my_stickers"
down_revision = "0070_household_morning_texts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_my_stickers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("title", sa.String(120), nullable=False, server_default=""),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("business_id", "digest"),
    )


def downgrade() -> None:
    op.drop_table("household_my_stickers")
