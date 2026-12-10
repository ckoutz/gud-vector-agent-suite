"""Texts Oma starts herself: the 7 AM morning summary (also kept for the
counter screen until noon), a nudge an hour before an appointment, a 5 PM
nudge for to-dos due and still open, the weekly house text (to Cam only), and
the one next-morning re-ask about an invitation he hasn't placed (to Cam only).
Never in quiet hours, each sent once, and at most ``NUDGES_PER_DAY`` of them a
day."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy import text as sql
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.calendar import DisplayEvent, HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display_events import KEPT_OFF_SCREEN
from gvas.scheduling.household.house import HouseholdHouse
from gvas.scheduling.household.pictures import ASK
from gvas.scheduling.household.records import (
    HouseholdDisplayLinkRecord,
    HouseholdNudgeRecord,
    HouseholdPictureRecord,
    HouseholdTextConsentRecord,
)
from gvas.scheduling.household.reminders import (
    HouseholdReminders,
    ReminderError,
    ReminderTexter,
    in_quiet_hours,
)
from gvas.scheduling.household.routines import calendar_working_days
from gvas.scheduling.household.weather import HouseholdWeather

logger = logging.getLogger(__name__)

MORNING_AT, MORNING_UNTIL = time(7), time(9)
SCREEN_UNTIL = time(12)
CHORES_AT, CHORES_UNTIL = time(17), time(21)
HOUSE_AT, HOUSE_UNTIL = time(10), time(12)
APPOINTMENT_BEFORE = timedelta(hours=1)
NUDGES_PER_DAY = 6


def _at(value: date | datetime, zone: ZoneInfo) -> str:
    if not isinstance(value, datetime):
        return ""
    local = value.astimezone(zone)
    return local.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def _appointment_key(event: DisplayEvent) -> str:
    # A calendar copy gets new row ids; Google's own id (or the title) stays put.
    ref = event.external_id or event.title
    return f"appointment:{ref[:120]}:{event.start.isoformat()}"


class HouseholdMorning:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        weather: HouseholdWeather | None = None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._weather = weather
        self._clock = clock
        self._calendar = HouseholdCalendar(sessions, clock=clock)
        self._reminders = HouseholdReminders(sessions, clock=clock)
        self._chores = HouseholdChores(sessions, clock=clock)
        self._house = HouseholdHouse(
            sessions, working=calendar_working_days(self._calendar), clock=clock
        )

    async def _today(self, business_id: UUID) -> tuple[ZoneInfo, datetime, list[DisplayEvent]]:
        zone = await self._reminders.zone(business_id)
        now = self._clock().astimezone(zone)
        view = await self._calendar.view(business_id, now.date(), now.date() + timedelta(days=1))
        names = {member.id: member.name for member in view.members}
        events = [e for e in view.events if KEPT_OFF_SCREEN not in e.notes]
        self._names = names
        return zone, now, events

    async def summary(self, business_id: UUID) -> str:
        """Today on one card: events, to-dos due, weather and anything unusual."""

        zone, now, events = await self._today(business_id)
        today, names = now.date(), self._names
        lines = [f"Good morning! {today:%A, %B} {today.day}."]
        timed = sorted((e for e in events if not e.all_day), key=lambda e: e.start)
        whole = [e for e in events if e.all_day]

        def who(event: DisplayEvent) -> str:
            return f" ({names[event.member_id]})" if event.member_id in names else ""

        if timed:
            lines.append("Today: " + "; ".join(f"{_at(e.start, zone)} {e.title}{who(e)}"
                                               for e in timed))  # fmt: skip
        if whole:
            lines.append("All day: " + "; ".join(f"{e.title}{who(e)}" for e in whole))
        if not events:
            lines.append("Nothing on the calendar today.")
        due = await self._due(business_id, zone, today)
        if due:
            lines.append("To-dos due: " + ", ".join(due) + ".")
        house = await self._house.open_this_week(business_id, today)
        if house:
            lines.append("House this week: " + ", ".join(j.name for j in house) + ".")
        weather = await self._weather.now(business_id, zone.key) if self._weather else None
        day = next((d for d in weather.days if d.day == today), None) if weather else None
        if day is not None:
            rain = f", {day.rain}% chance of rain" if day.rain >= 30 else ""
            lines.append(f"Weather: {day.condition.lower()}, high {day.high}°, "
                         f"low {day.low}°{rain}.")  # fmt: skip
        unusual = []
        if timed and isinstance(timed[0].start, datetime):
            first = timed[0].start.astimezone(zone)
            if first.time() < time(8):
                unusual.append(f"Early start: {timed[0].title} at {_at(first, zone)}.")
        if day is not None and day.rain >= 60:
            unusual.append("Bring an umbrella.")
        return "\n".join(lines + unusual)

    async def _due(self, business_id: UUID, zone: ZoneInfo, today: date) -> list[str]:
        """Shared to-dos due by today and still open."""

        return [chore.text for chore in await self._chores.board(business_id, zone)
                if chore.done_at is None and chore.due_on is not None
                and chore.due_on <= today]  # fmt: skip

    async def screen_summary(self, business_id: UUID) -> str | None:
        """This morning's summary for the counter screen, until noon."""

        zone = await self._reminders.zone(business_id)
        now = self._clock().astimezone(zone)
        if not MORNING_AT <= now.time() < SCREEN_UNTIL:
            return None
        async with self._sessions() as session:
            row = await session.get(
                HouseholdNudgeRecord, (business_id, f"morning:{now.date().isoformat()}")
            )
        return row.text if row is not None else None

    async def claim(
        self, business_id: UUID, key: str, day: date, *, counts: bool, text: str = ""
    ) -> bool:
        async with self._sessions() as session, session.begin():
            # One claim at a time per household, so two workers can't both take the last slot.
            await session.execute(
                sql("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"household.nudges:{business_id}"},
            )
            if counts:
                sent = await session.scalar(
                    select(func.count()).select_from(HouseholdNudgeRecord).where(
                        HouseholdNudgeRecord.business_id == business_id,
                        HouseholdNudgeRecord.day == day, HouseholdNudgeRecord.counts,
                    )
                )  # fmt: skip
                if (sent or 0) >= NUDGES_PER_DAY:
                    return False
            claimed = await session.execute(
                insert(HouseholdNudgeRecord)
                .values(
                    business_id=business_id,
                    key=key,
                    day=day,
                    counts=counts,
                    text=text,
                    sent_at=self._clock(),
                )  # fmt: skip
                .on_conflict_do_nothing()
                .returning(HouseholdNudgeRecord.key)
            )
            return claimed.first() is not None

    async def _unclaim(self, business_id: UUID, keys: list[str]) -> None:
        async with self._sessions() as session, session.begin():
            await session.execute(
                delete(HouseholdNudgeRecord).where(
                    HouseholdNudgeRecord.business_id == business_id,
                    HouseholdNudgeRecord.key.in_(keys),
                )
            )

    async def _text(
        self,
        texter: ReminderTexter | None,
        business_id: UUID,
        text: str,
        key: str,
        only: UUID | None = None,
    ) -> None:
        if texter is None:
            return
        for recipient in await self._reminders.recipients(business_id):
            if only is not None and recipient.member_id != only:
                continue
            await texter.send(business_id, recipient.phone, text, key=f"{key}:{recipient.phone}")

    async def _households(self) -> list[UUID]:
        async with self._sessions() as session:
            texted = await session.scalars(
                select(HouseholdTextConsentRecord.business_id).where(
                    HouseholdTextConsentRecord.revoked_at.is_(None)
                )
            )
            # A paired screen gets its morning card even with nobody to text.
            screens = await session.scalars(
                select(HouseholdDisplayLinkRecord.business_id).where(
                    HouseholdDisplayLinkRecord.revoked_at.is_(None)
                )
            )
            return sorted(set(texted) | set(screens))

    async def send_due(self, texter: ReminderTexter | None) -> int:
        """One round for every household: whatever is due now goes out once."""

        sent = 0
        for business_id in await self._households():
            try:
                sent += await self._round(business_id, texter)
            except Exception:
                logger.exception("household morning round failed; retrying next round")
        return sent

    async def _round(self, business_id: UUID, texter: ReminderTexter | None) -> int:
        zone = await self._reminders.zone(business_id)
        now = self._clock().astimezone(zone)
        if in_quiet_hours(now, zone):
            return 0
        today, sent = now.date(), 0
        textable = (
            texter is not None
            and await self._reminders.morning_texts(business_id)
            and bool(await self._reminders.recipients(business_id))
        )
        if MORNING_AT <= now.time() < MORNING_UNTIL:
            key = f"morning:{today.isoformat()}"
            text = await self.summary(business_id)
            if await self.claim(business_id, key, today, counts=textable, text=text):
                sent += await self._send(texter, business_id, text, [key]) if textable else 0
        if not textable:
            # Only the screen's card; claim nothing a later "yes" to texts would need.
            return sent
        _, _, events = await self._today(business_id)
        soon = [e for e in events if not e.all_day and isinstance(e.start, datetime)
                and now < e.start <= now + APPOINTMENT_BEFORE]  # fmt: skip
        fresh = [
            event for event in soon
            if await self.claim(business_id, _appointment_key(event), today, counts=False)
        ]  # fmt: skip
        if fresh:
            key = f"appointments:{fresh[0].id}:{now.isoformat()}"
            if await self.claim(business_id, key, today, counts=True):
                text = "In about an hour: " + "; ".join(
                    f"{e.title} at {_at(e.start, zone)}" for e in fresh
                )
                keys = [key] + [_appointment_key(e) for e in fresh]
                sent += await self._send(texter, business_id, text, keys)
        if MORNING_AT <= now.time() < MORNING_UNTIL:
            sent += await self._ask_again(texter, business_id, zone, today)
        if CHORES_AT <= now.time() < CHORES_UNTIL:
            open_due = await self._due(business_id, zone, today)
            key = f"chores:{today.isoformat()}"
            if open_due and await self.claim(business_id, key, today, counts=True):
                text = "Still to do today: " + ", ".join(open_due) + "."
                sent += await self._send(texter, business_id, text, [key])
        if HOUSE_AT <= now.time() < HOUSE_UNTIL:
            sent += await self._house_week(texter, business_id, today)
        return sent

    async def _house_week(
        self, texter: ReminderTexter | None, business_id: UUID, today: date
    ) -> int:
        """This week's house jobs, to Cam's phone only."""

        try:
            cam = await self._reminders.member_id(business_id, "Cam")
        except ReminderError:
            return 0
        plan = await self._house.plan(business_id, today, cam)
        if plan is None or not await self.claim(
            business_id, plan.key, today, counts=True, text=plan.text
        ):
            return 0
        sent = await self._send(texter, business_id, plan.text, [plan.key], only=cam)
        await self._house.sent(business_id, plan, today)
        return sent

    async def _ask_again(
        self, texter: ReminderTexter | None, business_id: UUID, zone: ZoneInfo, today: date
    ) -> int:
        """Invitations Cam didn't place yesterday or before: asked once more,
        to Cam's phone only; after that Oma leaves them off the board and calendar."""

        try:
            cam = await self._reminders.member_id(business_id, "Cam")
        except ReminderError:
            return 0
        async with self._sessions() as session:
            rows = [
                row
                for row in await session.scalars(
                    select(HouseholdPictureRecord)
                    .where(
                        HouseholdPictureRecord.business_id == business_id,
                        HouseholdPictureRecord.state == "ask",
                        HouseholdPictureRecord.asked_again_at.is_(None),
                        HouseholdPictureRecord.deleted_at.is_(None),
                    )
                    .order_by(HouseholdPictureRecord.created_at)
                )
                if row.created_at.astimezone(zone).date() < today
            ]
        if cam is None or not rows:
            return 0
        key = f"invite-ask:{today.isoformat()}"
        # One at a time, newest first, as when they came in.
        newest = rows[-1]
        said = newest.ask_said or newest.title or "the invitation"
        more = len(rows) - 1
        others = "invitation" if more == 1 else f"{more} invitations"
        later = f" Then I'll ask about the other {others}." if more else ""
        text = f"Still holding {said}. {ASK} If not, I'll leave it off both.{later}"
        if not await self.claim(business_id, key, today, counts=True, text=text):
            return 0
        sent = await self._send(texter, business_id, text, [key], only=cam)
        async with self._sessions() as session, session.begin():
            for row in rows:
                fresh = await session.get(HouseholdPictureRecord, row.id)
                if fresh is not None and fresh.asked_again_at is None:
                    fresh.asked_again_at = self._clock()
        return sent

    async def _send(
        self,
        texter: ReminderTexter | None,
        business_id: UUID,
        text: str,
        keys: list[str],
        only: UUID | None = None,
    ) -> int:
        try:
            await self._text(texter, business_id, text, f"household.{keys[0]}", only)
        except Exception:
            await self._unclaim(business_id, keys)
            raise
        return 1
