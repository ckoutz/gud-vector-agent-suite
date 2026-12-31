"""Mom Bot's reminders and logs. Reminders text the household members who
agreed to texts, never in quiet hours (9 PM to 7 AM, the household's zone);
a log records that something was done ("gave the dog his heartworm pill"). Neither
is written to Google. Sending is the caller's port; this keeps the schedule."""

import calendar
import random
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from difflib import SequenceMatcher
from typing import Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.records import SchedulingResourceRecord
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.records import (
    HouseholdChoreRuleRecord,
    HouseholdLogRecord,
    HouseholdMemberRecord,
    HouseholdReminderRecord,
    HouseholdReminderSendRecord,
    HouseholdSettingsRecord,
    HouseholdTextConsentRecord,
    HouseholdYearlyRecord,
)
from gvas.scheduling.household.rules import is_work_title

#: No texts from 21:00 until 07:00 in the household's zone; they wait for 07:00.
QUIET_HOURS = (time(21), time(7))
ONCE, DAILY, WEEKLY, MONTHLY = "once", "daily", "weekly", "monthly"
REPEATS = (ONCE, DAILY, WEEKLY, MONTHLY)
#: Monthly, on a random day the person it's for isn't working (all-day work
#: events on their own calendar), never today or a day already past.
RANDOM_DAY = "random_day"
TITLE_MAX = 120
LOG_MAX = 240


@dataclass(frozen=True)
class YearlyDate:
    event_id: UUID
    title: str
    month: int
    day: int
    since: int | None
    #: The sticker its label shows (None: the cake or heart).
    sticker: str | None = None


#: What set_repeat keeps for undo.
JsonLike = str | int | None


class ReminderError(ValueError):
    """The reminder can't be made as asked; the message says why."""


def in_quiet_hours(at: datetime, zone: ZoneInfo) -> bool:
    starts, ends = QUIET_HOURS
    local = at.astimezone(zone).time()
    return local >= starts or local < ends


def quiet_send_time(at: datetime, zone: ZoneInfo) -> datetime:
    """``at``, or 07:00 after it when ``at`` falls in quiet hours."""

    if not in_quiet_hours(at, zone):
        return at
    local = at.astimezone(zone)
    day = local.date() if local.time() < QUIET_HOURS[1] else local.date() + timedelta(days=1)
    return datetime.combine(day, QUIET_HOURS[1], tzinfo=zone).astimezone(UTC)


