"""household flight routes: FlightAware's route for today's flight, airports and a monthly count

Revision ID: 0063_household_flight_routes
Revises: 0062_household_flights
"""

import sqlalchemy as sa
from alembic import op

revision = "0063_household_flight_routes"
down_revision = "0062_household_flights"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("household_flights") as batch:
        batch.add_column(sa.Column("route", sa.Text(), nullable=True))
    op.create_table(
        "household_airports",
        sa.Column("code", sa.String(8), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("city", sa.String(120), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
    )
    op.create_table(
        "household_flightaware_usage",
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("lookups", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_flightaware_usage")
    op.drop_table("household_airports")
    with op.batch_alter_table("household_flights") as batch:
        batch.drop_column("route")
