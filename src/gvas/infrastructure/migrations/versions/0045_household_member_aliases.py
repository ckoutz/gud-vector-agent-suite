"""household member aliases (other names texts may use, e.g. Cameron for Cam)

Revision ID: 0045_household_member_aliases
Revises: 0044_household_chores
"""

import sqlalchemy as sa
from alembic import op

revision = "0045_household_member_aliases"
down_revision = "0044_household_chores"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("household_members") as batch:
        batch.add_column(sa.Column("aliases", sa.String(255), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("household_members") as batch:
        batch.drop_column("aliases")
