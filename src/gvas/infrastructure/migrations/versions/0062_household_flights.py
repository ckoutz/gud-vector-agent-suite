"""household flights: the flight Cam is on today, for the counter screen

Revision ID: 0062_household_flights
Revises: 0061_household_groceries
"""

import sqlalchemy as sa
from alembic import op

revision = "0062_household_flights"
down_revision = "0061_household_groceries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_flights",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("callsign", sa.String(10), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("icao24", sa.String(6), nullable=True),
        sa.Column("set_by", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("household_flights")
