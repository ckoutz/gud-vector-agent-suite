"""Pilot: each family's paid, unpaid or cancelled status from Stripe

Revision ID: 0083_pilot_payments
Revises: 0082_pilot_families
"""

import sqlalchemy as sa
from alembic import op

revision = "0083_pilot_payments"
down_revision = "0082_pilot_families"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pilot_families", sa.Column("payment_status", sa.String(16)))
    op.add_column("pilot_families", sa.Column("stripe_customer_id", sa.String(255)))
    op.add_column("pilot_families", sa.Column("stripe_subscription_id", sa.String(255)))
    op.add_column("pilot_families", sa.Column("payment_event_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_pilot_families_stripe_subscription_id", "pilot_families", ["stripe_subscription_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_pilot_families_stripe_subscription_id", table_name="pilot_families")
    for column in ("payment_event_at", "stripe_subscription_id", "stripe_customer_id",
                   "payment_status"):  # fmt: skip
        op.drop_column("pilot_families", column)
