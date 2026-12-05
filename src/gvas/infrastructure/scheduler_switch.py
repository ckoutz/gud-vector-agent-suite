"""The per-business scheduler switch: each business books through Calendly
(the default) or through our own scheduling engine, never both.

``SchedulerRouter`` stands where the Calendly (or demo) adapter stood, so
Gus, owner approval and blocks by text keep one interface whichever
calendar a business is on."""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.domain.calendar_blocks import DayHours, Interval
from gvas.domain.identifiers import BusinessId
from gvas.domain.intake import (
    AvailabilityError,
    AvailableSlot,
    BookingKind,
    BookingRequest,
    BookingResult,
)
from gvas.domain.owner import CalendarEvent, CalendarEventSource, TeamMember, VisitEditError
from gvas.domain.ports import AvailabilityPort, BookedEventsPort, ScheduleBlockPort
from gvas.infrastructure.calendly.calendar import MAX_EVENTS, CalendlyBookedEvents
from gvas.infrastructure.calendly.config import CalendlySettings
from gvas.infrastructure.models import Business
from gvas.scheduling.core.engine import SchedulingEngine, owner_principal
from gvas.scheduling.core.model import (
    Actor,
    BlockSource,
    EventStatus,
    IllegalTransitionError,
    NotFoundError,
    PermissionDeniedError,
    SlotTakenError,
    SlotUnavailableError,
)
from gvas.scheduling.field_service.booking import FieldServiceScheduling, Service, VisitDetails

CALENDLY = "calendly"
ENGINE = "engine"
SCHEDULERS = frozenset({CALENDLY, ENGINE})
EVENT_URI_PREFIX = "engine:event:"
SERVICE_URI_PREFIX = "engine:service:"
_DAY_NOTE = "day:"


def _minutes(value: datetime) -> int:
    return value.hour * 60 + value.minute


APPROVAL_HORIZON = timedelta(days=3650)


