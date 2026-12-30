"""Once a night, read each copied calendar from Google (read only) and count
how far Oma's copy has drifted from it. Counts only: no titles leave here."""

import logging
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.records import (
    SchedulingExternalEventRecord,
    SchedulingExternalLinkRecord,
)
from gvas.scheduling.core.sync import (
    ACTIVE,
    DESCRIPTION_LENGTH,
    EVENTS_AHEAD,
    EVENTS_BEHIND,
    LOCATION_LENGTH,
    RECONNECT,
    TITLE_LENGTH,
    ExternalEventsPort,
)

logger = logging.getLogger(__name__)

#: The copy is up to one sync old, so its window edges can differ by minutes;
#: only events inside both windows, a day in from each edge, are compared.
EDGE = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Drift:
    calendars: int = 0
    #: On Google but not in the copy.
    missing: int = 0
    #: In the copy but gone from Google.
    extra: int = 0
    #: Same event and times; a different title, place or notes.
    changed: int = 0
    #: Calendars Google wouldn't read this time.
    unreadable: int = 0

    @property
    def mismatches(self) -> int:
        return self.missing + self.extra + self.changed

    def __add__(self, other: "Drift") -> "Drift":
        return Drift(
            self.calendars + other.calendars,
            self.missing + other.missing,
            self.extra + other.extra,
            self.changed + other.changed,
            self.unreadable + other.unreadable,
        )

    def __str__(self) -> str:
        return (
            f"{self.calendars} calendars, {self.mismatches} mismatches"
            f" ({self.missing} missing, {self.extra} extra, {self.changed} changed),"
            f" {self.unreadable} unreadable"
        )


class DriftReport(Protocol):
    async def report(self, day: date, drift: dict[UUID, Drift]) -> None: ...


Key = tuple[str, bool, Any, Any]
Words = tuple[str, str | None, str | None]


async def calendar_drift(
    sessions: async_sessionmaker[AsyncSession],
    provider: ExternalEventsPort,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    household: UUID | None = None,
) -> dict[UUID, Drift]:
    """Each household's drift, over every active copied calendar."""

    async with sessions() as session:
        query = select(SchedulingExternalLinkRecord).where(
            SchedulingExternalLinkRecord.status.in_((ACTIVE, RECONNECT)),
            SchedulingExternalLinkRecord.read_events,
            SchedulingExternalLinkRecord.credentials_ref.is_not(None),
            SchedulingExternalLinkRecord.read_calendar_id.is_not(None),
        )
        if household is not None:
            query = query.where(SchedulingExternalLinkRecord.business_id == household)
        links = [
            (link.id, link.business_id, link.status, link.credentials_ref, link.read_calendar_id)
            for link in await session.scalars(query)
        ]
    drift: dict[UUID, Drift] = {}
    for link_id, business_id, status, credentials, calendar_id in links:
        assert credentials is not None and calendar_id is not None
        # A calendar waiting to be reconnected still shows its old copy.
        found = (
            Drift(calendars=1, unreadable=1)
            if status == RECONNECT
            else await _link_drift(sessions, provider, link_id, credentials, calendar_id, clock())
        )
        drift[business_id] = drift.get(business_id, Drift()) + found
    return drift


async def _link_drift(
    sessions: async_sessionmaker[AsyncSession],
    provider: ExternalEventsPort,
    link_id: UUID,
    credentials: str,
    calendar_id: str,
    now: datetime,
) -> Drift:
    start, end = now - EVENTS_BEHIND, now + EVENTS_AHEAD
    try:
        events = await provider.events(credentials, calendar_id, start, end)
    except Exception:
        logger.warning("calendar drift: one calendar couldn't be read", exc_info=True)
        return Drift(calendars=1, unreadable=1)
    inside = (start + EDGE, end - EDGE)
    google: dict[Key, list[Words]] = {}
    for item in events:
        if not item.valid:
            continue
        key: Key = (
            item.external_id[:1024],
            item.all_day,
            item.starts_on if item.all_day else item.starts_at,
            item.ends_on if item.all_day else item.ends_at,
        )
        if _inside(key, inside):
            google.setdefault(key, []).append(
                (
                    item.title[:TITLE_LENGTH],
                    item.location[:LOCATION_LENGTH] or None,
                    item.description[:DESCRIPTION_LENGTH] or None,
                )
            )
    async with sessions() as session:
        rows = await session.scalars(
            select(SchedulingExternalEventRecord).where(
                SchedulingExternalEventRecord.link_id == link_id
            )
        )
        copy: dict[Key, list[Words]] = {}
        for row in rows:
            key = (
                row.external_id,
                row.all_day,
                row.starts_on if row.all_day else row.starts_at,
                row.ends_on if row.all_day else row.ends_at,
            )
            if _inside(key, inside):
                copy.setdefault(key, []).append((row.title, row.location, row.description))
    missing = extra = changed = 0
    for key in google.keys() | copy.keys():
        theirs, ours = Counter(google.get(key, [])), Counter(copy.get(key, []))
        gone, added = theirs - ours, ours - theirs
        same_place = min(gone.total(), added.total())
        changed += same_place
        missing += gone.total() - same_place
        extra += added.total() - same_place
    return Drift(calendars=1, missing=missing, extra=extra, changed=changed)


def _inside(key: Key, window: tuple[datetime, datetime]) -> bool:
    start, end = key[2], key[3]
    if key[1]:
        start, end = datetime.combine(start, time(), UTC), datetime.combine(end, time(), UTC)
    return bool(start >= window[0] and end <= window[1])


class NightlyCalendarDrift:
    """Counts the drift once a day from ``hour`` local time; logs every
    household's counts and hands them to ``report`` (Cameron only)."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        provider: ExternalEventsPort,
        report: DriftReport | None,
        *,
        zone: str = "America/Los_Angeles",
        hour: int = 3,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._provider = provider
        self._report = report
        self._zone = ZoneInfo(zone)
        self._hour = hour
        self._clock = clock
        self._done: date | None = None

    async def run_due(self) -> dict[UUID, Drift] | None:
        local = self._clock().astimezone(self._zone)
        if local.hour < self._hour or self._done == local.date():
            return None
        self._done = local.date()
        drift = await calendar_drift(self._sessions, self._provider, clock=self._clock)
        for household, found in drift.items():
            logger.info("calendar drift %s: %s", household, found)
        if self._report is not None and drift:
            await self._report.report(local.date(), drift)
        return drift


def drift_text(day: date, drift: Iterable[tuple[UUID, Drift]]) -> str:
    lines = [f"Oma's calendar copy vs Google, {day:%a %b %-d}:"]
    for household, found in drift:
        lines.append(f"- household {household}: {found}")
    lines.append("")
    lines.append("Counts only. 0 mismatches means the copy matches Google.")
    return "\n".join(lines)
