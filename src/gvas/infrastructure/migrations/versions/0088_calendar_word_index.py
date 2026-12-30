"""Household: a word index over copied calendar events (title, place, notes)

Revision ID: 0088_calendar_word_index
Revises: 0087_household_joins
"""

from alembic import op

revision = "0088_calendar_word_index"
down_revision = "0087_household_joins"
branch_labels = None
depends_on = None

#: Must stay exactly ``gvas.scheduling.household.calendar.event_text``.
EVENT_TEXT = (
    "lower(replace(title || ' ' || coalesce(location, '') || ' '"
    " || coalesce(description, ''), '\u2019', ''''))"
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_scheduling_external_events_words"
        f" ON scheduling_external_events USING gin (({EVENT_TEXT}) gin_trgm_ops)"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP INDEX IF EXISTS ix_scheduling_external_events_words")
