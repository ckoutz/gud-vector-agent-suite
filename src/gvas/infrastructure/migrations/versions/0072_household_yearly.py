"""household_yearly: birthdays and anniversaries Oma added, for the screen's own look

Revision ID: 0072_household_yearly
Revises: 0071_household_my_stickers
"""

import sqlalchemy as sa
from alembic import op

revision = "0072_household_yearly"
down_revision = "0071_household_my_stickers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "household_yearly",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("since", sa.Integer()),
        sa.Column("private", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    # The yearly dates already added by text (and not taken back).
    op.execute(
        """
        INSERT INTO household_yearly
            (event_id, business_id, title, month, day, since, private, created_at)
        SELECT DISTINCT ON (arguments->>'event')
            CAST(arguments->>'event' AS uuid), business_id, LEFT(arguments->>'what', 80),
            CAST(arguments->>'month' AS integer), CAST(arguments->>'day' AS integer),
            CAST(arguments->>'since' AS integer), (arguments->>'private_to') IS NOT NULL,
            created_at
        FROM owner_commands
        WHERE tool = 'change_add_yearly' AND state = 'done'
            AND arguments->>'event' IS NOT NULL
        ORDER BY arguments->>'event', created_at
        """
    )


def downgrade() -> None:
    op.drop_table("household_yearly")