class EngineAvailability:
    """Our engine behind the existing calendar interfaces, for one business
    at a time: its first active service is what website bookings use."""

    def __init__(
        self,
        engine: SchedulingEngine,
        scheduling: FieldServiceScheduling,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self._engine = engine
        self._scheduling = scheduling
        self._session_factory = session_factory

    async def _service(self, business_id: BusinessId) -> Service:
        service = await self._scheduling.default_service(business_id)
        if service is None:
            raise AvailabilityError("no bookable service is set up on the calendar")
        return service

    def serves(self, business_id: BusinessId) -> bool:
        return True

    async def available_slots(
        self, business_id: BusinessId, start: datetime, end: datetime
    ) -> tuple[AvailableSlot, ...]:
        service = await self._service(business_id)
        slots = await self._scheduling.open_slots(
            business_id, service.service_id, start=start, end=end, requester=Actor.GUS
        )
        # Intake reads the weekday of each opening, so give them in the
        # calendar's own zone: a Friday evening in Los Angeles is Saturday in UTC.
        zone = ZoneInfo(await self._engine.resource_time_zone(business_id, service.resource_id))
        return tuple(
            AvailableSlot(start=slot.start.astimezone(zone), end=slot.end.astimezone(zone))
            for slot in slots
        )

    async def book(self, request: BookingRequest) -> BookingResult:
        service = await self._service(request.business_id)
        uri = f"{SERVICE_URI_PREFIX}{service.service_id}"
        try:
            # The owner approved an earlier offer; a block or daily limit added
            # since then must still close the time. Notice and horizon were met
            # when it was offered, so they aren't checked again.
            still_open = await self._engine.open_slots(
                request.business_id,
                service.resource_id,
                duration=service.duration,
                buffer_before=service.buffer_before,
                buffer_after=service.buffer_after,
                min_notice=timedelta(0),
                horizon=APPROVAL_HORIZON,
                start=request.slot_start,
                end=request.slot_end + timedelta(minutes=1),
                requester=Actor.OWNER,
                purpose="approval",
            )
            if not any(slot.start == request.slot_start for slot in still_open):
                raise SlotTakenError("that time has closed since it was offered")
            event_id = await self._scheduling.book_approved(
                request.business_id,
                service.service_id,
                start=request.slot_start,
                end=request.slot_end,
                title=request.invitee_name,
                details=VisitDetails(
                    name=request.invitee_name,
                    email=request.invitee_email,
                    phone=request.invitee_phone,
                    address=request.address,
                    job_description=request.details,
                ),
                reference=request.reference,
            )
        except SlotTakenError:
            async with self._session_factory() as session:
                site_url = await session.scalar(
                    select(Business.site_url).where(Business.id == request.business_id)
                )
            if not site_url:
                raise AvailabilityError("that time is already booked") from None
            return BookingResult(kind=BookingKind.LINK, link=site_url, event_type_uri=uri)
        return BookingResult(
            kind=BookingKind.BOOKED,
            event_type_uri=uri,
            sends_own_messages=True,
            event_uri=f"{EVENT_URI_PREFIX}{event_id}",
        )

    async def find_booking(self, request: BookingRequest) -> BookingResult | None:
        if request.reference is None:
            return None
        found = await self._scheduling.booking_by_reference(request.business_id, request.reference)
        if found is None:
            return None
        return BookingResult(
            kind=BookingKind.BOOKED,
            event_type_uri=request.event_type_uri,
            event_uri=f"{EVENT_URI_PREFIX}{found}",
        )

    async def booking_event_type_uri(self, business_id: BusinessId) -> str | None:
        service = await self._scheduling.default_service(business_id)
        return None if service is None else f"{SERVICE_URI_PREFIX}{service.service_id}"

    async def cancel_booking(self, business_id: BusinessId, event_uri: str) -> None:
        if not event_uri.startswith(EVENT_URI_PREFIX):
            return
        try:
            event_id = UUID(event_uri.removeprefix(EVENT_URI_PREFIX))
            await self._engine.set_status(
                business_id, event_id, EventStatus.CANCELLED, actor=Actor.SYSTEM
            )
        except (ValueError, NotFoundError, IllegalTransitionError):
            return

    async def upcoming(
        self, business_id: BusinessId, start: datetime, end: datetime
    ) -> tuple[CalendarEvent, ...]:
        visits = await self._scheduling.visits_between(business_id, start, end)
        names = {item.resource_id: item.name for item in await self._engine.resources(business_id)}
        return tuple(
            CalendarEvent(
                source=CalendarEventSource.BOOKING,
                title=event.title,
                start=event.starts_at,
                end=event.ends_at,
                location=booking.address,
                invitee_name=event.title,
                reference=booking.reference,
                event_id=str(event.id),
                status=event.status,
                employee_id=str(event.resource_id),
                employee_name=names.get(event.resource_id),
                assigned=booking.assigned_at is not None,
            )
            for event, booking in visits
        )

    # --- owner changes from the dashboard calendar (V1d) ---

    @staticmethod
    def _event_id(event_id: str) -> UUID:
        try:
            return UUID(event_id)
        except ValueError:
            raise VisitEditError("That visit wasn't found.") from None

    @staticmethod
    def _employee_id(employee_id: str) -> UUID:
        try:
            return UUID(employee_id)
        except ValueError:
            raise VisitEditError("That person wasn't found.") from None

    async def team(self, business_id: BusinessId) -> tuple[TeamMember, ...]:
        service = await self._service(business_id)
        offered = set(await self._scheduling.offering(business_id, service))
        return tuple(
            TeamMember(
                employee_id=str(item.resource_id), name=item.name, color=item.color,
                active=item.active, offers_times=item.resource_id in offered,
            )
            for item in await self._engine.resources(business_id)
        )  # fmt: skip

    async def set_offering(self, business_id: BusinessId, employee_ids: Sequence[str]) -> None:
        if not employee_ids:
            raise VisitEditError("Pick at least one person whose times Gus offers.")
        try:
            await self._scheduling.set_offering(
                business_id, [self._employee_id(item) for item in employee_ids]
            )
        except NotFoundError:
            raise VisitEditError("That person wasn't found.") from None

    async def assign_on_approval(
        self, business_id: BusinessId, reference: str, employee_id: str
    ) -> None:
        try:
            await self._scheduling.remember_assignment(
                business_id, reference.strip().lower(), self._employee_id(employee_id),
                by=owner_principal(business_id),
            )  # fmt: skip
        except NotFoundError:
            raise VisitEditError("That person wasn't found.") from None

    async def move_visit(
        self,
        business_id: BusinessId,
        event_id: str,
        start: datetime,
        end: datetime,
        employee_id: str | None = None,
    ) -> None:
        resource_id = None if employee_id is None else self._employee_id(employee_id)
        owner = owner_principal(business_id)
        try:
            await self._engine.move(
                business_id, self._event_id(event_id), start=start, end=end,
                by=owner, resource_id=resource_id,
            )  # fmt: skip
            if resource_id is not None:
                await self._scheduling.mark_assigned(business_id, self._event_id(event_id), owner)
        except (SlotTakenError, SlotUnavailableError) as error:
            raise VisitEditError(str(error)) from None
        except IllegalTransitionError:
            raise VisitEditError("Only a confirmed visit can be moved.") from None
        except (NotFoundError, PermissionDeniedError):
            raise VisitEditError("That visit wasn't found.") from None
        except ValueError:
            raise VisitEditError("A visit needs to end after it starts.") from None

    async def cancel_visit(self, business_id: BusinessId, event_id: str) -> None:
        try:
            await self._engine.set_status(
                business_id, self._event_id(event_id), EventStatus.CANCELLED,
                actor=Actor.OWNER, by=owner_principal(business_id),
            )  # fmt: skip
        except IllegalTransitionError:
            raise VisitEditError("That visit can't be cancelled now.") from None
        except (NotFoundError, PermissionDeniedError):
            raise VisitEditError("That visit wasn't found.") from None

    async def add_visit(
        self,
        business_id: BusinessId,
        *,
        start: datetime,
        end: datetime,
        name: str,
        email: str | None,
        phone: str | None,
        address: str | None,
        notes: str | None,
        employee_id: str | None = None,
    ) -> str:
        service = await self._service(business_id)
        try:
            booked = await self._scheduling.book_approved(
                business_id, service.service_id, start=start, end=end, title=name,
                details=VisitDetails(
                    name=name, email=email, phone=phone, address=address,
                    job_description=notes,
                ),
                reference=None,
                resource_id=None if employee_id is None else self._employee_id(employee_id),
            )  # fmt: skip
        except (SlotTakenError, SlotUnavailableError) as error:
            raise VisitEditError(str(error)) from None
        except NotFoundError:
            raise VisitEditError("That person wasn't found.") from None
        except ValueError:
            raise VisitEditError("A visit needs to end after it starts.") from None
        return str(booked)

    # --- blocks by text: a date's own hours, kept as text-sourced blocks ---

    async def schedule_timezone(self, business_id: BusinessId) -> str | None:
        service = await self._service(business_id)
        return await self._engine.resource_time_zone(business_id, service.resource_id)

    async def _day(self, business_id: BusinessId, day: date) -> tuple[Service, ZoneInfo]:
        service = await self._service(business_id)
        zone = ZoneInfo(await self._engine.resource_time_zone(business_id, service.resource_id))
        return service, zone

    async def day_hours(self, business_id: BusinessId, day: date) -> DayHours:
        service, zone = await self._day(business_id, day)
        windows = await self._engine.weekly_hours(business_id, service.resource_id)
        hours: list[Interval] = sorted(
            (window.start.hour * 60 + window.start.minute, window.end.hour * 60 + window.end.minute)
            for window in windows
            if window.weekday == day.weekday()
            and (window.effective_from is None or window.effective_from <= day)
            and (window.effective_to is None or day <= window.effective_to)
        )
        start = datetime.combine(day, time(0), tzinfo=zone)
        blocks = [
            block
            for _, block, source, note in await self._engine.blocks_between(
                business_id, service.resource_id, start, start + timedelta(days=1)
            )
            if source is BlockSource.TEXT and note == f"{_DAY_NOTE}{day.isoformat()}"
        ]
        if not blocks:
            return DayHours(intervals=tuple(hours), overridden=False)
        cuts = [
            (
                _minutes(block.start.astimezone(zone)),
                24 * 60
                if block.end.astimezone(zone).date() > day
                else _minutes(block.end.astimezone(zone)),
            )
            for block in blocks
        ]
        free: list[Interval] = []
        cursor = 0
        for low, high in sorted(cuts):
            if low > cursor:
                free.append((cursor, low))
            cursor = max(cursor, high)
        if cursor < 24 * 60:
            free.append((cursor, 24 * 60))
        return DayHours(intervals=tuple(free), overridden=True)

    async def set_day_hours(
        self, business_id: BusinessId, day: date, intervals: tuple[Interval, ...] | None
    ) -> None:
        service, zone = await self._day(business_id, day)
        owner = owner_principal(business_id)
        start = datetime.combine(day, time(0), tzinfo=zone)
        for block_id, _, source, note in await self._engine.blocks_between(
            business_id, service.resource_id, start, start + timedelta(days=1)
        ):
            if source is BlockSource.TEXT and note == f"{_DAY_NOTE}{day.isoformat()}":
                await self._engine.remove_block(business_id, block_id, by=owner)
        if intervals is None:
            return
        cursor = 0
        gaps: list[Interval] = []
        for low, high in sorted(intervals):
            if low > cursor:
                gaps.append((cursor, low))
            cursor = max(cursor, high)
        if cursor < 24 * 60:
            gaps.append((cursor, 24 * 60))
        for low, high in gaps:
            await self._engine.add_block(
                business_id,
                service.resource_id,
                start=start + timedelta(minutes=low),
                end=start + timedelta(minutes=high)
                if high < 24 * 60
                else datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone),
                by=owner,
                source=BlockSource.TEXT,
                note=f"{_DAY_NOTE}{day.isoformat()}",
            )


