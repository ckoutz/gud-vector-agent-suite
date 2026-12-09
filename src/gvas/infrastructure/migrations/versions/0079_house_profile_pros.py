"""What Cam told Oma about the house, and the last lookup of local pros per trade

Revision ID: 0079_house_profile_pros
Revises: 0078_card_boarded_at
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0079_house_profile_pros"
down_revision = "0078_card_boarded_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("household_settings", sa.Column("house_profile", postgresql.JSONB()))
    op.create_table(
        "household_house_pros",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("trade", sa.String(40), primary_key=True),
        sa.Column("near", sa.String(80), nullable=False, server_default=""),
        sa.Column("pros", postgresql.JSONB(), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_house_pros")
    op.drop_column("household_settings", "house_profile")
