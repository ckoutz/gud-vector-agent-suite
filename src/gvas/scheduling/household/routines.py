"""Recurring chores for the counter screen's side column. A rule says which
weekdays and who: one fixed person, the first person in order who is home, or
taking turns. Home means no all-day Working event that day (Vacation is home).
Instead of weekdays a rule can follow a status tag: it comes up the day before
each stretch of that status starts ("the day before Cam's work, laundry").

Who has a chore on a day is decided the first time that day is read and then
kept, so a late calendar change doesn't move it. A turn skipped because the
person was working stays theirs for next time. A tick lasts until midnight."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.records import (
    HouseholdChoreDayRecord,
    HouseholdChoreRuleRecord,
    HouseholdMemberRecord,
    HouseholdStatusTagRecord,
)
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.screen import HouseholdScreen, StatusTag

KINDS = ("fixed", "home", "turns")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
STALE_NOTE = "calendar not updated"
MAX_PEOPLE = 8

#: Who is working on each day from ``start`` up to ``end``, and whether the
#: calendar copy is out of date.
WorkingDays = Callable[[UUID, date, date], Awaitable[tuple[dict[date, set[UUID]], bool]]]
#: (member, status tag) pairs on each day from ``start`` up to ``end``.
TagDays = Callable[[UUID, date, date], Awaitable[dict[date, set[tuple[UUID, UUID]]]]]


@dataclass(frozen=True, slots=True)
class ChoreRule:
    id: UUID
    text: str
    kind: str
    people: tuple[UUID, ...]
    weekdays: int
    before_tag: UUID | None = None


@dataclass(frozen=True, slots=True)
class ChoreDay:
    id: UUID
    rule_id: UUID
    day: date
    text: str
    member_id: UUID | None
    note: str
    done_at: datetime | None


def weekday_mask(names: list[str]) -> int:
    mask = 0
    for name in names:
        folded = name.strip().casefold()
        if folded in {"every day", "daily", "everyday"}:
            return 0b1111111
        matches = [i for i, day in enumerate(WEEKDAYS) if day.casefold().startswith(folded[:3])]
        if len(folded) < 3 or len(matches) != 1:
            raise ValueError(f"I don't know the day {name!r}.")
        mask |= 1 << matches[0]
    if not mask:
        raise ValueError("Say which days (like Wednesday).")
    return mask


def say_weekdays(mask: int) -> str:
    if mask == 0b1111111:
        return "Every day"
    days = [WEEKDAYS[i] for i in range(7) if mask & (1 << i)]
    return "Every " + (days[0] if len(days) == 1 else ", ".join(days[:-1]) + " and " + days[-1])


def say_days(rule: ChoreRule, tag_names: dict[UUID, str]) -> str:
    if rule.before_tag is None:
        return say_weekdays(rule.weekdays)
    return f"The day before each {tag_names.get(rule.before_tag, 'status')} stretch"


def _due(rule: ChoreRule, day: date, tagged: dict[date, set[tuple[UUID, UUID]]]) -> bool:
    if rule.before_tag is None:
        return bool(rule.weekdays & (1 << day.weekday()))

    def on(d: date) -> bool:
        return any((p, rule.before_tag) in tagged.get(d, set()) for p in rule.people)

    return on(day + timedelta(days=1)) and not on(day)


def pick(
    kind: str, people: tuple[UUID, ...], turn: int, working: set[UUID], names: dict[UUID, str]
) -> tuple[UUID, str, int]:
    """(who, why, next turn) for one day of a rule."""

    def name(member: UUID) -> str:
        return names.get(member, "someone")

    first = people[0]
    if kind == "fixed":
        return first, "", turn
    if kind == "home":
        for member in people:
            if member not in working:
                return member, "" if member == first else f"{name(first)} is working", turn
        return first, "nobody is home", turn
    due = people[turn % len(people)]
    if due not in working:
        return due, "", (turn + 1) % len(people)
    for step in range(1, len(people)):
        other = people[(turn + step) % len(people)]
        if other not in working:
            # The skipped person keeps their turn for next time.
            return other, f"{name(due)} is working", turn
    return due, "nobody is home", (turn + 1) % len(people)


class HouseholdChoreRules:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        working: WorkingDays | None = None,
        tag_days: TagDays | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._reminders = HouseholdReminders(sessions, clock=clock)
        calendar = HouseholdCalendar(sessions, clock=clock)
        self._working = working or calendar_working_days(calendar)
        self._tag_days = tag_days or calendar_tag_days(calendar)

    async def tags(self, business_id: UUID) -> list[StatusTag]:
        return await HouseholdScreen(self._sessions, clock=self._clock).tags(business_id)

    async def add(
        self, business_id: UUID, text: str, *, kind: str, people: list[UUID], weekdays: int,
        before_tag: UUID | None = None,
    ) -> UUID:  # fmt: skip
        text = " ".join(text.split())
        if not text or len(text) > 120:
            raise ValueError("A chore needs a short description (up to 120 characters).")
        if kind not in KINDS or not people or len(set(people)) != len(people):
            raise ValueError("A chore needs one or more different people.")
        if kind == "fixed" and len(people) != 1:
            raise ValueError("A fixed chore is for one person.")
        if before_tag is not None:
            weekdays = 0
        elif not 0 < weekdays < 128:
            raise ValueError("Say which days (like Wednesday).")
        if len(people) > MAX_PEOPLE:
            raise ValueError(f"A chore can rotate among at most {MAX_PEOPLE} people.")
        rule_id = uuid4()
        async with self._sessions() as session, session.begin():
            found = set(
                await session.scalars(
                    select(HouseholdMemberRecord.resource_id).where(
                        HouseholdMemberRecord.business_id == business_id,
                        HouseholdMemberRecord.resource_id.in_(people),
                        HouseholdMemberRecord.is_group.is_(False),
                        HouseholdMemberRecord.does_chores.is_(True),
                    )
                )
            )
            if found != set(people):
                raise ValueError(
                    "A chore goes to people in this household, not the Family or a pet."
                )
            if before_tag is not None:
                tag = await session.get(HouseholdStatusTagRecord, before_tag)
                if tag is None or tag.business_id != business_id:
                    raise ValueError("I don't know that status. The status tags are in Settings.")
            session.add(
                HouseholdChoreRuleRecord(
                    id=rule_id, business_id=business_id, text=text, kind=kind,
                    people=",".join(str(p) for p in people), weekdays=weekdays, turn=0,
                    before_tag_id=before_tag, created_at=self._clock(),
                )
            )  # fmt: skip
        return rule_id

    async def rules(self, business_id: UUID) -> list[ChoreRule]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdChoreRuleRecord)
                .where(
                    HouseholdChoreRuleRecord.business_id == business_id,
                    HouseholdChoreRuleRecord.removed_at.is_(None),
                )
                .order_by(HouseholdChoreRuleRecord.created_at, HouseholdChoreRuleRecord.id)
            )
            return [_rule(r) for r in rows]

    async def remove(self, business_id: UUID, rule_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRuleRecord, rule_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                return False
            row.removed_at = self._clock()
            return True

    async def today(self, business_id: UUID) -> list[ChoreDay]:
        """Today's chores, deciding (and keeping) who has each one."""

        zone = await self._reminders.zone(business_id)
        day = self._clock().astimezone(zone).date()
        rules = await self.rules(business_id)
        tagged = (
            await self._tag_days(business_id, day, day + timedelta(days=2))
            if any(r.before_tag for r in rules)
            else {}
        )
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdChoreDayRecord).where(
                    HouseholdChoreDayRecord.business_id == business_id,
                    HouseholdChoreDayRecord.day == day,
                )
            )
            made_rows = {r.rule_id: r for r in rows}
        # A chore given out today stays, even if tomorrow's status moves later.
        due = [r for r in rules if r.id in made_rows or _due(r, day, tagged)]
        if not due:
            return []
        missing = [r for r in due if r.id not in made_rows]
        if missing:
            names = await self._reminders.names(business_id)
            working, stale = await self._working(business_id, day, day + timedelta(days=1))
            async with self._sessions() as session, session.begin():
                for rule in missing:
                    row = await session.get(HouseholdChoreRuleRecord, rule.id, with_for_update=True)
                    if row is None or row.removed_at is not None:
                        continue
                    made = await session.scalar(
                        select(HouseholdChoreDayRecord.id).where(
                            HouseholdChoreDayRecord.rule_id == rule.id,
                            HouseholdChoreDayRecord.day == day,
                        )
                    )
                    if made is not None:
                        continue
                    member, note, turn = pick(
                        rule.kind, rule.people, row.turn, working.get(day, set()), names
                    )
                    if stale:
                        note = f"{note}, {STALE_NOTE}" if note else STALE_NOTE
                    await session.execute(
                        insert(HouseholdChoreDayRecord)
                        .values(
                            id=uuid4(), rule_id=rule.id, business_id=business_id, day=day,
                            member_id=member, note=note[:80],
                        )
                        .on_conflict_do_nothing(index_elements=["rule_id", "day"])
                    )  # fmt: skip
                    row.turn = turn
            async with self._sessions() as session:
                rows = await session.scalars(
                    select(HouseholdChoreDayRecord).where(
                        HouseholdChoreDayRecord.business_id == business_id,
                        HouseholdChoreDayRecord.day == day,
                        HouseholdChoreDayRecord.rule_id.in_([r.id for r in due]),
                    )
                )
                made_rows = {r.rule_id: r for r in rows}
        texts = {r.id: r.text for r in due}
        return [
            ChoreDay(r.id, r.rule_id, r.day, texts[rule.id], r.member_id, r.note, r.done_at)
            for rule in due
            if (r := made_rows.get(rule.id)) is not None
        ]

    async def decide_all(self) -> int:
        """Decide today's chores for every household with rules, so turns
        move on even on a day nobody looks at the screen or texts."""

        async with self._sessions() as session:
            households = list(
                await session.scalars(
                    select(HouseholdChoreRuleRecord.business_id)
                    .where(HouseholdChoreRuleRecord.removed_at.is_(None))
                    .distinct()
                )
            )
        for business_id in households:
            await self.today(business_id)
        return len(households)

    async def ahead(self, business_id: UUID, days: int = 7) -> list[tuple[date, str, UUID, str]]:
        """(day, chore, who, why) from today for ``days`` days. Today is as
        decided; later days are a forecast from the calendar as it is now."""

        zone = await self._reminders.zone(business_id)
        start = self._clock().astimezone(zone).date()
        out = [(c.day, c.text, c.member_id, c.note) for c in await self.today(business_id)]
        rules = await self.rules(business_id)
        names = await self._reminders.names(business_id)
        working, _ = await self._working(business_id, start, start + timedelta(days=days))
        tagged = (
            await self._tag_days(business_id, start, start + timedelta(days=days + 1))
            if any(r.before_tag for r in rules)
            else {}
        )
        async with self._sessions() as session:
            turns = {
                r.id: r.turn
                for r in await session.scalars(
                    select(HouseholdChoreRuleRecord).where(
                        HouseholdChoreRuleRecord.id.in_([r.id for r in rules])
                    )
                )
            }
        for offset in range(1, days):
            day = start + timedelta(days=offset)
            for rule in rules:
                if not _due(rule, day, tagged):
                    continue
                member, note, turns[rule.id] = pick(
                    rule.kind, rule.people, turns[rule.id], working.get(day, set()), names
                )
                out.append((day, rule.text, member, note))
        return [(d, t, m, n) for d, t, m, n in out if m is not None]

    async def mark(
        self, business_id: UUID, chore_day_id: UUID, *, done: bool, by: str
    ) -> ChoreDay | None:
        """Tick today's chore (or untick it). None when it isn't today's."""

        zone = await self._reminders.zone(business_id)
        day = self._clock().astimezone(zone).date()
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreDayRecord, chore_day_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.day != day:
                return None
            rule = await session.get(HouseholdChoreRuleRecord, row.rule_id)
            if rule is None or rule.removed_at is not None:
                return None
            if done and row.done_at is None:
                row.done_at, row.done_by = self._clock(), by[:80]
            elif not done:
                row.done_at = row.done_by = None
            return ChoreDay(
                row.id, row.rule_id, row.day, rule.text, row.member_id, row.note, row.done_at
            )


