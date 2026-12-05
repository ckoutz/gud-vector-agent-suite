"""Events the counter screen adds to the family's Google calendars, and the
ones it changes or deletes there (only on calendars the screen may edit; the
router decides which). It can also take back an event it added, within
UNDO_FOR. Each add, undo, change and delete is kept with the display link and
the time."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.records import SchedulingExternalEventRecord, SchedulingExternalLinkRecord
from gvas.scheduling.household.records import (
    HouseholdDisplayEventChangeRecord,
    HouseholdDisplayEventRecord,
    HouseholdMemberRecord,
)
from gvas.scheduling.household.reminders import HouseholdReminders

UNDO_FOR = timedelta(minutes=5)


class DisplayEventError(Exception):
    """Plain words for the screen."""


def _clean(title: str, location: str, notes: str) -> tuple[str, str, str]:
    title = " ".join(title.split())
    if not title or len(title) > 120:
        raise DisplayEventError("Give the event a short name.")
    location = " ".join(location.split())
    if len(location) > 1024:
        raise DisplayEventError("Make the address shorter.")
    notes = notes.strip()
    if len(notes) > 8000:
        raise DisplayEventError("Make the notes shorter.")
    return title, location, notes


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
        description: str = "",
    ) -> None: ...

    async def delete(
        self, business_id: UUID, *, event_id: UUID, member_id: UUID | None
    ) -> None: ...

    async def change(
        self,
        business_id: UUID,
        *,
        member_id: UUID | None,
        google_id: str,
        title: str,
        start: datetime | date,
        end: datetime | date,
        time_zone: str,
        location: str,
        description: str,
    ) -> None: ...

    async def remove(
        self, business_id: UUID, *, member_id: UUID | None, google_id: str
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
        location: str = "",
        notes: str = "",
    ) -> AddedEvent:
        title, location, notes = _clean(title, location, notes)
        zone = await self._reminders.zone(business_id)
        start, end, when = self._span(zone, day, at, minutes)
        if isinstance(start, datetime) and isinstance(end, datetime):
            starts, ends = start.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M")
        else:
            starts, ends = start.isoformat(), end.isoformat()
        target, calendar = await self._calendar(business_id, member_id)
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
                time_zone=zone.key, member_id=target, location=location, description=notes,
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

    async def change(
        self,
        business_id: UUID,
        *,
        member_id: UUID,
        ref: str,
        title: str,
        day: date,
        at: time | None,
        minutes: int,
        location: str,
        notes: str,
        by: str,
    ) -> str:
        """Changes an event on ``member_id``'s calendar in Google; says when it is now."""

        title, location, notes = _clean(title, location, notes)
        zone = await self._reminders.zone(business_id)
        start, end, when = self._span(zone, day, at, minutes, past=True)
        was = await self._copied(business_id, member_id, ref)
        try:
            await self._writer.change(
                business_id, member_id=member_id, google_id=ref, title=title, start=start,
                end=end, time_zone=zone.key, location=location, description=notes,
            )  # fmt: skip
        except Exception as error:
            raise DisplayEventError(str(error) or "Google didn't take the change.") from error
        await self._log(business_id, member_id, ref, "edit", was, by)
        return when

    async def remove(self, business_id: UUID, *, member_id: UUID, ref: str, by: str) -> str:
        """Deletes an event from ``member_id``'s calendar in Google (it stays in
        Google's trash for 30 days) and from the screen's copy; says its title."""

        was = await self._copied(business_id, member_id, ref)
        try:
            await self._writer.remove(business_id, member_id=member_id, google_id=ref)
        except Exception as error:
            raise DisplayEventError(str(error) or "Google didn't delete it.") from error
        async with self._sessions() as session, session.begin():
            await session.execute(
                delete(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.external_id == ref,
                    SchedulingExternalEventRecord.link_id.in_(
                        select(SchedulingExternalLinkRecord.id).where(
                            SchedulingExternalLinkRecord.business_id == business_id,
                            SchedulingExternalLinkRecord.resource_id == member_id,
                        )
                    ),
                )
            )
        await self._log(business_id, member_id, ref, "delete", was, by)
        return was

    async def _copied(self, business_id: UUID, member_id: UUID, ref: str) -> str:
        """The title of the event ``ref`` in our copy of this member's calendar;
        the screen can only touch events it shows."""

        async with self._sessions() as session:
            title = await session.scalar(
                select(SchedulingExternalEventRecord.title)
                .join(
                    SchedulingExternalLinkRecord,
                    SchedulingExternalLinkRecord.id == SchedulingExternalEventRecord.link_id,
                )
                .where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.resource_id == member_id,
                    SchedulingExternalLinkRecord.read_events,
                    SchedulingExternalEventRecord.external_id == ref,
                )
                .limit(1)
            )
        if title is None:
            raise DisplayEventError("That event isn't on the screen any more.")
        return title

    async def _log(
        self, business_id: UUID, member_id: UUID, ref: str, action: str, title: str, by: str
    ) -> None:
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdDisplayEventChangeRecord(
                    id=uuid4(), business_id=business_id, member_id=member_id,
                    external_id=ref[:1024], action=action, title=title[:255],
                    changed_at=self._clock(), changed_by=by[:80],
                )
            )  # fmt: skip

    def _span(
        self, zone: ZoneInfo, day: date, at: time | None, minutes: int, *, past: bool = False
    ) -> tuple[date | datetime, date | datetime, str]:
        if at is not None and not 5 <= minutes <= 24 * 60:
            raise DisplayEventError("Pick how long it lasts.")
        today = self._clock().astimezone(zone).date()
        # An edit may keep an event's own past day; new events start from yesterday.
        if not (past or today - timedelta(days=1) <= day) or day > today + timedelta(days=366):
            raise DisplayEventError("Pick a day within the next year.")
        if at is None:
            return day, day + timedelta(days=1), f"{day:%a %b} {day.day}, all day"
        start = datetime.combine(day, at, zone)
        return (
            start,
            start + timedelta(minutes=minutes),
            f"{day:%a %b} {day.day}, {start:%-I:%M %p}",
        )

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
