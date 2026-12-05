"""household reminders, logs and text consent for Mom Bot (new tables only)

Revision ID: 0043_household_reminders
Revises: 0042_household_display
"""

import sqlalchemy as sa
from alembic import op

revision = "0043_household_reminders"
down_revision = "0042_household_display"
branch_labels = None
depends_on = None

_TZ = sa.DateTime(timezone=True)


def _business() -> sa.Column:
    return sa.Column(
        "business_id", sa.Uuid(), sa.ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False
    )


def _member(ondelete: str, *, nullable: bool) -> sa.Column:
    return sa.Column(
        "member_id",
        sa.Uuid(),
        sa.ForeignKey("scheduling_resources.id", ondelete=ondelete),
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "household_reminders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _business(),
        _member("SET NULL", nullable=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("repeat", sa.String(10), nullable=False),
        sa.Column("every", sa.Integer(), nullable=False),
        sa.Column("anchor_day", sa.Integer()),
        sa.Column("due_at", _TZ, nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", _TZ, nullable=False),
        sa.Column("last_sent_at", _TZ),
        sa.Column("last_done_at", _TZ),
    )
    op.create_index("ix_household_reminders_business_id", "household_reminders", ["business_id"])
    op.create_index("ix_household_reminders_due_at", "household_reminders", ["due_at"])
    op.create_table(
        "household_reminder_sends",
        sa.Column(
            "reminder_id",
            sa.Uuid(),
            sa.ForeignKey("household_reminders.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("due_at", _TZ, primary_key=True),
        sa.Column("claimed_at", _TZ, nullable=False),
    )
    op.create_table(
        "household_logs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _business(),
        _member("SET NULL", nullable=True),
        sa.Column(
            "reminder_id",
            sa.Uuid(),
            sa.ForeignKey("household_reminders.id", ondelete="SET NULL"),
        ),
        sa.Column("text", sa.String(240), nullable=False),
        sa.Column("logged_at", _TZ, nullable=False),
        sa.Column("created_at", _TZ, nullable=False),
    )
    op.create_index("ix_household_logs_business_id", "household_logs", ["business_id"])
    op.create_table(
        "household_text_consents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _business(),
        _member("CASCADE", nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("consented_at", _TZ, nullable=False),
        sa.Column("revoked_at", _TZ),
    )
    op.create_index(
        "ix_household_text_consents_business_id", "household_text_consents", ["business_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_household_text_consents_business_id", table_name="household_text_consents")
    op.drop_table("household_text_consents")
    op.drop_index("ix_household_logs_business_id", table_name="household_logs")
    op.drop_table("household_logs")
    op.drop_table("household_reminder_sends")
    op.drop_index("ix_household_reminders_due_at", table_name="household_reminders")
    op.drop_index("ix_household_reminders_business_id", table_name="household_reminders")
    op.drop_table("household_reminders")
