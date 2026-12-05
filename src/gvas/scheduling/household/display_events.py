"""Events the counter screen adds to the family's Google calendars. The
screen's key may only add a new event; it can take back just the event it
added, within UNDO_FOR, and never edit or delete anything else. Each add and
undo is kept with the display link and the time."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdDisplayEventRecord, HouseholdMemberRecord
from gvas.scheduling.household.reminders import HouseholdReminders

UNDO_FOR = timedelta(minutes=5)


class DisplayEventError(Exception):
    """Plain words for the screen."""


class EventWriter(Protocol):
    async def add(
        self,
        business_id: UUID,
        *,
        event_id: UUID,
        title: str,
        start: datetime | date,
        end: datetime | date,
        time_zone: str,
        member_id: UUID | None = None,
        location: str = "",
    ) -> None: ...

    async def delete(
        self, business_id: UUID, *, event_id: UUID, member_id: UUID | None
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class AddedEvent:
    id: UUID
    calendar: str
    title: str
    when: str
    undo_until: datetime


class HouseholdDisplayEvents:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        writer: EventWriter,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._writer = writer
        self._clock = clock
        self._reminders = HouseholdReminders(sessions, clock=clock)

    async def add(
        self,
        business_id: UUID,
        *,
        title: str,
        day: date,
        at: time | None,
        minutes: int,
        member_id: UUID | None,
        by: str,
    ) -> AddedEvent:
        title = " ".join(title.split())
        if not title or len(title) > 120:
            raise DisplayEventError("Give the event a short name.")
        if at is not None and not 5 <= minutes <= 24 * 60:
            raise DisplayEventError("Pick how long it lasts.")
        zone = await self._reminders.zone(business_id)
        today = self._clock().astimezone(zone).date()
        if not today - timedelta(days=1) <= day <= today + timedelta(days=366):
            raise DisplayEventError("Pick a day within the next year.")
        target, calendar = await self._calendar(business_id, member_id)
        start: date | datetime
        end: date | datetime
        if at is None:
            start, end = day, day + timedelta(days=1)
            starts, ends = day.isoformat(), end.isoformat()
            when = f"{day:%a %b} {day.day}, all day"
        else:
            start = datetime.combine(day, at, zone)
            end = start + timedelta(minutes=minutes)
            starts, ends = start.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M")
            when = f"{day:%a %b} {day.day}, {start:%-I:%M %p}"
        event_id = uuid4()
        now = self._clock()
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdDisplayEventRecord(
                    id=event_id, business_id=business_id, member_id=target, title=title,
                    starts=starts, ends=ends, created_at=now, created_by=by[:80],
                )
            )  # fmt: skip
        try:
            await self._writer.add(
                business_id, event_id=event_id, title=title, start=start, end=end,
                time_zone=zone.key, member_id=target,
            )  # fmt: skip
        except Exception as error:
            # Google may have saved it before the reply was lost: take back
            # this one id (gone already is fine), so a retry can't double it.
            with suppress(Exception):
                await self._writer.delete(business_id, event_id=event_id, member_id=target)
            async with self._sessions() as session, session.begin():
                row = await session.get(HouseholdDisplayEventRecord, event_id)
                if row is not None:
                    row.undone_at = self._clock()
            raise DisplayEventError(str(error) or "Google didn't take it.") from error
        return AddedEvent(event_id, calendar, title, when, now + UNDO_FOR)

    async def undo(self, business_id: UUID, event_id: UUID, *, by: str) -> bool:
        """Takes back an event this screen added, within UNDO_FOR."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDisplayEventRecord, event_id, with_for_update=True)
            if (
                row is None
                or row.business_id != business_id
                or row.undone_at is not None
                or row.created_by != by[:80]
                or self._clock() - row.created_at > UNDO_FOR
            ):
                return False
            member = row.member_id
            row.undone_at = self._clock()
        try:
            await self._writer.delete(business_id, event_id=event_id, member_id=member)
        except Exception as error:
            async with self._sessions() as session, session.begin():
                again = await session.get(HouseholdDisplayEventRecord, event_id)
                if again is not None:
                    again.undone_at = None
            raise DisplayEventError(str(error) or "Google didn't take it back.") from error
        return True

    async def _calendar(self, business_id: UUID, member_id: UUID | None) -> tuple[UUID | None, str]:
        if member_id is None:
            return None, "the Family calendar"
        async with self._sessions() as session:
            row = await session.get(HouseholdMemberRecord, member_id)
        if row is None or row.business_id != business_id:
            raise DisplayEventError("That person isn't in this household.")
        names = await self._reminders.names(business_id)
        if row.is_group:
            return None, "the Family calendar"
        if not row.text_events:
            return None, f"the Family calendar ({names[member_id]}'s isn't connected yet)"
        return member_id, f"{names[member_id]}'s calendar"
