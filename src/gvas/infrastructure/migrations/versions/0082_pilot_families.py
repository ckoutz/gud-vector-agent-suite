"""Pilot: families that sign up with a one-time code

Revision ID: 0082_pilot_families
Revises: 0081_pilot_telegram
"""

import sqlalchemy as sa
from alembic import op

revision = "0082_pilot_families"
down_revision = "0081_pilot_telegram"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pilot_families",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("code_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("setup_key_hash", sa.String(64), unique=True),
        sa.Column("joined_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_table("pilot_families")
