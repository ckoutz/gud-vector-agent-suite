"""Household: a member joins Oma by texting a one-time code from their own phone

Revision ID: 0087_household_joins
Revises: 0086_repeat_after_log
"""

import sqlalchemy as sa
from alembic import op

revision = "0087_household_joins"
down_revision = "0086_repeat_after_log"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_joins",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "member_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("by_phone", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("phone", sa.String(20)),
        sa.Column("joined_at", sa.DateTime(timezone=True)),
        sa.Column("welcomed_at", sa.DateTime(timezone=True)),
        sa.Column("said_yes_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_household_joins_business_id", "household_joins", ["business_id"])


def downgrade() -> None:
    op.drop_index("ix_household_joins_business_id", table_name="household_joins")
    op.drop_table("household_joins")
