"""household approvals: members' paired phones (Web Push) and private requests

Revision ID: 0054_household_approvals
Revises: 0053_household_member_chores
"""

import sqlalchemy as sa
from alembic import op

revision = "0054_household_approvals"
down_revision = "0053_household_member_chores"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_approval_devices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        sa.Column(
            "member_id", sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("push_endpoint", sa.String(1000)),
        sa.Column("push_p256dh", sa.String(200)),
        sa.Column("push_auth", sa.String(100)),
    )  # fmt: skip
    op.create_table(
        "household_approvals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        sa.Column(
            "member_id", sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        sa.Column("what", sa.String(120), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("choices", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.String(10)),
        sa.Column("decided_by", sa.String(80)),
    )  # fmt: skip


def downgrade() -> None:
    op.drop_table("household_approvals")
    op.drop_table("household_approval_devices")
