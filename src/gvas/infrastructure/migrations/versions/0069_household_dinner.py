"""household dinner: each person's food notes, who cooks which weekday, and
the nightly rounds of three ideas with their votes

Revision ID: 0069_household_dinner
Revises: 0068_household_nudges
"""

import sqlalchemy as sa
from alembic import op

revision = "0069_household_dinner"
down_revision = "0068_household_nudges"
branch_labels = None
depends_on = None


def _business() -> sa.Column:
    return sa.Column(
        "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"),
        nullable=False,
    )  # fmt: skip


def upgrade() -> None:
    op.create_table(
        "household_dinner_prefs",
        sa.Column(
            "member_id",
            sa.Uuid(),
            sa.ForeignKey("scheduling_resources.id", ondelete="CASCADE"),
            primary_key=True,
        ),  # fmt: skip
        _business(),
        sa.Column("diet", sa.Text(), nullable=False, server_default=""),
        sa.Column("dislikes", sa.Text(), nullable=False, server_default=""),
        sa.Column("favourites", sa.Text(), nullable=False, server_default=""),
        sa.Column("minutes", sa.Integer(), nullable=False, server_default="45"),
    )
    op.create_table(
        "household_dinner_settings",
        sa.Column(
            "business_id",
            sa.Uuid(),
            sa.ForeignKey("businesses.id", ondelete="CASCADE"),
            primary_key=True,
        ),  # fmt: skip
        #: JSON: weekday 0 (Monday) to 6 -> member id, for who cooks.
        sa.Column("cooks", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("staples", sa.Text(), nullable=False, server_default=""),
    )
    op.create_table(
        "household_dinner_rounds",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _business(),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        #: JSON: [{"title", "minutes", "ingredients": [...], "new"}].
        sa.Column("options", sa.Text(), nullable=False),
        #: JSON: member id -> 1..3, 0 for none of them.
        sa.Column("votes", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("winner", sa.Integer()),
        sa.Column("said", sa.Text(), nullable=False, server_default=""),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("business_id", "day", "round"),
    )


def downgrade() -> None:
    op.drop_table("household_dinner_rounds")
    op.drop_table("household_dinner_settings")
    op.drop_table("household_dinner_prefs")
