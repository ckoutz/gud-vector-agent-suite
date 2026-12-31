"""Events the counter screen adds to the family's Google calendars, and the
ones it changes or deletes there (only on calendars the screen may edit; the
router decides which). It can also take back an event it added, within
UNDO_FOR. Each add, undo, change and delete is kept with the display link and
the time."""

import logging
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
from gvas.scheduling.household.reminders import HouseholdReminders, may_write_calendar

logger = logging.getLogger(__name__)

UNDO_FOR = timedelta(minutes=5)
#: How long "Removed. Undo" can bring a status back (the screen offers it ~10 s).
CLEAR_UNDO_FOR = timedelta(seconds=20)


@dataclass(frozen=True, slots=True)
class _Cleared:
    """What a status removal did in Google, so Undo can put it back."""

    business_id: UUID
    member_id: UUID
    ref: str
    title: str
    start: date
    end: date
    location: str
    description: str
    deleted: bool
    added: UUID | None
    by: str
    until: datetime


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


#: In an event's description: a private or surprise date Oma keeps off the
#: counter screen (it still shows in its owner's own Google calendar).
KEPT_OFF_SCREEN = "Kept off the counter screen by Oma."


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
        recurrence: str = "",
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
        title: str | None,
        start: datetime | date,
        end: datetime | date,
        time_zone: str,
        location: str | None,
        description: str | None,
    ) -> None:
        """None leaves that field as it is in Google."""
        ...

    async def remove(
        self, business_id: UUID, *, member_id: UUID | None, google_id: str
    ) -> None: ...

    async def others(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> bool:
        """Someone outside this calendar is on the event (guests, or another
        organizer); True when Google can't say."""
        ...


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
        writes_all: bool = False,
    ) -> None:
        self._sessions = sessions
        self._writer = writer
        self._clock = clock
        self._writes_all = writes_all
        self._reminders = HouseholdReminders(sessions, clock=clock)
        self._cleared: dict[UUID, _Cleared] = {}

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

    async def reschedule(
        self,
        business_id: UUID,
        *,
        member_id: UUID,
        ref: str,
        start: datetime | date,
        end: datetime | date,
        by: str,
    ) -> None:
        """Moves the event ``ref`` to a new day or time on the same calendar in
        Google, keeping its title, place and notes; raises unless Google took it."""

        row = await self._copy_row(business_id, member_id, ref)
        zone = await self._reminders.zone(business_id)
        try:
            await self._writer.change(
                business_id, member_id=member_id, google_id=ref, title=None, start=start,
                end=end, time_zone=zone.key, location=None, description=None,
            )  # fmt: skip
        except Exception as error:
            raise DisplayEventError(str(error) or "Google didn't take the change.") from error
        try:
            await self._retime(business_id, member_id, ref, start, end)
        except Exception:
            logger.warning("couldn't update the copy; the next sync brings it", exc_info=True)
        await self._log(business_id, member_id, ref, "edit", row.title, by)

    async def _retime(
        self,
        business_id: UUID,
        member_id: UUID,
        ref: str,
        start: date | datetime,
        end: date | datetime,
    ) -> None:
        """The copy shows the new time at once, so a follow-up ("make it 7")
        starts from it; Google's next copy confirms it."""

        timed = isinstance(start, datetime) and isinstance(end, datetime)
        links = select(SchedulingExternalLinkRecord.id).where(
            SchedulingExternalLinkRecord.business_id == business_id,
            SchedulingExternalLinkRecord.resource_id == member_id,
        )
        async with self._sessions() as session, session.begin():
            rows = await session.scalars(
                select(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.external_id == ref,
                    SchedulingExternalEventRecord.link_id.in_(links),
                )
            )
            for row in rows:
                row.all_day = not timed
                row.starts_on, row.ends_on = (None, None) if timed else (start, end)
                row.starts_at, row.ends_at = (start, end) if timed else (None, None)  # type: ignore[assignment]

    async def others(self, business_id: UUID, *, member_id: UUID, ref: str) -> bool:
        try:
            return await self._writer.others(business_id, member_id=member_id, google_id=ref)
        except Exception:
            return True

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

    async def clear_status(
        self, business_id: UUID, *, member_id: UUID, ref: str, day: date | None, by: str
    ) -> tuple[UUID, str]:
        """Takes a status (an all-day event) off ``member_id``'s calendar in
        Google: the whole range, or just ``day`` (the event is shortened, or
        split around it). Returns an undo token and the title."""

        row = await self._copy_row(business_id, member_id, ref)
        if not row.all_day or row.starts_on is None or row.ends_on is None:
            raise DisplayEventError("Only an all-day status can be removed here.")
        start, end = row.starts_on, row.ends_on
        if day is not None and not start <= day < end:
            raise DisplayEventError("That day isn't part of this status.")
        title, location, notes = row.title, row.location or "", row.description or ""
        zone = (await self._reminders.zone(business_id)).key
        added: UUID | None = None
        deleted = day is None or end - start <= timedelta(days=1)
        try:
            if deleted:
                await self._writer.remove(business_id, member_id=member_id, google_id=ref)
            else:
                assert day is not None
                keep = (day + timedelta(days=1), end) if day == start else (start, day)
                await self._writer.change(
                    business_id, member_id=member_id, google_id=ref, title=title,
                    start=keep[0], end=keep[1], time_zone=zone, location=location,
                    description=notes,
                )  # fmt: skip
                if start < day < end - timedelta(days=1):
                    added = uuid4()
                    try:
                        await self._writer.add(
                            business_id, event_id=added, title=title,
                            start=day + timedelta(days=1), end=end, time_zone=zone,
                            member_id=member_id, location=location, description=notes,
                        )  # fmt: skip
                    except Exception:
                        # Half a split loses days: put the range back first.
                        with suppress(Exception):
                            await self._writer.change(
                                business_id, member_id=member_id, google_id=ref, title=title,
                                start=start, end=end, time_zone=zone, location=location,
                                description=notes,
                            )  # fmt: skip
                        raise
        except Exception as error:
            raise DisplayEventError(str(error) or "Google didn't take it off.") from error
        await self._recopy(business_id, member_id, ref, None if deleted else keep)
        await self._log(business_id, member_id, ref, "clear", title, by)
        now = self._clock()
        self._cleared = {k: v for k, v in self._cleared.items() if v.until > now}
        token = uuid4()
        self._cleared[token] = _Cleared(
            business_id, member_id, ref, title, start, end, location, notes, deleted, added,
            by[:80], now + CLEAR_UNDO_FOR,
        )  # fmt: skip
        return token, title

    async def undo_clear(self, business_id: UUID, token: UUID, *, by: str) -> bool:
        """Puts back a status this screen just removed, while Undo shows."""

        was = self._cleared.get(token)
        if (
            was is None
            or was.business_id != business_id
            or was.by != by[:80]
            or self._clock() > was.until
        ):
            return False
        del self._cleared[token]
        zone = (await self._reminders.zone(business_id)).key
        try:
            if was.deleted:
                await self._writer.add(
                    business_id, event_id=uuid4(), title=was.title, start=was.start,
                    end=was.end, time_zone=zone, member_id=was.member_id,
                    location=was.location, description=was.description,
                )  # fmt: skip
            else:
                await self._writer.change(
                    business_id, member_id=was.member_id, google_id=was.ref, title=was.title,
                    start=was.start, end=was.end, time_zone=zone, location=was.location,
                    description=was.description,
                )  # fmt: skip
                if was.added is not None:
                    await self._writer.delete(
                        business_id, event_id=was.added, member_id=was.member_id
                    )
        except Exception as error:
            raise DisplayEventError(str(error) or "Google didn't put it back.") from error
        if not was.deleted:
            await self._recopy(business_id, was.member_id, was.ref, (was.start, was.end))
        await self._log(business_id, was.member_id, was.ref, "unclear", was.title, by)
        return True

    async def _copy_row(
        self, business_id: UUID, member_id: UUID, ref: str
    ) -> SchedulingExternalEventRecord:
        async with self._sessions() as session:
            row = await session.scalar(
                select(SchedulingExternalEventRecord)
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
        if row is None:
            raise DisplayEventError("That event isn't on the screen any more.")
        return row

    async def _recopy(
        self, business_id: UUID, member_id: UUID, ref: str, days: tuple[date, date] | None
    ) -> None:
        """The screen's copy follows at once (None: gone); Google's next copy confirms it."""

        links = select(SchedulingExternalLinkRecord.id).where(
            SchedulingExternalLinkRecord.business_id == business_id,
            SchedulingExternalLinkRecord.resource_id == member_id,
        )
        async with self._sessions() as session, session.begin():
            rows = await session.scalars(
                select(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.external_id == ref,
                    SchedulingExternalEventRecord.link_id.in_(links),
                )
            )
            for row in rows:
                if days is None:
                    await session.delete(row)
                else:
                    row.starts_on, row.ends_on = days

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
        if not row.text_events or not may_write_calendar(
            names[member_id], everyone=self._writes_all
        ):
            return None, f"the Family calendar ({names[member_id]}'s isn't connected yet)"
        return member_id, f"{names[member_id]}'s calendar"
