"""An invitation with a date waits off the board until Cam says where it goes

Revision ID: 0080_invite_ask
Revises: 0079_house_profile_pros
"""

import sqlalchemy as sa
from alembic import op

revision = "0080_invite_ask"
down_revision = "0079_house_profile_pros"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("household_pictures", sa.Column("ask_said", sa.String(200)))
    op.add_column("household_pictures", sa.Column("ask_event", sa.Text()))
    op.add_column("household_pictures", sa.Column("asked_again_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("household_pictures", "asked_again_at")
    op.drop_column("household_pictures", "ask_event")
    op.drop_column("household_pictures", "ask_said")