def _rule(row: HouseholdChoreRuleRecord) -> ChoreRule:
    people = tuple(UUID(p) for p in row.people.split(",") if p)
    return ChoreRule(row.id, row.text, row.kind, people, row.weekdays, row.before_tag_id)


def calendar_working_days(calendar: HouseholdCalendar) -> WorkingDays:
    async def working(
        business_id: UUID, start: date, end: date
    ) -> tuple[dict[date, set[UUID]], bool]:
        view = await calendar.view(business_id, start, end)
        groups = {m.id for m in view.members if m.is_group}
        people = {m.id for m in view.members if not m.is_group}
        out: dict[date, set[UUID]] = {}
        for event in view.events:
            if not event.away or not isinstance(event.start, date):
                continue
            # Away on the Family calendar is everyone away.
            whose = people if event.member_id in groups else {event.member_id}
            day = max(event.start, start)
            last = min(event.end, end) if isinstance(event.end, date) else end
            while day < last:
                out.setdefault(day, set()).update(whose)
                day += timedelta(days=1)
        return out, view.stale

    return working


def calendar_tag_days(calendar: HouseholdCalendar) -> TagDays:
    async def tagged(
        business_id: UUID, start: date, end: date
    ) -> dict[date, set[tuple[UUID, UUID]]]:
        view = await calendar.view(business_id, start, end)
        groups = {m.id for m in view.members if m.is_group}
        people = {m.id for m in view.members if not m.is_group}
        out: dict[date, set[tuple[UUID, UUID]]] = {}
        for event in view.events:
            if event.tag is None or not isinstance(event.start, date):
                continue
            whose = people if event.member_id in groups else {event.member_id}
            day = max(event.start, start)
            last = min(event.end, end) if isinstance(event.end, date) else end
            while day < last:
                out.setdefault(day, set()).update((m, event.tag) for m in whose)
                day += timedelta(days=1)
        return out

    return tagged
