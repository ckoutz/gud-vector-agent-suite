"""household pictures: a flyer's back is its own picture, kept with the front

Revision ID: 0056_household_picture_backs
Revises: 0055_household_screen_settings
"""

import sqlalchemy as sa
from alembic import op

revision = "0056_household_picture_backs"
down_revision = "0055_household_screen_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "household_pictures",
        sa.Column(
            "back_of",
            sa.Uuid(),
            sa.ForeignKey("household_pictures.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_household_pictures_back_of", "household_pictures", ["back_of"])


def downgrade() -> None:
    op.drop_index("ix_household_pictures_back_of", table_name="household_pictures")
    op.drop_column("household_pictures", "back_of")
