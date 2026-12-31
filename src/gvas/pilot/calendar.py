"""Oma's own calendar for pilot families: events kept in Oma's database, no
Google. Each member (and the Family) gets an ``oma`` calendar link whose
events the counter screen, Coming up and the morning summary read exactly
like a copied Google calendar. Only a pilot family's household can have one;
Cameron's household stays on Google."""

import calendar as months
from collections.abc import Callable
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.google_calendar import GoogleVisitWriter
from gvas.infrastructure.household_google import HouseholdEventsUnavailableError
from gvas.pilot.records import PilotFamilyRecord
from gvas.scheduling.core.records import SchedulingExternalEventRecord, SchedulingExternalLinkRecord
from gvas.scheduling.household.calendar import OMA_CALENDAR
from gvas.scheduling.household.records import HouseholdMemberRecord

#: Not "active": the outside-calendar sync never reads, writes or watches these.
LOCAL = "local"
#: How many years of a birthday or anniversary are kept ahead.
YEARS_AHEAD = 10
_YEARLY = "RRULE:FREQ=YEARLY"
_GONE = "That event isn't on the calendar any more."


def _yearly_days(first: date, rule: str) -> list[date]:
    """The dates of a yearly all-day series; Feb 29 falls on Feb 28 otherwise."""

    last_of_feb = "BYMONTHDAY=-1" in rule
    days = []
    for year in range(first.year, first.year + YEARS_AHEAD):
        if last_of_feb:
            days.append(date(year, 2, months.monthrange(year, 2)[1]))
        else:
            try:
                days.append(first.replace(year=year))
            except ValueError:
                continue
    return days


class PilotEventWriter:
    """Adds, changes and deletes a pilot family's events in Oma's own
    calendar. Same calls as the Google writer, so the screen and Oma's
    YES-confirmed changes work unchanged; a household that isn't a pilot
    family is refused."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def open(self, business_id: UUID) -> None:
        """Gives every member of a pilot family (and the Family) its calendar."""

        async with self._sessions() as session, session.begin():
            await self._family(session, business_id)
            members = await session.scalars(
                select(HouseholdMemberRecord.resource_id).where(
                    HouseholdMemberRecord.business_id == business_id
                )
            )
            for member in list(members):
                await self._calendar(session, business_id, member)

    async def _family(self, session: AsyncSession, business_id: UUID) -> None:
        # Locked, so two writes for one family can't make two calendars for a member.
        family = await session.get(PilotFamilyRecord, business_id, with_for_update=True)
        if family is None:
            raise HouseholdEventsUnavailableError("Oma's own calendar is only for pilot families.")

    async def _calendar(self, session: AsyncSession, business_id: UUID, member: UUID) -> UUID:
        link = await session.scalar(
            select(SchedulingExternalLinkRecord.id).where(
                SchedulingExternalLinkRecord.business_id == business_id,
                SchedulingExternalLinkRecord.resource_id == member,
                SchedulingExternalLinkRecord.provider == OMA_CALENDAR,
            )
        )
        if link is not None:
            return link
        made, now = uuid4(), self._clock()
        session.add(
            SchedulingExternalLinkRecord(
                id=made, business_id=business_id, resource_id=member, provider=OMA_CALENDAR,
                read_busy=False, write_events=False, read_events=True, status=LOCAL,
                last_sync_at=now, created_at=now,
            )
        )  # fmt: skip
        await session.flush()
        return made

    async def _target(
        self, session: AsyncSession, business_id: UUID, member_id: UUID | None
    ) -> UUID:
        """The family's calendar link for ``member_id`` (None: the Family)."""

        await self._family(session, business_id)
        query = select(HouseholdMemberRecord.resource_id).where(
            HouseholdMemberRecord.business_id == business_id
        )
        if member_id is None:
            query = query.where(HouseholdMemberRecord.is_group)
        else:
            query = query.where(HouseholdMemberRecord.resource_id == member_id)
        member = await session.scalar(query.order_by(HouseholdMemberRecord.position).limit(1))
        if member is None:
            raise HouseholdEventsUnavailableError(
                "The family has no Family calendar."
                if member_id is None
                else "That person isn't in this family."
            )
        return await self._calendar(session, business_id, member)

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
    ) -> None:
        timed = isinstance(start, datetime) and isinstance(end, datetime)
        if recurrence and (timed or not recurrence.startswith(_YEARLY)):
            raise HouseholdEventsUnavailableError("Oma's calendar only repeats yearly dates.")
        ref = GoogleVisitWriter.google_event_id(str(event_id))
        spans: list[tuple[str, datetime | date, datetime | date]] = [(ref, start, end)]
        if recurrence:
            first = start.date() if isinstance(start, datetime) else start
            last = end.date() if isinstance(end, datetime) else end
            spans = [
                (f"{ref}_{day:%Y%m%d}", day, day + (last - first))
                for day in _yearly_days(first, recurrence)
            ]
        async with self._sessions() as session, session.begin():
            link = await self._target(session, business_id, member_id)
            # The same event id adds it once: a retry replaces the first try.
            await session.execute(
                delete(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.link_id == link, self._is(ref)
                )
            )
            for external_id, begins, finishes in spans:
                session.add(
                    SchedulingExternalEventRecord(
                        id=uuid4(), link_id=link, external_id=external_id, title=title[:255],
                        all_day=not timed,
                        starts_on=None if timed else begins, ends_on=None if timed else finishes,
                        starts_at=begins if timed else None, ends_at=finishes if timed else None,
                        location=location[:1024] or None, description=description or None,
                    )
                )  # fmt: skip

    @staticmethod
    def _is(ref: str) -> ColumnElement[bool]:
        """The event ``ref``, or each date of its yearly series."""

        return or_(
            SchedulingExternalEventRecord.external_id == ref,
            SchedulingExternalEventRecord.external_id.startswith(ref + "_", autoescape=True),
        )

    async def delete(self, business_id: UUID, *, event_id: UUID, member_id: UUID | None) -> None:
        """Takes back an event ``add`` made (all of a yearly series)."""

        ref = GoogleVisitWriter.google_event_id(str(event_id))
        async with self._sessions() as session, session.begin():
            link = await self._target(session, business_id, member_id)
            await session.execute(
                delete(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.link_id == link, self._is(ref)
                )
            )

    async def others(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> bool:
        """Oma's own calendar has no guests."""

        return False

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
        timed = isinstance(start, datetime) and isinstance(end, datetime)
        async with self._sessions() as session, session.begin():
            link = await self._target(session, business_id, member_id)
            changed = await session.execute(
                update(SchedulingExternalEventRecord)
                .where(
                    SchedulingExternalEventRecord.link_id == link,
                    SchedulingExternalEventRecord.external_id == google_id,
                )
                .values(
                    all_day=not timed,
                    starts_on=None if timed else start,
                    ends_on=None if timed else end,
                    starts_at=start if timed else None,
                    ends_at=end if timed else None,
                    **({} if title is None else {"title": title[:255]}),
                    **({} if location is None else {"location": location[:1024] or None}),
                    **({} if description is None else {"description": description or None}),
                )  # fmt: skip
            )
            if not changed.rowcount:  # type: ignore[attr-defined]
                raise HouseholdEventsUnavailableError(_GONE)

    async def remove(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> None:
        """Deletes one event (one date of a yearly series) for good."""

        async with self._sessions() as session, session.begin():
            link = await self._target(session, business_id, member_id)
            await session.execute(
                delete(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.link_id == link,
                    SchedulingExternalEventRecord.external_id == google_id,
                )
            )