class SchedulerRouter:
    """Routes each call by the business's ``scheduler`` setting."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        engine: EngineAvailability,
        fallback: AvailabilityPort | None,
        fallback_blocks: ScheduleBlockPort | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._engine = engine
        self._fallback = fallback
        self._fallback_blocks = fallback_blocks

    async def _on_engine(self, business_id: BusinessId) -> bool:
        async with self._session_factory() as session:
            scheduler = await session.scalar(
                select(Business.scheduler).where(Business.id == business_id)
            )
        return scheduler == ENGINE

    async def _calendar(self, business_id: BusinessId) -> AvailabilityPort:
        if await self._on_engine(business_id):
            return self._engine
        if self._fallback is None:
            raise AvailabilityError("no calendar is connected for this business")
        return self._fallback

    async def _blocks(self, business_id: BusinessId) -> ScheduleBlockPort:
        if await self._on_engine(business_id):
            return self._engine
        if self._fallback_blocks is None:
            raise AvailabilityError("blocks are not available for this calendar")
        return self._fallback_blocks

    async def available_slots(
        self, business_id: BusinessId, start: datetime, end: datetime
    ) -> tuple[AvailableSlot, ...]:
        return await (await self._calendar(business_id)).available_slots(business_id, start, end)

    async def book(self, request: BookingRequest) -> BookingResult:
        return await (await self._calendar(request.business_id)).book(request)

    async def find_booking(self, request: BookingRequest) -> BookingResult | None:
        return await (await self._calendar(request.business_id)).find_booking(request)

    async def _editor(self, business_id: BusinessId) -> EngineAvailability:
        if not await self._on_engine(business_id):
            raise VisitEditError("Visits booked through Calendly are changed in Calendly.")
        return self._engine

    async def move_visit(
        self,
        business_id: BusinessId,
        event_id: str,
        start: datetime,
        end: datetime,
        employee_id: str | None = None,
    ) -> None:
        await (await self._editor(business_id)).move_visit(
            business_id, event_id, start, end, employee_id
        )

    async def team(self, business_id: BusinessId) -> tuple[TeamMember, ...]:
        if not await self._on_engine(business_id):
            return ()
        return await self._engine.team(business_id)

    async def set_offering(self, business_id: BusinessId, employee_ids: Sequence[str]) -> None:
        await (await self._editor(business_id)).set_offering(business_id, employee_ids)

    async def assign_on_approval(
        self, business_id: BusinessId, reference: str, employee_id: str
    ) -> None:
        await (await self._editor(business_id)).assign_on_approval(
            business_id, reference, employee_id
        )

    async def cancel_visit(self, business_id: BusinessId, event_id: str) -> None:
        await (await self._editor(business_id)).cancel_visit(business_id, event_id)

    async def add_visit(
        self,
        business_id: BusinessId,
        *,
        start: datetime,
        end: datetime,
        name: str,
        email: str | None,
        phone: str | None,
        address: str | None,
        notes: str | None,
        employee_id: str | None = None,
    ) -> str:
        return await (await self._editor(business_id)).add_visit(
            business_id, start=start, end=end, name=name, email=email, phone=phone,
            address=address, notes=notes, employee_id=employee_id,
        )  # fmt: skip

    async def booking_event_type_uri(self, business_id: BusinessId) -> str | None:
        return await (await self._calendar(business_id)).booking_event_type_uri(business_id)

    async def cancel_booking(self, business_id: BusinessId, event_uri: str) -> None:
        await (await self._calendar(business_id)).cancel_booking(business_id, event_uri)

    def serves(self, business_id: BusinessId) -> bool:
        # Synchronous by contract, so it can't read the switch; the async
        # calls below route by it.
        # With no other calendar, only engine businesses get here at all.
        if self._fallback_blocks is None:
            return self._fallback is None
        return self._fallback_blocks.serves(business_id)

    async def schedule_timezone(self, business_id: BusinessId) -> str | None:
        return await (await self._blocks(business_id)).schedule_timezone(business_id)

    async def day_hours(self, business_id: BusinessId, day: date) -> DayHours:
        return await (await self._blocks(business_id)).day_hours(business_id, day)

    async def set_day_hours(
        self, business_id: BusinessId, day: date, intervals: tuple[Interval, ...] | None
    ) -> None:
        await (await self._blocks(business_id)).set_day_hours(business_id, day, intervals)


class SchedulerBookedEvents:
    """The dashboard's bookings, from whichever calendar the business is on."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        engine: EngineAvailability,
        fallback: BookedEventsPort | None,
    ) -> None:
        self._router_session = session_factory
        self._engine = engine
        self._fallback = fallback

    def serves(self, business_id: BusinessId) -> bool:
        return True

    async def upcoming(
        self, business_id: BusinessId, start: datetime, end: datetime
    ) -> tuple[CalendarEvent, ...]:
        async with self._router_session() as session:
            scheduler = await session.scalar(
                select(Business.scheduler).where(Business.id == business_id)
            )
        if scheduler == ENGINE:
            return await self._engine.upcoming(business_id, start, end)
        if self._fallback is None or not self._fallback.serves(business_id):
            return ()
        return await self._fallback.upcoming(business_id, start, end)