def _month_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def next_due(
    due: datetime, *, repeat: str, every: int, anchor_day: int | None, zone: ZoneInfo
) -> datetime | None:
    """The occurrence after ``due`` at the same local time; None for a one-off.
    A monthly reminder on the 31st falls on the month's last day."""

    if repeat == ONCE:
        return None
    local = due.astimezone(zone)
    if repeat == DAILY:
        day = local.date() + timedelta(days=every)
    elif repeat == WEEKLY:
        day = local.date() + timedelta(weeks=every)
    elif repeat == MONTHLY:
        months = local.year * 12 + local.month - 1 + every
        day = _month_day(months // 12, months % 12 + 1, anchor_day or local.day)
    else:
        raise ReminderError(f"unknown repeat {repeat!r}")
    return datetime.combine(day, local.time(), tzinfo=zone).astimezone(UTC)


# Question words a search for a log can carry ("when's Murphy's next dose"), and
# words that say only it was a medicine, never which one.
_ASKING = frozenset(
    "when whens what whats next last dose doses did does get got gave give given giving "
    "had has have his her their the and for was time due "
    "pill pills medicine meds tablet tablets chew chews shot shots".split()
)


def log_words(text: str) -> list[str]:
    """The words a log is found by: lower case, no "'s", no question words."""

    text = text.lower().replace("\u2019", "'").replace("'s", "")
    return [
        w
        for w in re.findall(r"[a-z0-9]+", text)
        if (len(w) > 2 or any(c.isdigit() for c in w)) and w not in _ASKING
    ]


def words_alike(said: str, kept: str) -> bool:
    """The same word, or a longer one spelled nearly the same ("simparico")."""

    return said == kept or (
        min(len(said), len(kept)) >= 5 and SequenceMatcher(None, said, kept).ratio() >= 0.8
    )


def words_matched(said: list[str], kept: list[str]) -> int:
    """How many of the words said are alike to one kept."""

    return sum(any(words_alike(w, k) for k in kept) for w in said)


def after_log(
    logged_at: datetime, *, at: datetime, repeat: str, every: int, zone: ZoneInfo
) -> datetime | None:
    """The time a reminder that follows its log comes next: the repeat after
    the day it was logged, at the reminder's own time (``at``). A month after
    Jan 31 is the last day of February."""

    day = logged_at.astimezone(zone).date()
    start = datetime.combine(day, at.astimezone(zone).time(), tzinfo=zone)
    return next_due(start, repeat=repeat, every=every, anchor_day=None, zone=zone)


def repeat_words(repeat: str, every: int) -> str:
    if repeat == RANDOM_DAY:
        return "on a random non-work day each month"
    unit = {DAILY: "day", WEEKLY: "week", MONTHLY: "month"}.get(repeat)
    if unit is None:
        return "once"
    return f"every {unit}" if every == 1 else f"every {every} {unit}s"


@dataclass(frozen=True, slots=True)
class Reminder:
    id: UUID
    title: str
    member: str | None
    due_at: datetime
    repeat: str
    every: int
    last_done_at: datetime | None
    #: The one person it is kept to; None when shared.
    private_to: UUID | None = None
    #: Its next time counts from each time it's logged done.
    follows_log: bool = False
    active: bool = True
    last_sent_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class LogEntry:
    id: UUID
    text: str
    member: str | None
    logged_at: datetime
    reminder_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Recipient:
    member: str
    phone: str
    member_id: UUID | None = None


#: The only people Oma may text, whatever consents are on file: Emily's
#: texting stays Off until Cameron turns it on here himself.
TEXTS_ONLY = frozenset({"cam"})
#: How a YES to texts is filed when the member joined from their own phone
#: (texted Oma a code, then YES): Oma may text that phone too.
JOINED_SOURCE = "joined by text"
#: A pilot person's own Telegram, kept as their address once they linked it
#: themselves with /start; only the pilot's bot ever writes one.
TELEGRAM_ADDRESS_PREFIX = "tg:"


def may_text(name: str, address: str = "") -> bool:
    return fold_name(name) in TEXTS_ONLY or address.startswith(TELEGRAM_ADDRESS_PREFIX)


#: People whose own calendars Oma never writes to, whatever is on file: their
#: events go on the Family calendar. Cameron's household only: a pilot family's
#: calendars are Oma's own, so ``everyone`` lifts it there.
NO_CALENDAR_WRITES = frozenset({"emily"})


def may_write_calendar(name: str, *, everyone: bool = False) -> bool:
    return everyone or fold_name(name) not in NO_CALENDAR_WRITES


#: In the screen's editable names: every member (a pilot family's own calendars).
EVERYONE = "*"


def may_edit_calendar(name: str, editable: frozenset[str]) -> bool:
    """Whether the shared screen and Oma may change ``name``'s own calendar."""

    return EVERYONE in editable or name.strip().casefold() in editable


class ReminderTexter(Protocol):
    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        """Texts ``phone`` for the household; the same ``key`` is sent at most once."""
        ...


def fold_name(name: str) -> str:
    """A name compared without case, spaces or punctuation ("Em." is "em")."""

    return "".join(ch for ch in name.casefold() if ch.isalnum())


def _aliases(saved: str) -> list[str]:
    return [alias.strip() for alias in saved.split(",") if alias.strip()]


class HouseholdReminders:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        writes_all: bool = False,
        choose: Callable[[Sequence[date]], date] = random.choice,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        #: Picks a random-day reminder's day from the free ones.
        self._choose = choose
        #: The pilot's own calendars: Oma may write to every member's.
        self._writes_all = writes_all

    async def _names(self, session: AsyncSession, business_id: UUID) -> dict[UUID, str]:
        rows = await session.execute(
            select(SchedulingResourceRecord.id, SchedulingResourceRecord.name)
            .join(
                HouseholdMemberRecord,
                HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
            )
            .where(HouseholdMemberRecord.business_id == business_id)
        )
        return {row.id: row.name for row in rows}

    def now(self) -> datetime:
        return self._clock()

    async def names(self, business_id: UUID) -> dict[UUID, str]:
        async with self._sessions() as session:
            return await self._names(session, business_id)

    async def member_id(self, business_id: UUID, name: str | None) -> UUID | None:
        """The member called ``name`` (any case); None for no name."""

        if not name or not name.strip():
            return None
        async with self._sessions() as session:
            rows = await session.execute(
                select(SchedulingResourceRecord.id, SchedulingResourceRecord.name,
                       HouseholdMemberRecord.aliases)
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(HouseholdMemberRecord.business_id == business_id)
            )  # fmt: skip
            members = rows.all()
        wanted = fold_name(name)
        if not wanted:
            raise ReminderError(f"No one in the household is called {name.strip()}.")
        for row in members:
            if fold_name(row.name) == wanted:
                return UUID(str(row.id))
        for row in members:
            if wanted in {fold_name(alias) for alias in row.aliases.split(",") if alias.strip()}:
                return UUID(str(row.id))
        raise ReminderError(f"No one in the household is called {name.strip()}.")

    async def people(self, business_id: UUID) -> list[tuple[str, list[str]]]:
        """Each member's name with the other names texts may use."""

        async with self._sessions() as session:
            rows = await session.execute(
                select(SchedulingResourceRecord.name, HouseholdMemberRecord.aliases)
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(HouseholdMemberRecord.business_id == business_id)
                .order_by(HouseholdMemberRecord.position)
            )
            return [(row.name, _aliases(row.aliases)) for row in rows]

    async def set_aliases(self, business_id: UUID, member_id: UUID, aliases: list[str]) -> str:
        """Replace a member's other names, refusing one another member goes by;
        returns them as saved."""

        kept: dict[str, str] = {}
        for alias in aliases:
            alias = " ".join(alias.replace(",", " ").split())
            if fold_name(alias):
                kept.setdefault(fold_name(alias), alias)
        saved = ", ".join(kept.values())
        if len(saved) > 255:
            raise ReminderError("Those names are too long.")
        async with self._sessions() as session, session.begin():
            member = await session.get(HouseholdMemberRecord, member_id)
            if member is None or member.business_id != business_id:
                raise ReminderError("That member isn't in this household.")
            rows = await session.execute(
                select(SchedulingResourceRecord.name, HouseholdMemberRecord.aliases)
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(HouseholdMemberRecord.business_id == business_id)
                .where(HouseholdMemberRecord.resource_id != member_id)
            )
            for row in rows:
                taken = {fold_name(row.name), *(fold_name(a) for a in _aliases(row.aliases))}
                for folded, alias in kept.items():
                    if folded in taken:
                        raise ReminderError(f"{row.name} already goes by {alias}.")
            member.aliases = saved
        return saved

    async def add_alias(self, business_id: UUID, member_id: UUID, alias: str) -> str:
        """Add one other name for a member."""

        if not fold_name(alias):
            raise ReminderError("Say the name.")
        async with self._sessions() as session:
            member = await session.get(HouseholdMemberRecord, member_id)
        current = _aliases(member.aliases) if member is not None else []
        return await self.set_aliases(business_id, member_id, [*current, alias])

    async def add(
        self,
        business_id: UUID,
        *,
        title: str,
        due_at: datetime,
        repeat: str = ONCE,
        every: int = 1,
        member_id: UUID | None = None,
        zone: ZoneInfo,
        private_to: UUID | None = None,
    ) -> UUID:
        title = " ".join(title.split())
        if not title:
            raise ReminderError("Say what the reminder is for.")
        if len(title) > TITLE_MAX:
            raise ReminderError(f"Keep the reminder under {TITLE_MAX} characters.")
        if repeat not in REPEATS and repeat != RANDOM_DAY:
            raise ReminderError(f"Repeat must be one of {', '.join(REPEATS)}.")
        if not 1 <= every <= 52:
            raise ReminderError("Repeat between every 1 and every 52.")
        now = self._clock()
        if due_at.tzinfo is None:
            raise ReminderError("The reminder needs a time.")
        if repeat == ONCE and due_at <= now:
            raise ReminderError("That time has already passed.")
        reminder_id = uuid4()
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdReminderRecord(
                    id=reminder_id,
                    business_id=business_id,
                    member_id=member_id,
                    title=title,
                    repeat=repeat,
                    every=every,
                    anchor_day=due_at.astimezone(zone).day if repeat == MONTHLY else None,
                    due_at=due_at.astimezone(UTC),
                    active=True,
                    created_at=now,
                    private_to=private_to,
                )
            )
        return reminder_id

    async def random_day(
        self, business_id: UUID, member_id: UUID, *, after: date, at: time, zone: ZoneInfo
    ) -> datetime | None:
        """A random day of the month that holds ``after``'s next day, from that day on,
        that ``member_id`` isn't working (an all-day work event on their own
        calendar), at ``at``; None when every one is a work day."""

        start = after + timedelta(days=1)
        end = _month_day(start.year, start.month, 31) + timedelta(days=1)
        working = await self._work_days(business_id, member_id, start, end)
        free = [
            start + timedelta(days=n)
            for n in range((end - start).days)
            if start + timedelta(days=n) not in working
        ]
        if not free:
            return None
        return datetime.combine(self._choose(free), at, tzinfo=zone).astimezone(UTC)

    async def _work_days(
        self, business_id: UUID, member_id: UUID, start: date, end: date
    ) -> set[date]:
        """The days from ``start`` to ``end`` (exclusive) an all-day work event on
        ``member_id``'s own calendar covers (``is_work_title``), work blocks on or not."""

        view = await HouseholdCalendar(self._sessions, clock=self._clock).view(
            business_id, start, end
        )
        working: set[date] = set()
        for event in view.events:
            if not (event.member_id == member_id and event.all_day):
                continue
            if not is_work_title(event.title) or isinstance(event.start, datetime):
                continue
            day = event.start
            while isinstance(day, date) and day < event.end:
                working.add(day)
                day += timedelta(days=1)
        return working

    async def next_random_day(
        self,
        business_id: UUID,
        member_id: UUID,
        *,
        at: time,
        zone: ZoneInfo,
        after: date | None = None,
    ) -> datetime | None:
        """``random_day`` in the rest of ``after``'s month (today's by default),
        else in a later month (a year at most)."""

        after = after or self._clock().astimezone(zone).date()
        for _ in range(13):
            picked = await self.random_day(business_id, member_id, after=after, at=at, zone=zone)
            if picked is not None:
                return picked
            start = after + timedelta(days=1)
            after = _month_day(start.year, start.month, 31)
        return None

    async def reminders(self, business_id: UUID, *, viewer: UUID | None = None) -> list[Reminder]:
        """Active reminders: the shared ones and the ``viewer``'s private ones."""

        async with self._sessions() as session:
            names = await self._names(session, business_id)
            rows = await session.scalars(
                select(HouseholdReminderRecord)
                .where(
                    HouseholdReminderRecord.business_id == business_id,
                    HouseholdReminderRecord.active.is_(True),
                    or_(
                        HouseholdReminderRecord.private_to.is_(None),
                        HouseholdReminderRecord.private_to == viewer,
                    ),
                )
                .order_by(HouseholdReminderRecord.due_at)
            )
            return [
                Reminder(
                    row.id, row.title, names.get(row.member_id) if row.member_id else None,
                    row.due_at, row.repeat, row.every, row.last_done_at, row.private_to,
                    row.follows_log, last_sent_at=row.last_sent_at,
                )
                for row in rows
            ]  # fmt: skip

    async def get(self, business_id: UUID, reminder_id: UUID) -> Reminder | None:
        """The reminder, also once ended (a sent one-off can still be logged done)."""

        async with self._sessions() as session:
            row = await session.get(HouseholdReminderRecord, reminder_id)
            if row is None or row.business_id != business_id:
                return None
            names = await self._names(session, business_id)
        member = names.get(row.member_id) if row.member_id else None
        return Reminder(
            row.id, row.title, member, row.due_at, row.repeat, row.every, row.last_done_at,
            follows_log=row.follows_log, active=row.active, last_sent_at=row.last_sent_at,
        )  # fmt: skip

    async def cancel(self, business_id: UUID, reminder_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                update(HouseholdReminderRecord)
                .where(
                    HouseholdReminderRecord.id == reminder_id,
                    HouseholdReminderRecord.business_id == business_id,
                    HouseholdReminderRecord.active.is_(True),
                )
                .values(active=False)
            )
        return bool(getattr(result, "rowcount", 0))

    async def set_repeat(
        self,
        business_id: UUID,
        reminder_id: UUID,
        *,
        repeat: str,
        every: int,
        due_at: datetime | None,
        zone: ZoneInfo,
        follows: datetime | None = None,
    ) -> tuple[dict[str, JsonLike], datetime] | None:
        """Makes an active reminder repeat as said, from ``due_at`` or its saved
        next time; with ``follows`` (the last log), counted from each log after.
        What it was (for undo) and the next time; None if it's gone."""

        if repeat not in REPEATS:
            raise ReminderError(f"Repeat must be one of {', '.join(REPEATS)}.")
        if not 1 <= every <= 52:
            raise ReminderError("Repeat between every 1 and every 52.")
        if due_at is not None and due_at.tzinfo is None:
            raise ReminderError("The reminder needs a time.")
        now = self._clock()
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdReminderRecord, reminder_id, with_for_update=True)
            if row is None or row.business_id != business_id or not row.active:
                return None
            when = (due_at or row.due_at).astimezone(UTC)
            if when <= now:
                raise ReminderError("That time has already passed; say the next date.")
            was: dict[str, JsonLike] = {
                "repeat": row.repeat, "every": row.every, "anchor_day": row.anchor_day,
                "due_at": row.due_at.isoformat(), "follows_log": row.follows_log,
            }  # fmt: skip
            # A monthly one's saved day (the 31st, shown on Feb 28) stays unless a date is said.
            keeps = due_at is None and row.repeat == MONTHLY and row.anchor_day
            row.anchor_day = (
                (row.anchor_day if keeps else when.astimezone(zone).day)
                if repeat == MONTHLY
                else None
            )
            if follows is not None and repeat == MONTHLY:
                row.anchor_day = follows.astimezone(zone).day
            row.repeat, row.every, row.due_at = repeat, every, when
            row.follows_log = follows is not None and repeat != ONCE
            if row.follows_log and follows is not None:
                at = follows.astimezone(UTC)
                row.last_done_at = max(row.last_done_at or at, at)
        return was, when

    async def put_repeat_back(
        self, business_id: UUID, reminder_id: UUID, was: Mapping[str, object]
    ) -> bool:
        """Undoes set_repeat; False if the reminder has ended since."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdReminderRecord, reminder_id, with_for_update=True)
            if row is None or row.business_id != business_id or not row.active:
                return False
            row.repeat, row.every = str(was["repeat"]), int(str(was["every"]))
            anchor = was.get("anchor_day")
            row.anchor_day = int(str(anchor)) if anchor is not None else None
            row.due_at = datetime.fromisoformat(str(was["due_at"]))
            row.follows_log = bool(was.get("follows_log"))
        return True

    async def move(
        self, business_id: UUID, reminder_id: UUID, *, due_at: datetime, zone: ZoneInfo
    ) -> bool:
        """Moves an active reminder's next time (and a monthly one's day)."""

        if due_at.tzinfo is None:
            raise ReminderError("The reminder needs a time.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdReminderRecord, reminder_id, with_for_update=True)
            if row is None or row.business_id != business_id or not row.active:
                return False
            if row.repeat == ONCE and due_at <= self._clock():
                raise ReminderError("That time has already passed.")
            # A time-only change keeps the repeat day (a 31st shown on Feb 28 stays the 31st).
            if row.repeat == MONTHLY and due_at.astimezone(zone).date() != (
                row.due_at.astimezone(zone).date()
            ):
                row.anchor_day = due_at.astimezone(zone).day
            row.due_at = due_at.astimezone(UTC)
        return True

    async def log(
        self,
        business_id: UUID,
        text: str,
        *,
        member_id: UUID | None = None,
        reminder_id: UUID | None = None,
        logged_at: datetime | None = None,
    ) -> UUID:
        """Records something done; with a reminder, also marks that reminder done,
        and one that follows its log comes next the repeat after this one."""

        text = " ".join(text.split())
        if not text:
            raise ReminderError("Say what to log.")
        if len(text) > LOG_MAX:
            raise ReminderError(f"Keep the log under {LOG_MAX} characters.")
        now = self._clock()
        at = (logged_at or now).astimezone(UTC)
        if at > now + timedelta(minutes=5):
            raise ReminderError("A log is for something already done.")
        log_id = uuid4()
        zone = await self.zone(business_id) if reminder_id is not None else None
        due_was = None
        async with self._sessions() as session, session.begin():
            if reminder_id is not None:
                reminder = await session.get(
                    HouseholdReminderRecord, reminder_id, with_for_update=True
                )
                if reminder is None or reminder.business_id != business_id:
                    raise ReminderError("That reminder doesn't exist any more.")
                latest = reminder.last_done_at is None or at >= reminder.last_done_at
                if reminder.follows_log and reminder.active and latest and zone is not None:
                    following = after_log(
                        at, at=reminder.due_at, repeat=reminder.repeat, every=reminder.every,
                        zone=zone,
                    )  # fmt: skip
                    if following is not None and following > now:
                        due_was, reminder.due_at = reminder.due_at, following
                        # The text before this dose is answered.
                        reminder.last_sent_at = None
                        if reminder.repeat == MONTHLY:
                            reminder.anchor_day = at.astimezone(zone).day
                # One counted from its logs keeps its latest dose (a backfill doesn't move it).
                if latest or not reminder.follows_log:
                    reminder.last_done_at = at
                member_id = member_id or reminder.member_id
            session.add(
                HouseholdLogRecord(
                    id=log_id, business_id=business_id, member_id=member_id,
                    reminder_id=reminder_id, text=text, logged_at=at, created_at=now,
                    due_was=due_was,
                )
            )  # fmt: skip
        return log_id

    async def unlog(self, business_id: UUID, log_id: UUID) -> str | None:
        """Takes back a log (an undo): its reminder is done as of the log before,
        if any, and a next time it moved goes back. None when the log is gone already."""

        zone = await self.zone(business_id)
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdLogRecord, log_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                return None
            await session.delete(row)
            await session.flush()
            if row.reminder_id is not None:
                reminder = await session.get(
                    HouseholdReminderRecord, row.reminder_id, with_for_update=True
                )
                if reminder is not None and reminder.last_done_at == row.logged_at:
                    reminder.last_done_at = await session.scalar(
                        select(func.max(HouseholdLogRecord.logged_at)).where(
                            HouseholdLogRecord.reminder_id == row.reminder_id
                        )
                    )
                if reminder is not None and row.due_was is not None:
                    reminder.due_at = row.due_was
                    if reminder.repeat == MONTHLY:
                        reminder.anchor_day = row.due_was.astimezone(zone).day
            return row.text

    async def logs(
        self, business_id: UUID, *, search: str = "", limit: int = 10, viewer: UUID | None = None
    ) -> list[LogEntry]:
        """Recent logs; one made against a private reminder only for its owner.
        ``search`` finds a log by any of its words, forgiving a misspelling, and
        a person's name in it keeps to their logs."""

        async with self._sessions() as session:
            names = await self._names(session, business_id)
            query = (
                select(HouseholdLogRecord)
                .outerjoin(
                    HouseholdReminderRecord,
                    HouseholdReminderRecord.id == HouseholdLogRecord.reminder_id,
                )
                .where(
                    HouseholdLogRecord.business_id == business_id,
                    or_(
                        HouseholdReminderRecord.private_to.is_(None),
                        HouseholdReminderRecord.private_to == viewer,
                    ),
                )
            )
            said = search.strip()
            rows = list(
                await session.scalars(
                    query.order_by(HouseholdLogRecord.logged_at.desc()).limit(
                        _LOGS_SEARCHED if said else limit
                    )
                )
            )
            if said:
                scores = [_log_score(said, row, names) for row in rows]
                best = max(scores, default=0)
                rows = [row for row, score in zip(rows, scores, strict=True)
                        if score and score == best][:limit]  # fmt: skip
            return [
                LogEntry(row.id, row.text, names.get(row.member_id) if row.member_id else None,
                         row.logged_at, row.reminder_id)
                for row in rows
            ]  # fmt: skip

    async def consent(self, business_id: UUID, member_id: UUID, phone: str, *, source: str) -> None:
        """Records that this member agreed to be texted at ``phone``; replaces an
        earlier answer for the member."""

        now = self._clock()
        async with self._sessions() as session, session.begin():
            await self._revoke(session, business_id, member_id, now)
            session.add(
                HouseholdTextConsentRecord(
                    id=uuid4(), business_id=business_id, member_id=member_id,
                    phone=phone, source=source, consented_at=now,
                )
            )  # fmt: skip

    async def revoke_consent(self, business_id: UUID, member_id: UUID) -> None:
        async with self._sessions() as session, session.begin():
            await self._revoke(session, business_id, member_id, self._clock())

    async def _revoke(
        self, session: AsyncSession, business_id: UUID, member_id: UUID, now: datetime
    ) -> None:
        await session.execute(
            update(HouseholdTextConsentRecord)
            .where(
                HouseholdTextConsentRecord.business_id == business_id,
                HouseholdTextConsentRecord.member_id == member_id,
                HouseholdTextConsentRecord.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )

    async def event_calendar(self, business_id: UUID, name: str | None) -> tuple[UUID | None, str]:
        """Whose calendar a texted-in event "for" ``name`` goes on: the
        member's own, or None (the Family calendar) for no name, the family,
        or a member whose own calendar isn't in use yet. Plus how to say it."""

        try:
            member = await self.member_id(business_id, name)
        except ReminderError:
            # A member's own names win; otherwise "family" means the group.
            if fold_name(name or "") in {"family", "everyone", "us"}:
                return None, "the Family calendar"
            raise
        if member is None:
            return None, "the Family calendar"
        async with self._sessions() as session:
            row = await session.get(HouseholdMemberRecord, member)
            names = await self._names(session, business_id)
        if row is None or row.is_group:
            return None, "the Family calendar"
        if not row.text_events or not may_write_calendar(names[member], everyone=self._writes_all):
            return None, f"the Family calendar ({names[member]}'s isn't connected yet)"
        return member, f"{names[member]}'s calendar"

    async def set_text_events(self, business_id: UUID, member_id: UUID, *, on: bool) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdMemberRecord, member_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                raise ReminderError("That person isn't in this household.")
            row.text_events = on

    async def set_does_chores(self, business_id: UUID, member_id: UUID, *, on: bool) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdMemberRecord, member_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                raise ReminderError("That person isn't in this household.")
            if not on:
                rules = await session.scalars(
                    select(HouseholdChoreRuleRecord.text).where(
                        HouseholdChoreRuleRecord.business_id == business_id,
                        HouseholdChoreRuleRecord.removed_at.is_(None),
                        HouseholdChoreRuleRecord.people.contains(str(member_id)),
                    )
                )
                if named := ", ".join(rules):
                    raise ReminderError(f"Remove the recurring chores they're in first: {named}.")
            row.does_chores = on

    async def does_chores(self, business_id: UUID, member_id: UUID) -> bool:
        async with self._sessions() as session:
            row = await session.get(HouseholdMemberRecord, member_id)
            return row is not None and row.business_id == business_id and row.does_chores

    async def recipients(self, business_id: UUID) -> list[Recipient]:
        async with self._sessions() as session:
            names = await self._names(session, business_id)
            rows = await session.scalars(
                select(HouseholdTextConsentRecord).where(
                    HouseholdTextConsentRecord.business_id == business_id,
                    HouseholdTextConsentRecord.revoked_at.is_(None),
                )
            )
            return [
                Recipient(names[row.member_id], row.phone, row.member_id)
                for row in rows
                if row.member_id in names
                and (may_text(names[row.member_id], row.phone) or row.source == JOINED_SOURCE)
            ]

    async def asks_yes(self, business_id: UUID) -> bool:
        """Whether Oma asks YES before small changes; Off unless turned on."""

        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        return bool(row and row.ask_yes)

    async def set_ask_yes(self, business_id: UUID, *, on: bool) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id, place="")
                session.add(row)
            row.ask_yes = on
            row.updated_at = self._clock()

    async def morning_texts(self, business_id: UUID) -> bool:
        """Whether Oma texts the morning summary and her nudges; On unless turned off."""

        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        return row is None or row.morning_texts

    async def set_morning_texts(self, business_id: UUID, *, on: bool) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id, place="")
                session.add(row)
            row.morning_texts = on
            row.updated_at = self._clock()

    async def zone(self, business_id: UUID) -> ZoneInfo:
        """The household's zone: its first member's, else Los Angeles."""

        async with self._sessions() as session:
            zone = await session.scalar(
                select(SchedulingResourceRecord.time_zone)
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(HouseholdMemberRecord.business_id == business_id)
                .order_by(SchedulingResourceRecord.created_at)
                .limit(1)
            )
        return ZoneInfo(zone or "America/Los_Angeles")

    async def send_due(self, texter: ReminderTexter) -> int:
        """Texts every reminder that is due and outside quiet hours, then moves
        it to its next time (a one-off ends). Each due time is sent once."""

        now = self._clock()
        async with self._sessions() as session:
            due = list(
                await session.scalars(
                    select(HouseholdReminderRecord).where(
                        and_(
                            HouseholdReminderRecord.active.is_(True),
                            HouseholdReminderRecord.due_at <= now,
                        )
                    )
                )
            )
        sent = 0
        for reminder in due:
            zone = await self.zone(reminder.business_id)
            if in_quiet_hours(now, zone):
                continue
            sent += await self._send_one(texter, reminder, zone, now)
        return sent

    async def _send_one(
        self,
        texter: ReminderTexter,
        reminder: HouseholdReminderRecord,
        zone: ZoneInfo,
        now: datetime,
    ) -> int:
        whose = reminder.private_to or reminder.member_id
        if reminder.repeat == RANDOM_DAY and whose:
            local = reminder.due_at.astimezone(zone)
            day = local.date()
            # Only on the day itself; one held past quiet hours goes out as it is.
            if day == now.astimezone(zone).date() and day in await self._work_days(
                reminder.business_id, whose, day, day + timedelta(days=1)
            ):
                # A shift was added on the picked day since: pick again, from tomorrow.
                again = await self.next_random_day(
                    reminder.business_id, whose, at=local.time(), zone=zone,
                    after=day,
                )  # fmt: skip
                moved: dict[str, object] = {"due_at": again} if again else {"active": False}
                async with self._sessions() as session, session.begin():
                    await session.execute(
                        update(HouseholdReminderRecord)
                        .where(
                            HouseholdReminderRecord.id == reminder.id,
                            HouseholdReminderRecord.due_at == reminder.due_at,
                        )
                        .values(**moved)
                    )
                return 0
        async with self._sessions() as session, session.begin():
            claimed = await session.execute(
                insert(HouseholdReminderSendRecord)
                .values(reminder_id=reminder.id, due_at=reminder.due_at, claimed_at=now)
                .on_conflict_do_nothing()
                .returning(HouseholdReminderSendRecord.reminder_id)
            )
            first = claimed.first() is not None
        recipients = await self.recipients(reminder.business_id) if first else []
        if reminder.private_to is not None:
            recipients = [r for r in recipients if r.member_id == reminder.private_to]
        async with self._sessions() as session:
            names = await self._names(session, reminder.business_id)
        about = names.get(reminder.member_id) if reminder.member_id else None
        text = f"Reminder: {reminder.title}" + (f" ({about})" if about else "")
        text += '\nReply "done" when it\'s done.'
        key = f"household.reminder:{reminder.id}:{reminder.due_at.isoformat()}"
        try:
            for recipient in recipients:
                await texter.send(
                    reminder.business_id, recipient.phone, text, key=f"{key}:{recipient.phone}"
                )
        except Exception:
            # Let the next sweep try again; phones already texted are skipped by key.
            async with self._sessions() as session, session.begin():
                await session.execute(
                    delete(HouseholdReminderSendRecord).where(
                        HouseholdReminderSendRecord.reminder_id == reminder.id,
                        HouseholdReminderSendRecord.due_at == reminder.due_at,
                    )
                )
            raise
        if reminder.repeat == RANDOM_DAY:
            local = reminder.due_at.astimezone(zone)
            after = max(_month_day(local.year, local.month, 31), now.astimezone(zone).date())
            following = (
                await self.next_random_day(
                    reminder.business_id, whose, after=after, at=local.time(), zone=zone
                )
                if whose
                else None
            )
        else:
            following = next_due(
                reminder.due_at, repeat=reminder.repeat, every=reminder.every,
                anchor_day=reminder.anchor_day, zone=zone,
            )  # fmt: skip
        while following is not None and following <= now:
            following = next_due(
                following, repeat=reminder.repeat, every=reminder.every,
                anchor_day=reminder.anchor_day, zone=zone,
            )  # fmt: skip
        async with self._sessions() as session, session.begin():
            values: dict[str, object] = {"last_sent_at": now}
            if following is None:
                values["active"] = False
            else:
                values["due_at"] = following
            await session.execute(
                update(HouseholdReminderRecord)
                .where(
                    HouseholdReminderRecord.id == reminder.id,
                    HouseholdReminderRecord.due_at == reminder.due_at,
                )
                .values(**values)
            )
        return 1 if first and recipients else 0

    async def keep_yearly(
        self,
        business_id: UUID,
        *,
        event_id: UUID,
        title: str,
        month: int,
        day: int,
        since: int | None,
        private: bool,
    ) -> None:
        """Notes a yearly date Oma added, so the screen shows it in its own look."""

        async with self._sessions() as session, session.begin():
            await session.merge(
                HouseholdYearlyRecord(
                    event_id=event_id, business_id=business_id, title=title[:80],
                    month=month, day=day, since=since, private=private,
                    created_at=self._clock(),
                )
            )  # fmt: skip

    async def drop_yearly(self, business_id: UUID, event_id: UUID) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdYearlyRecord, event_id)
            if row is not None and row.business_id == business_id:
                await session.delete(row)

    async def yearly(self, business_id: UUID, *, private: bool = False) -> list[YearlyDate]:
        """The yearly dates for the screen (``private``: also the kept-off ones)."""

        async with self._sessions() as session:
            query = select(HouseholdYearlyRecord).where(
                HouseholdYearlyRecord.business_id == business_id
            )
            if not private:
                query = query.where(HouseholdYearlyRecord.private.is_(False))
            rows = await session.scalars(query.order_by(HouseholdYearlyRecord.month,
                                                        HouseholdYearlyRecord.day))  # fmt: skip
            return [
                YearlyDate(UUID(str(r.event_id)), r.title, r.month, r.day, r.since, r.sticker)
                for r in rows
            ]


_LOGS_SEARCHED = 500


def _log_score(search: str, row: HouseholdLogRecord, names: dict[UUID, str]) -> int:
    """How well a log fits a search: 0 not at all; the most words alike wins."""

    asked = _plain(search)
    # Longest names first, so "Sam Jr" is not also Sam (unless Sam is named too).
    about: set[UUID] = set()
    for m, name in sorted(names.items(), key=lambda item: -len(_plain(item[1]))):
        if _has_name(asked, name):
            about.add(m)
            asked = re.sub(rf"\b{re.escape(_plain(name))}\b", " ", asked)
    named = {w for m in about for w in _plain(names[m]).split()}
    words = [w for w in log_words(search) if w not in named]
    if (
        about
        and row.member_id not in about
        and not any(_has_name(_plain(row.text), names[m]) for m in about)
    ):
        return 0
    if search.lower() in row.text.lower():
        return max(len(words), 1)
    if not words:
        return 1 if about else 0
    return words_matched(words, log_words(row.text))


def _plain(text: str) -> str:
    text = text.lower().replace("\u2019", "'").replace("'s", "")
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _has_name(text: str, name: str) -> bool:
    name = _plain(name)
    return bool(name) and re.search(rf"\b{re.escape(name)}\b", text) is not None
