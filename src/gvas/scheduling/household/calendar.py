"""Household members and the counter display's read-only view: the copied
Google events for a date range, each tagged with its member and, for
vacation and work blocks, its ring."""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, literal, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.engine import SchedulingEngine, owner_principal
from gvas.scheduling.core.records import (
    SchedulingExternalEventRecord,
    SchedulingExternalLinkRecord,
    SchedulingResourceRecord,
)
from gvas.scheduling.core.sync import RECONNECT
from gvas.scheduling.household.records import HouseholdMemberRecord
from gvas.scheduling.household.rules import VACATION, WORKING, block_kind
from gvas.scheduling.household.screen import HouseholdScreen, StatusTag, first_tag

MEMBER = "member"
GROUP = "group"
#: A copy older than this is shown as out of date on the screen.
STALE_AFTER = timedelta(minutes=15)
MAX_RANGE = timedelta(days=70)
#: A pilot family's own calendar, kept in Oma's database (no outside copy).
OMA_CALENDAR = "oma"
#: An event's title, place and notes as one lowercase string (curly
#: apostrophes made straight). Migration 0088 indexes exactly this text.
EVENT_TEXT = (
    "lower(replace(title || ' ' || coalesce(location, '') || ' '"
    " || coalesce(description, ''), '\u2019', ''''))"
)


def event_text() -> Any:
    return literal_column(EVENT_TEXT, String)


@dataclass(frozen=True, slots=True)
class Member:
    id: UUID
    name: str
    color: str | None
    is_group: bool
    position: int
    ring_rank: int
    work_blocks: bool
    own_calendar: bool = True
    does_chores: bool = True


@dataclass(frozen=True, slots=True)
class DisplayEvent:
    id: UUID
    member_id: UUID
    title: str
    all_day: bool
    #: ``date`` for all-day events (end exclusive), ``datetime`` otherwise.
    start: date | datetime
    end: date | datetime
    block: str | None
    #: The status tag it puts on the day (all-day events only).
    tag: UUID | None = None
    #: The tag says the person is away for chores.
    away: bool = False
    #: Google's address and notes, for the screen's detail card only.
    location: str = ""
    notes: str = ""
    #: The event's id on its Google calendar (for edit and delete).
    external_id: str = ""


@dataclass(frozen=True, slots=True)
class Ring:
    member_id: UUID
    block: str


@dataclass(frozen=True, slots=True)
class HouseholdView:
    time_zone: str
    members: list[Member]
    events: list[DisplayEvent]
    #: Outer to inner.
    rings: list[Ring]
    synced_at: datetime | None
    stale: bool
    needs_reconnect: bool
    #: Status tags, outer to inner (rings and fills on the screen).
    tags: tuple[StatusTag, ...] = ()


def ring_order(members: list[Member]) -> list[Ring]:
    """Vacations outermost by rank, then work blocks inside them by rank."""

    ranked = sorted(members, key=lambda member: member.ring_rank)
    return [Ring(member.id, VACATION) for member in ranked] + [
        Ring(member.id, WORKING) for member in ranked if member.work_blocks
    ]


