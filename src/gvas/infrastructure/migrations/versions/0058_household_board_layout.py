"""household board layout: where cards and stickies were moved on the cork board

Revision ID: 0058_household_board_layout
Revises: 0057_external_event_details
"""

import sqlalchemy as sa
from alembic import op

revision = "0058_household_board_layout"
down_revision = "0057_external_event_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_board_layouts",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("boxes", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("household_board_layouts")