def build_engine_availability(
    session_factory: async_sessionmaker[AsyncSession],
) -> EngineAvailability:
    engine = SchedulingEngine(session_factory)
    return EngineAvailability(
        engine, FieldServiceScheduling(engine, session_factory), session_factory
    )


class UpcomingBookings(Protocol):
    def serves(self, business_id: BusinessId) -> bool: ...

    async def upcoming(
        self, business_id: BusinessId, start: datetime, end: datetime
    ) -> tuple[CalendarEvent, ...]: ...


async def import_bookings(
    session_factory: async_sessionmaker[AsyncSession],
    source: UpcomingBookings,
    business_id: UUID,
    *,
    now: datetime,
    horizon: timedelta = timedelta(days=400),
) -> tuple[int, int]:
    """Copy the business's upcoming bookings onto its engine calendar.

    Returns (copied, skipped). A booking whose time is already taken (one
    copied on an earlier run, or a visit already on the engine) is skipped.
    """

    bid = BusinessId(business_id)
    if not source.serves(bid):
        return 0, 0
    scheduling = SchedulingEngine(session_factory)
    service = await FieldServiceScheduling(scheduling, session_factory).default_service(business_id)
    if service is None:
        raise SystemExit("set the business up on the engine before switching")
    events = await source.upcoming(bid, now, now + horizon)
    if len(events) >= MAX_EVENTS:
        # The reader stops at MAX_EVENTS; switching on a partial copy would
        # offer times that are already booked.
        raise SystemExit(f"{len(events)}+ upcoming bookings: too many to copy safely")
    copied = skipped = 0
    for event in events:
        end = event.end or event.start + service.duration
        if end <= now:
            continue
        try:
            await scheduling.add_event(
                business_id,
                service.resource_id,
                start=event.start,
                end=end,
                title=event.invitee_name or event.title,
                by=owner_principal(business_id),
            )
        except SlotTakenError:
            skipped += 1
        else:
            copied += 1
    return copied, skipped


async def copy_calendly_bookings(
    session_factory: async_sessionmaker[AsyncSession],
    settings: CalendlySettings,
    business_id: UUID,
    *,
    now: datetime,
) -> tuple[int, int]:
    async with httpx.AsyncClient(follow_redirects=False) as client:
        return await import_bookings(
            session_factory, CalendlyBookedEvents(settings, client), business_id, now=now
        )