class HouseholdCalendar:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = session_factory
        self._clock = clock

    async def add_member(
        self,
        business_id: UUID,
        *,
        name: str,
        time_zone: str,
        color: str | None = None,
        is_group: bool = False,
        ring_rank: int | None = None,
        work_blocks: bool = False,
    ) -> UUID:
        existing = await self.members(business_id)
        setup = await SchedulingEngine(self._sessions, clock=self._clock).create_calendar(
            business_id,
            name=name,
            time_zone=time_zone,
            owner=owner_principal(business_id),
            kind="household",
            resource_kind=GROUP if is_group else MEMBER,
            color=color,
        )
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdMemberRecord(
                    resource_id=setup.resource_id, business_id=business_id, is_group=is_group,
                    position=len(existing),
                    ring_rank=len(existing) if ring_rank is None else ring_rank,
                    work_blocks=work_blocks,
                )
            )  # fmt: skip
        return setup.resource_id

    async def members(self, business_id: UUID) -> list[Member]:
        async with self._sessions() as session:
            rows = await session.execute(
                select(HouseholdMemberRecord, SchedulingResourceRecord)
                .join(
                    SchedulingResourceRecord,
                    SchedulingResourceRecord.id == HouseholdMemberRecord.resource_id,
                )
                .where(
                    HouseholdMemberRecord.business_id == business_id,
                    SchedulingResourceRecord.business_id == business_id,
                    SchedulingResourceRecord.active,
                )
                .order_by(HouseholdMemberRecord.position)
            )
            return [
                Member(
                    resource.id,
                    resource.name,
                    resource.color,
                    member.is_group,
                    member.position,
                    member.ring_rank,
                    member.work_blocks,
                    member.text_events and not member.is_group,
                    member.does_chores,
                )  # fmt: skip
                for member, resource in rows.tuples()
            ]

    async def time_zone(self, business_id: UUID) -> str:
        async with self._sessions() as session:
            zone = await session.scalar(
                select(SchedulingResourceRecord.time_zone)
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(HouseholdMemberRecord.business_id == business_id)
                .order_by(HouseholdMemberRecord.position)
                .limit(1)
            )
        return zone or "UTC"

    async def view(self, business_id: UUID, start: date, end: date) -> HouseholdView:
        """Everything from ``start`` up to ``end`` (exclusive), in the
        household's zone. Ranges are capped so one call stays small."""

        if end <= start or end - start > MAX_RANGE:
            raise ValueError("the range must be 1 to 70 days")
        return await self._view(business_id, start, end, ())

    async def find(
        self, business_id: UUID, words: Collection[str], start: date, end: date
    ) -> HouseholdView:
        """Events from ``start`` up to ``end`` whose title, place or notes
        contain any of ``words`` (lowercase), read through the word index.
        A loose first pass: callers still match the words themselves."""

        if end <= start or not words:
            raise ValueError("need a range and words")
        return await self._view(business_id, start, end, tuple(words))

    async def _view(
        self, business_id: UUID, start: date, end: date, words: tuple[str, ...]
    ) -> HouseholdView:
        members = await self.members(business_id)
        tags = await HouseholdScreen(self._sessions, clock=self._clock).tags(business_id)
        zone_name = await self.time_zone(business_id)
        zone = ZoneInfo(zone_name)
        by_id = {member.id: member for member in members}
        window_start = datetime.combine(start, time(), zone)
        window_end = datetime.combine(end, time(), zone)
        async with self._sessions() as session:
            links = list(
                await session.scalars(
                    select(SchedulingExternalLinkRecord).where(
                        SchedulingExternalLinkRecord.business_id == business_id,
                        SchedulingExternalLinkRecord.read_events,
                        SchedulingExternalLinkRecord.resource_id.in_(list(by_id)),
                    )
                )
            )
            member_of = {link.id: link.resource_id for link in links}
            rows = list(
                await session.scalars(
                    select(SchedulingExternalEventRecord)
                    .where(
                        SchedulingExternalEventRecord.link_id.in_(list(member_of)),
                        or_(
                            and_(
                                SchedulingExternalEventRecord.all_day,
                                SchedulingExternalEventRecord.starts_on < end,
                                SchedulingExternalEventRecord.ends_on > start,
                            ),
                            and_(
                                ~SchedulingExternalEventRecord.all_day,
                                SchedulingExternalEventRecord.starts_at < window_end,
                                SchedulingExternalEventRecord.ends_at > window_start,
                            ),
                        ),
                        or_(
                            *(
                                event_text().contains(spelling, autoescape=True)
                                for word in words
                                # Python lowercases a last capital sigma to ς;
                                # Postgres may give σ.
                                for spelling in {word, word.replace("ς", "σ")}
                            )
                        )
                        if words
                        else literal(True),
                    )
                    .order_by(
                        SchedulingExternalEventRecord.starts_on,
                        SchedulingExternalEventRecord.starts_at,
                    )
                )
            )
        events: list[DisplayEvent] = []
        for row in rows:
            member = by_id[member_of[row.link_id]]
            begins: date | datetime | None
            finishes: date | datetime | None
            if row.all_day:
                begins, finishes = row.starts_on, row.ends_on
            else:
                begins = row.starts_at.astimezone(zone) if row.starts_at else None
                finishes = row.ends_at.astimezone(zone) if row.ends_at else None
            if begins is None or finishes is None:
                continue
            kind = block_kind(row.title, all_day=row.all_day, work_blocks=member.work_blocks)
            tag = first_tag(tags, row.title, member.id) if row.all_day else None
            events.append(
                DisplayEvent(
                    row.id,
                    member.id,
                    row.title,
                    row.all_day,
                    begins,
                    finishes,
                    kind,
                    tag.id if tag else None,
                    bool(tag and tag.away),
                    row.location or "",
                    row.description or "",
                    row.external_id,
                )
            )
        # Oma's own calendars are never behind; only copied calendars can be.
        copied = [link for link in links if link.provider != OMA_CALENDAR]
        synced = [link.last_sync_at for link in copied if link.last_sync_at is not None]
        synced_at = min(synced) if len(synced) == len(copied) and synced else None
        if links and not copied:
            synced_at = self._clock()
        return HouseholdView(
            time_zone=zone_name,
            members=members,
            events=events,
            rings=ring_order(members),
            synced_at=synced_at,
            stale=synced_at is None or self._clock() - synced_at > STALE_AFTER,
            needs_reconnect=any(link.status == RECONNECT for link in links),
            tags=tuple(tags),
        )
