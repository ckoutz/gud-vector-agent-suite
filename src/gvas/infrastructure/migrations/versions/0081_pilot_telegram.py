"""Pilot: each person's Telegram, linked to their family by a one-time code

Revision ID: 0081_pilot_telegram
Revises: 0080_invite_ask
"""

import sqlalchemy as sa
from alembic import op

revision = "0081_pilot_telegram"
down_revision = "0080_invite_ask"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pilot_telegram_links",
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
            sa.ForeignKey("household_members.resource_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("telegram_user_id", sa.BigInteger(), unique=True),
        sa.Column("chat_id", sa.BigInteger()),
        sa.Column("linked_at", sa.DateTime(timezone=True)),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_pilot_telegram_links_business_id", "pilot_telegram_links", ["business_id"])


def downgrade() -> None:
    op.drop_index("ix_pilot_telegram_links_business_id", table_name="pilot_telegram_links")
    op.drop_table("pilot_telegram_links")
