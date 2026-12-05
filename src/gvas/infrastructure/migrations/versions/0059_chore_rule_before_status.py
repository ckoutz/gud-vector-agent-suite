"""chore rules on the day before a status: "the day before Cam's work, laundry"

Revision ID: 0059_chore_rule_before_status
Revises: 0058_household_board_layout
"""

import sqlalchemy as sa
from alembic import op

revision = "0059_chore_rule_before_status"
down_revision = "0058_household_board_layout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Such a rule has weekdays 0, so if its tag goes it simply never comes up.
    op.add_column(
        "household_chore_rules",
        sa.Column(
            "before_tag_id",
            sa.Uuid(),
            sa.ForeignKey("household_status_tags.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("household_chore_rules", "before_tag_id")
