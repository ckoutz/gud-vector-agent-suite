"""household settings: where home is, for the weather (new table only)

Revision ID: 0046_household_settings
Revises: 0045_household_member_aliases
"""

import sqlalchemy as sa
from alembic import op

revision = "0046_household_settings"
down_revision = "0045_household_member_aliases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_settings",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("place", sa.String(80), nullable=False, server_default=""),
        sa.Column("latitude", sa.Float()),
        sa.Column("longitude", sa.Float()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_settings")
