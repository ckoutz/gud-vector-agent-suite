"""household display links: read-only keys for the counter screen (hash only)

Revision ID: 0042_household_display
Revises: 0041_household_calendar
"""

import sqlalchemy as sa
from alembic import op

revision = "0042_household_display"
down_revision = "0041_household_calendar"
branch_labels = None
depends_on = None

_TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "household_display_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("created_at", _TZ, nullable=False),
        sa.Column("revoked_at", _TZ),
        sa.Column("last_seen_at", _TZ),
    )
    op.create_index(
        "ix_household_display_links_business_id", "household_display_links", ["business_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_household_display_links_business_id", table_name="household_display_links")
    op.drop_table("household_display_links")
