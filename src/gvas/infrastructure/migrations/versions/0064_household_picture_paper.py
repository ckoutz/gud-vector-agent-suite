"""household pictures: paper cut to its own corners is pinned up without a photo frame

Revision ID: 0064_household_picture_paper
Revises: 0063_household_flight_routes
"""

import sqlalchemy as sa
from alembic import op

revision = "0064_household_picture_paper"
down_revision = "0063_household_flight_routes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("household_pictures") as batch:
        batch.add_column(
            sa.Column("paper", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    with op.batch_alter_table("household_pictures") as batch:
        batch.drop_column("paper")
