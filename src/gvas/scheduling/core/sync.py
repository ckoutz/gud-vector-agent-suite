"""Keeping an outside calendar's busy times mirrored (times only, never
titles), and, for links that ask for it, a read-only copy of its events for
display. The provider is behind ``ExternalCalendarPort``; a revoked or
expired grant marks the link ``reconnect`` so the owner is asked to
reconnect, and offers stop until then (the stale rule in the engine)."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.model import EventStatus
from gvas.scheduling.core.records import (
    SchedulingEventRecord,
    SchedulingExternalBusyRecord,
    SchedulingExternalEventRecord,
    SchedulingExternalLinkRecord,
    SchedulingExternalPushRecord,
)

SYNC_AHEAD = timedelta(days=60)
#: The display copy reaches back a month (last month's view) and ahead 13.
EVENTS_BEHIND = timedelta(days=31)
EVENTS_AHEAD = timedelta(days=400)
TITLE_LENGTH = 255
LOCATION_LENGTH = 1024
DESCRIPTION_LENGTH = 8000
ACTIVE = "active"
RECONNECT = "reconnect"


class ExternalAccessRevokedError(Exception):
    """The owner withdrew access, or the grant expired."""


@dataclass(frozen=True)
class BusyBlock:
    external_id: str
    start: datetime
    end: datetime


class ExternalCalendarPort(Protocol):
    async def busy(
        self, credentials_ref: str, start: datetime, end: datetime
    ) -> Sequence[BusyBlock]: ...


@dataclass(frozen=True)
class ExternalEvent:
    """One outside event (one repeat of a repeating one). All-day events
    carry dates, end exclusive; timed events carry instants."""

    external_id: str
    title: str
    all_day: bool
    starts_on: date | None = None
    ends_on: date | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    #: The event's address and notes (Google's location and description).
    location: str = ""
    description: str = ""

    @property
    def valid(self) -> bool:
        if self.all_day:
            return (
                self.starts_on is not None and self.ends_on is not None
                and self.starts_on < self.ends_on
            )  # fmt: skip
        return (
            self.starts_at is not None
            and self.ends_at is not None
            and (self.starts_at < self.ends_at)
        )


class ExternalEventsPort(Protocol):
    async def events(
        self, credentials_ref: str, calendar_id: str, start: datetime, end: datetime
    ) -> Sequence[ExternalEvent]: ...


class ExternalEventWriterPort(Protocol):
    async def upsert(
        self,
        credentials_ref: str,
        calendar_id: str,
        *,
        event_id: str,
        start: datetime,
        end: datetime,
        summary: str,
    ) -> None: ...

    async def delete(self, credentials_ref: str, calendar_id: str, *, event_id: str) -> None: ...


async def push_events(
    session_factory: async_sessionmaker[AsyncSession],
    link_id: UUID,
    writer: ExternalEventWriterPort,
) -> int:
    """Send the outside calendar every confirmed event it hasn't seen at its
    current version, and remove ones since cancelled. Returns how many went.
    A provider error stops the round; what already went is recorded."""

    async with session_factory() as session:
        link = await session.get(SchedulingExternalLinkRecord, link_id)
        if (
            link is None
            or link.status != ACTIVE
            or not link.write_events
            or not link.credentials_ref
            or not link.write_calendar_id
        ):
            return 0
        credentials, calendar_id = link.credentials_ref, link.write_calendar_id
        pushed = {
            row.event_id: row
            for row in await session.scalars(
                select(SchedulingExternalPushRecord).where(
                    SchedulingExternalPushRecord.link_id == link_id
                )
            )
        }
        # A visit moved to another resource leaves this calendar, so it is
        # removed from the outside calendar like a cancellation.
        events = list(
            await session.scalars(
                select(SchedulingEventRecord).where(
                    or_(
                        SchedulingEventRecord.resource_id == link.resource_id,
                        SchedulingEventRecord.id.in_(list(pushed)),
                    )
                )
            )
        )
        resource_id = link.resource_id
    sent = 0
    for event in events:
        before = pushed.get(event.id)
        if before is not None and before.pushed_version == event.version:
            continue
        confirmed = event.status == EventStatus.CONFIRMED.value and event.resource_id == resource_id
        if confirmed:
            await writer.upsert(
                credentials, calendar_id, event_id=str(event.id),
                start=event.starts_at, end=event.ends_at, summary=event.title,
            )  # fmt: skip
        elif before is not None and not before.deleted:
            await writer.delete(credentials, calendar_id, event_id=str(event.id))
        else:
            continue
        async with session_factory() as session, session.begin():
            await session.merge(
                SchedulingExternalPushRecord(
                    link_id=link_id, event_id=event.id,
                    pushed_version=event.version, deleted=not confirmed,
                )
            )  # fmt: skip
        sent += 1
    return sent


async def sync_busy(
    session_factory: async_sessionmaker[AsyncSession],
    link_id: UUID,
    provider: ExternalCalendarPort,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """Replace the link's mirror with the provider's current busy times.
    False when the link needs the owner to reconnect (or is gone)."""

    now = clock()
    async with session_factory() as session:
        link = await session.get(SchedulingExternalLinkRecord, link_id)
        if link is None or link.status != ACTIVE or not link.credentials_ref:
            return False
        credentials = link.credentials_ref
    try:
        blocks = await provider.busy(credentials, now, now + SYNC_AHEAD)
    except ExternalAccessRevokedError:
        async with session_factory() as session, session.begin():
            link = await session.get(SchedulingExternalLinkRecord, link_id)
            if link is not None:
                link.status = RECONNECT
        return False
    async with session_factory() as session, session.begin():
        link = await session.get(SchedulingExternalLinkRecord, link_id, with_for_update=True)
        if link is None:
            return False
        await session.execute(
            delete(SchedulingExternalBusyRecord).where(
                SchedulingExternalBusyRecord.link_id == link_id
            )
        )
        for block in blocks:
            if block.start < block.end:
                session.add(
                    SchedulingExternalBusyRecord(
                        id=uuid4(),
                        link_id=link_id,
                        external_id=block.external_id,
                        starts_at=block.start,
                        ends_at=block.end,
                    )
                )
        link.last_sync_at = now
    return True


async def sync_events(
    session_factory: async_sessionmaker[AsyncSession],
    link_id: UUID,
    provider: ExternalEventsPort,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """Replace the link's display copy with the provider's current events.
    False when the link needs reconnecting (or is gone)."""

    now = clock()
    async with session_factory() as session:
        link = await session.get(SchedulingExternalLinkRecord, link_id)
        if (
            link is None
            or link.status != ACTIVE
            or not link.read_events
            or not link.credentials_ref
            or not link.read_calendar_id
        ):
            return False
        credentials, calendar_id = link.credentials_ref, link.read_calendar_id
    try:
        events = await provider.events(
            credentials, calendar_id, now - EVENTS_BEHIND, now + EVENTS_AHEAD
        )
    except ExternalAccessRevokedError:
        async with session_factory() as session, session.begin():
            link = await session.get(SchedulingExternalLinkRecord, link_id)
            # A reconnect may have pointed the link elsewhere meanwhile.
            if link is not None and link.read_calendar_id == calendar_id:
                link.status = RECONNECT
        return False
    async with session_factory() as session, session.begin():
        link = await session.get(SchedulingExternalLinkRecord, link_id, with_for_update=True)
        if link is None:
            return False
        if link.read_calendar_id != calendar_id:
            return True
        await session.execute(
            delete(SchedulingExternalEventRecord).where(
                SchedulingExternalEventRecord.link_id == link_id
            )
        )
        for item in events:
            if not item.valid:
                continue
            session.add(
                SchedulingExternalEventRecord(
                    id=uuid4(), link_id=link_id, external_id=item.external_id[:1024],
                    title=item.title[:TITLE_LENGTH], all_day=item.all_day,
                    starts_on=item.starts_on if item.all_day else None,
                    ends_on=item.ends_on if item.all_day else None,
                    starts_at=None if item.all_day else item.starts_at,
                    ends_at=None if item.all_day else item.ends_at,
                    location=item.location[:LOCATION_LENGTH] or None,
                    description=item.description[:DESCRIPTION_LENGTH] or None,
                )
            )  # fmt: skip
        link.last_sync_at = now
    return True


async def event_links_due(
    session_factory: async_sessionmaker[AsyncSession],
    every: timedelta,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[UUID]:
    """Active display-copy links not copied within ``every``, or asked to be
    copied again since (an event was just added to them)."""

    now = clock()
    async with session_factory() as session:
        rows = await session.scalars(
            select(SchedulingExternalLinkRecord).where(
                SchedulingExternalLinkRecord.status == ACTIVE,
                SchedulingExternalLinkRecord.read_events,
            )
        )
        return [
            row.id
            for row in rows
            if row.last_sync_at is None
            or now - row.last_sync_at >= every
            or (row.sync_requested_at is not None and row.sync_requested_at > row.last_sync_at)
        ]


async def links_due(
    session_factory: async_sessionmaker[AsyncSession],
    every: timedelta,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[UUID]:
    """Active read links whose last good sync is older than ``every`` (the
    polling fallback when push notices don't arrive)."""

    now = clock()
    async with session_factory() as session:
        rows = await session.scalars(
            select(SchedulingExternalLinkRecord).where(
                SchedulingExternalLinkRecord.status == ACTIVE,
                SchedulingExternalLinkRecord.read_busy,
            )
        )
        return [
            row.id
            for row in rows
            if row.last_sync_at is None
            or now - row.last_sync_at >= every
            or (row.sync_requested_at is not None and row.sync_requested_at > row.last_sync_at)
        ]


@dataclass(frozen=True, slots=True)
class WatchChannel:
    resource_id: str
    expires_at: datetime


class ExternalWatchPort(Protocol):
    """Asks the provider to post a notice to us when the outside calendar
    changes. Notices carry no details; they only trigger a re-read."""

    async def watch(self, credentials_ref: str, *, channel_id: str) -> WatchChannel: ...

    async def stop(self, credentials_ref: str, *, channel_id: str, resource_id: str) -> None: ...


async def request_sync(
    session_factory: async_sessionmaker[AsyncSession],
    channel_id: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """A change notice arrived on ``channel_id``: re-read that link next round.
    False when no active link owns the channel."""

    async with session_factory() as session, session.begin():
        link = await session.scalar(
            select(SchedulingExternalLinkRecord).where(
                SchedulingExternalLinkRecord.watch_channel_id == channel_id,
                SchedulingExternalLinkRecord.status == ACTIVE,
            )
        )
        if link is None:
            return False
        link.sync_requested_at = clock()
        return True
