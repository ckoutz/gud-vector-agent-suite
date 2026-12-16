"""House jobs: when each was last done (Oma's own data, never Google), what's
due, and the weekly text that brings one or two of them to Cam.

Each week, on the household's house day (or the first day after it that Cam
isn't working), Oma texts Cam alone up to ``PICKS`` jobs (safety and the
inspection's watch list first, seasonal ones in season, cleaning only to fill
in) and, while she's still learning the house, up to ``QUESTIONS`` setup
questions. A job picked lately waits ``REST`` before it can be picked again."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.house_details import PRO, detail, line
from gvas.scheduling.household.house_jobs import CAVEAT, FIX, GROUPS, HouseItem
from gvas.scheduling.household.house_list import (
    STARTER,
    HouseList,
    house_list_of,
    house_list_raw,
    kept_house_list,
)
from gvas.scheduling.household.house_list import HouseList, house_list_of, house_list_raw
from gvas.scheduling.household.records import (
    HouseholdHouseItemRecord,
    HouseholdSettingsRecord,
)
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.routines import WorkingDays

PICKS = 2
QUESTIONS = 3
REST = timedelta(days=21)
SOON = timedelta(days=14)
SNOOZE_WEEKS = 2
SCREEN_ROWS = 3
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
ANSWERS = ("done", "not_done", "snooze", "skip", "not_sure", "every", "off", "on")
_FIELDS = ("on", "every_months", "last_done", "done_by", "fixed", "prev_done",
           "snoozed_until", "asked_on", "picked_on", "not_sure")  # fmt: skip


class HouseError(ValueError):
    """A house change that can't be made, said plainly."""


def add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


def in_season(day: date, season: tuple[int, ...]) -> date:
    """The first day on or after ``day`` in one of ``season``'s months."""

    for n in range(13):
        month = add_months(day.replace(day=1), n)
        if month.month in season:
            return day if n == 0 else month
    return day


def say_day(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def say_month(day: date) -> str:
    return f"{day:%B %Y}"


@dataclass(frozen=True)
class HouseJob:
    item: HouseItem
    on: bool
    every: int
    last_done: date | None
    done_by: str
    fixed: bool | None
    snoozed_until: date | None
    asked_on: date | None
    picked_on: date | None
    not_sure: bool
    due_on: date | None
    #: off, fixed, snoozed, unknown, due, soon or ok.
    state: str

    @property
    def key(self) -> str:
        return self.item.key

    @property
    def name(self) -> str:
        return self.item.name


@dataclass(frozen=True)
class HouseSettings:
    on: bool
    day: int
    #: The last weekly text: when it went and its numbered jobs and questions.
    sent: date | None
    week: tuple[tuple[int, str, str], ...]
    #: The house day was changed since the last text.
    moved: bool = False


DIY_LEVELS = ("none", "some", "handy")
COSTS = ("both", "diy", "hired")


@dataclass(frozen=True)
class HouseProfile:
    """What Cam told Oma about the house, all editable on the House page."""

    zip: str = ""
    #: e.g. "1-story ranch".
    kind: str = ""
    built: int | None = 1950
    basement: bool | None = None
    garage: str = ""
    appliances: tuple[str, ...] = ()
    #: How comfortable with DIY: none, some or handy.
    diy: str = "some"
    #: Which costs to show: both, diy (materials only) or hired.
    costs: str = "both"
    notes: str = ""
    #: The town and state, e.g. "Springfield" and "CA", for finding pros nearby.
    city: str = ""
    state: str = ""
    saved: bool = False

    @property
    def near(self) -> str:
        place = ", ".join(p for p in (self.city, self.state) if p)
        return f"{place} {self.zip}".strip()

    def said(self) -> str:
        parts = [p for p in (
            self.kind, f"built about {self.built}" if self.built else "",
            "" if self.basement is None else "basement" if self.basement else "no basement",
            self.garage,
            f"zip {self.zip}" if self.zip else "",
        ) if p]  # fmt: skip
        if self.appliances:
            parts.append("has " + ", ".join(self.appliances))
        return "; ".join(parts)


def _clean(text: object, size: int) -> str:
    return " ".join(str(text or "").split())[:size]


def profile_of(raw: dict[str, Any] | None) -> HouseProfile:
    if not raw:
        return HouseProfile()
    built = raw.get("built")
    basement = raw.get("basement")
    things = raw.get("appliances")
    return HouseProfile(
        zip=_clean(raw.get("zip"), 10), kind=_clean(raw.get("kind"), 80),
        built=built if isinstance(built, int) else None,
        basement=basement if isinstance(basement, bool) else None,
        garage=_clean(raw.get("garage"), 80),
        appliances=tuple(_clean(a, 40) for a in things if _clean(a, 40))[:30]
        if isinstance(things, list) else (),
        diy=str(raw["diy"]) if raw.get("diy") in DIY_LEVELS else "some",
        costs=str(raw["costs"]) if raw.get("costs") in COSTS else "both",
        notes=_clean(raw.get("notes"), 500), city=_clean(raw.get("city"), 80),
        state=_clean(raw.get("state"), 20), saved=True,
    )  # fmt: skip


def _stored(profile: HouseProfile) -> dict[str, Any]:
    kept = {k: v for k, v in asdict(profile).items() if k != "saved"}
    return kept | {"appliances": list(profile.appliances)}


@dataclass(frozen=True)
class WeekPlan:
    key: str
    text: str
    picks: tuple[str, ...]
    questions: tuple[str, ...]


@dataclass(frozen=True)
class HouseRow:
    key: str
    name: str
    due_on: date
    done: bool
    #: Who does it and a rough cost, e.g. "Pro (Plumber), $250-500".
    line: str = ""


def _job(item: HouseItem, row: HouseholdHouseItemRecord | None, today: date) -> HouseJob:
    on = item.on if row is None or row.on is None else row.on
    every = item.every if row is None or row.every_months is None else row.every_months
    last = row.last_done if row else None
    fixed = row.fixed if row else None
    asked = row.asked_on if row else None
    picked = row.picked_on if row else None
    snoozed = row.snoozed_until if row else None
    due: date | None
    if item.kind == FIX:
        since = max((d for d in (picked, asked) if d), default=None)
        due = (
            None
            if fixed or (fixed is None and asked is None)
            else (add_months(since, every) if since else today)
        )
    elif last is None:
        due = None
    elif item.season:
        # Its next season, at most a third of the interval early.
        due = in_season(add_months(last, max(every - min(4, every // 3), 1)), item.season)
    else:
        due = add_months(last, every)
    if not on:
        state = "off"
    elif item.kind == FIX and fixed:
        state = "fixed"
    elif snoozed and snoozed > today:
        state = "snoozed"
    elif due is None:
        state = "unknown"
    elif due <= today:
        state = "due"
    elif due <= today + SOON:
        state = "soon"
    else:
        state = "ok"
    return HouseJob(item, on, every, last, row.done_by if row else "", fixed, snoozed, asked,
                    picked, bool(row and row.not_sure), due, state)  # fmt: skip


def _rested(job: HouseJob, today: date) -> bool:
    return bool(job.picked_on and job.picked_on > today - REST)


def _rank(job: HouseJob, today: date, order: dict[str, int]) -> tuple[int, int, int, int]:
    group = job.item.group
    rank = (
        0 if group == "safety" else 1 if group == "watch"
        else 4 if group == "cleaning" else 2 if job.item.season else 3
    )  # fmt: skip
    late = (today - job.due_on).days if job.due_on else 0
    return int(_rested(job, today)), rank, -late, order[job.key]


def _pickable(job: HouseJob, today: date) -> bool:
    item = job.item
    if job.state in ("off", "fixed", "snoozed", "ok"):
        return False
    if job.state in ("due", "soon"):
        if job.due_on is None or job.due_on > today + timedelta(days=7):
            return False
        # A seasonal job comes up from a week before its season until it ends.
        return not item.season or today.month in item.season or job.due_on > today
    # Not known yet: only small regular jobs with no setup question of their own
    # (or one asked already), in season.
    return (
        item.kind != FIX and job.every < 24
        and (not item.ask or job.not_sure or job.asked_on is not None)
        and (not item.season or today.month in item.season)
    )  # fmt: skip


def _askable(job: HouseJob) -> bool:
    item = job.item
    if not item.ask or job.asked_on is not None or job.state in ("off", "fixed", "snoozed"):
        return False
    return job.fixed is None if item.kind == FIX else job.last_done is None and not job.not_sure


def week_text(
    picks: list[HouseJob],
    questions: list[HouseJob],
    *,
    first: bool,
    built: int | None = 1950,
    intro: str = STARTER.intro,
) -> str:
    lines = []
    if first:
        lines.append(
            intro + " " + CAVEAT + " The House page in Settings lists them all; change how "
            "often or turn any off there."
        )
    n = 0
    if picks:
        lines.append("House this week:")
        for job in picks:
            n += 1
            lines.append(f"{n}. {job.name}. {line(job.item, built)}")
        pro = next((i for i, j in enumerate(picks, 1)
                    if detail(j.item).who == PRO and detail(j.item).trade), None)  # fmt: skip
        lines.append(
            'Reply like "1 done", "2 snooze", "skip" or "not sure"; "more 1" for why and how'
            + (f'; "pros {pro}" for local licensed names to check.' if pro else ".")
        )
    if questions:
        lines.append("Quick questions, answer any:" if picks else "Quick house questions:")
        for job in questions:
            n += 1
            lines.append(f"{n}. {job.item.question}")
        lines.append('A month is fine, or "not sure" or "skip".')
    return "\n".join(lines)


class HouseholdHouse:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        working: WorkingDays | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._working = working
        self._clock = clock
        self._reminders = HouseholdReminders(sessions, clock=clock)

    async def today(self, business_id: UUID) -> date:
        """Today in the household's own time zone."""

        return self._clock().astimezone(await self._reminders.zone(business_id)).date()

    async def settings(self, business_id: UUID) -> HouseSettings:
        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        week = row.house_week if row is not None else None
        sent = date.fromisoformat(week["sent"]) if week and week.get("sent") else None
        keys = kept_house_list(row.house_list if row is not None else None).by_key
        items = tuple(
            (int(i["n"]), str(i["key"]), str(i["kind"]))
            for i in (week or {}).get("items", []) if i.get("key") in keys
        )  # fmt: skip
        if row is None:
            return HouseSettings(True, 5, None, ())
        return HouseSettings(
            row.house_on, row.house_day, sent, items, bool(week and week.get("moved"))
        )

    async def house_list(self, business_id: UUID) -> HouseList:
        """The household's own house list, or the starting one."""

        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        return kept_house_list(row.house_list if row is not None else None)

    async def profile(self, business_id: UUID) -> HouseProfile:
        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        return profile_of(row.house_profile if row is not None else None)

    async def set_profile(self, business_id: UUID, **changes: Any) -> HouseProfile:
        """Saves the fields given (others kept); returns the profile as it was."""

        unknown = set(changes) - {f for f in HouseProfile.__dataclass_fields__ if f != "saved"}
        if unknown:
            raise HouseError("I can't keep that about the house.")
        built = changes.get("built")
        if built is not None and not (isinstance(built, int) and 1800 <= built <= 2100):
            raise HouseError("Say the year it was built, like 1950.")
        if changes.get("diy") not in (None, *DIY_LEVELS):
            raise HouseError("DIY comfort is none, some or handy.")
        if changes.get("costs") not in (None, *COSTS):
            raise HouseError("Costs are both, diy or hired.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id, place="")
                session.add(row)
            before = profile_of(row.house_profile)
            merged = _stored(before) | changes
            merged["appliances"] = list(merged.get("appliances") or ())
            row.house_profile = _stored(profile_of(merged))
            row.updated_at = self._clock()
        return before

    async def load_list(
        self, business_id: UUID, house: HouseList, *, city: str, state: str
    ) -> None:
        """Keeps the household's own house list, and its town for finding pros."""

        raw = house_list_raw(house)
        if house_list_of(raw) != house:
            raise HouseError("That house list doesn't keep as given.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            before = profile_of(row.house_profile if row is not None else None)
            if row is None or not before.saved:
                raise HouseError("Save the house profile first.")
            row.house_list = raw
            row.house_profile = _stored(before) | {"city": city, "state": state}
            row.updated_at = self._clock()

    async def restore_profile(self, business_id: UUID, before: HouseProfile) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                return
            row.house_profile = _stored(before) if before.saved else None
            row.updated_at = self._clock()

    async def set_settings(
        self, business_id: UUID, *, on: bool | None = None, day: int | None = None
    ) -> None:
        if day is not None and not 0 <= day <= 6:
            raise HouseError("Pick a day of the week.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id, place="")
                session.add(row)
            if on is not None:
                row.house_on = on
            if day is not None:
                if day != row.house_day and row.house_week:
                    row.house_week = {**row.house_week, "moved": True}
                row.house_day = day
            row.updated_at = self._clock()

    async def jobs(self, business_id: UUID, today: date) -> list[HouseJob]:
        house = await self.house_list(business_id)
        async with self._sessions() as session:
            rows = {
                r.key: r
                for r in await session.scalars(
                    select(HouseholdHouseItemRecord).where(
                        HouseholdHouseItemRecord.business_id == business_id
                    )
                )
            }
        return [_job(item, rows.get(item.key), today) for item in house.items]

    async def job(self, business_id: UUID, key: str, today: date) -> HouseJob:
        item = (await self.house_list(business_id)).by_key.get(key)
        if item is None:
            raise HouseError("I don't have that house job.")
        async with self._sessions() as session:
            row = await session.get(HouseholdHouseItemRecord, (business_id, key))
        return _job(item, row, today)

    # The weekly text.

    async def plan(self, business_id: UUID, today: date, cam: UUID | None) -> WeekPlan | None:
        """This week's text, if it's due today: on or after the house day, on a
        day Cam isn't working, with something to say."""

        settings = await self.settings(business_id)
        if not settings.on or cam is None:
            return None
        start = today - timedelta(days=(today.weekday() - settings.day) % 7)
        # Once a week, even when the house day was just moved.
        if settings.sent is not None and (
            settings.sent >= start or (settings.moved and (today - settings.sent).days < 7)
        ):
            return None
        # Pushed past the house day only by days Cam was working.
        working: dict[date, set[UUID]] = {}
        if self._working is not None:
            working, _ = await self._working(business_id, start, today + timedelta(days=1))
        away = {day for day, people in working.items() if cam in people}
        # Or by the two days after a text a trip pushed late, so two never come back to back.
        if settings.sent is not None:
            away |= {settings.sent + timedelta(days=n) for n in range(3)}
        if today in away or any(
            start + timedelta(days=n) not in away for n in range((today - start).days)
        ):
            return None
        house = await self.house_list(business_id)
        order = {item.key: n for n, item in enumerate(house.items)}
        jobs = await self.jobs(business_id, today)
        picks = sorted(
            (j for j in jobs if _pickable(j, today) and not _rested(j, today)),
            key=lambda j: _rank(j, today, order),
        )
        picks = picks[:PICKS]
        chosen = {j.key for j in picks}
        questions = [j for j in sorted(jobs, key=lambda j: (GROUPS.index(j.item.group),
                                                             order[j.key]))
                     if j.key not in chosen and _askable(j)][:QUESTIONS]  # fmt: skip
        if not picks and not questions:
            return None
        built = (await self.profile(business_id)).built
        text = week_text(
            picks, questions, first=settings.sent is None, built=built, intro=house.intro
        )
        return WeekPlan(
            f"house:{start.isoformat()}", text,
            tuple(j.key for j in picks), tuple(j.key for j in questions),
        )  # fmt: skip

    async def sent(self, business_id: UUID, plan: WeekPlan, today: date) -> None:
        items = [{"n": n, "key": k, "kind": kind} for n, (k, kind) in enumerate(
            [(k, "job") for k in plan.picks] + [(k, "question") for k in plan.questions], 1
        )]  # fmt: skip
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id, place="")
                session.add(row)
            row.house_week = {"sent": today.isoformat(), "items": items}
            row.updated_at = self._clock()
            for key in plan.picks:
                (await self._row(session, business_id, key)).picked_on = today
            for key in plan.questions:
                (await self._row(session, business_id, key)).asked_on = today

    async def this_week(self, business_id: UUID, today: date) -> list[tuple[int, HouseJob, str]]:
        """The last weekly text's numbered jobs and questions, if sent this past week."""

        settings = await self.settings(business_id)
        if settings.sent is None or settings.sent <= today - timedelta(days=7):
            return []
        jobs = {j.key: j for j in await self.jobs(business_id, today)}
        return [(n, jobs[key], kind) for n, key, kind in settings.week]

    async def open_this_week(self, business_id: UUID, today: date) -> list[HouseJob]:
        """This week's picked jobs not done (nor snoozed or skipped) since."""

        if not (await self.settings(business_id)).on:
            return []
        return [
            job for _, job, kind in await self.this_week(business_id, today)
            if kind == "job" and _still_open(job)
        ]  # fmt: skip

    async def screen_rows(self, business_id: UUID, today: date) -> list[HouseRow]:
        """For the counter screen's Due soon: this week's jobs, then safety and
        watch-list jobs that are due."""

        if not (await self.settings(business_id)).on:
            return []
        built = (await self.profile(business_id)).built
        house = await self.house_list(business_id)
        order = {item.key: n for n, item in enumerate(house.items)}
        rows: dict[str, HouseRow] = {}
        for _, job, kind in await self.this_week(business_id, today):
            if kind == "job" and (_still_open(job) or job.last_done == today):
                rows[job.key] = HouseRow(job.key, job.name, job.due_on or today,
                                         job.last_done == today,
                                         line(job.item, built))  # fmt: skip
        for job in sorted(
            await self.jobs(business_id, today), key=lambda j: _rank(j, today, order)
        ):
            if job.key in rows or job.item.group not in ("safety", "watch"):
                continue
            if job.state == "due" and job.due_on is not None:
                rows[job.key] = HouseRow(job.key, job.name, job.due_on, False,
                                         line(job.item, built))  # fmt: skip
            elif job.last_done == today and job.picked_on is None:
                rows[job.key] = HouseRow(job.key, job.name, today, True, line(job.item, built))
        return list(rows.values())[:SCREEN_ROWS]

    # Changes.

    async def _row(
        self, session: AsyncSession, business_id: UUID, key: str
    ) -> HouseholdHouseItemRecord:
        row = await session.get(HouseholdHouseItemRecord, (business_id, key), with_for_update=True)
        if row is None:
            row = HouseholdHouseItemRecord(
                business_id=business_id, key=key, done_by="", not_sure=False,
                updated_at=self._clock(),
            )  # fmt: skip
            session.add(row)
            await session.flush()
        row.updated_at = self._clock()
        return row

    async def edit(
        self,
        business_id: UUID,
        key: str,
        *,
        on: bool | None = None,
        every: int | None = None,
        last_done: date | None = None,
        clear_done: bool = False,
        fixed: bool | None = None,
    ) -> None:
        """A change from the House page: on or off, how often, when last done,
        or a one-time fix marked Fixed (date not known) or not after all."""

        by_key = (await self.house_list(business_id)).by_key
        item = by_key.get(key)
        if item is None:
            raise HouseError("I don't have that house job.")
        if every is not None and not 1 <= every <= 240:
            raise HouseError("How often has to be 1 month to 20 years.")
        today = await self.today(business_id)
        if last_done is not None and last_done > today + timedelta(days=1):
            raise HouseError("When it was last done can't be in the future.")
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, key)
            if on is not None:
                row.on = on
            if every is not None:
                row.every_months = None if every == item.every else every
            if last_done is not None or clear_done:
                row.last_done = last_done
                row.snoozed_until = None
                row.not_sure = False
                if item.kind == FIX:
                    row.fixed = last_done is not None or None
            if fixed is not None:
                if item.kind != FIX:
                    raise HouseError("Only a one-time fix can be marked fixed.")
                was_fixed = row.fixed
                row.fixed = fixed
                row.snoozed_until = None
                row.asked_on = row.asked_on or today
                # Fixed ends the checks it replaces; reopened, they come back.
                if fixed or was_fixed:
                    for k in item.ends:
                        if k in by_key:
                            (await self._row(session, business_id, k)).on = False if fixed else None

    async def answer(
        self,
        business_id: UUID,
        key: str,
        what: str,
        *,
        day: date | None = None,
        who: str = "",
        months: int | None = None,
        weeks: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Cam's answer about one job; returns what Oma says and how it was
        before (for undo)."""

        by_key = (await self.house_list(business_id)).by_key
        item = by_key.get(key)
        if item is None:
            raise HouseError("I don't have that house job.")
        if what not in ANSWERS:
            raise HouseError("Say done, snooze, skip or not sure.")
        today = await self.today(business_id)
        if day is not None and day > today:
            raise HouseError("When it was done can't be in the future.")
        who = " ".join(who.split())[:80]
        asked = key in {k for _, k, kind in (await self.settings(business_id)).week
                        if kind == "question"}  # fmt: skip
        before: dict[str, Any] = {}
        async with self._sessions() as session, session.begin():
            ends = [k for k in item.ends if k in by_key] if what == "done" else []
            for k in (key, *ends):
                existing = await session.get(HouseholdHouseItemRecord, (business_id, k))
                before[k] = None if existing is None else {
                    f: _iso(getattr(existing, f)) for f in _FIELDS
                }  # fmt: skip
            row = await self._row(session, business_id, key)
            if what == "done":
                row.snoozed_until, row.not_sure = None, False
                row.asked_on = row.asked_on or today
                if who:
                    row.done_by = who
                if item.kind == FIX:
                    row.fixed, row.last_done = True, day
                else:
                    row.last_done = day or today
                for k in ends:
                    (await self._row(session, business_id, k)).on = False
            elif what == "not_done":
                row.asked_on = row.asked_on or today
                if item.kind == FIX:
                    row.fixed = False
                elif row.last_done is None:
                    row.not_sure = True
            elif what == "not_sure":
                row.asked_on = row.asked_on or today
                if item.kind == FIX:
                    row.fixed = False
                else:
                    row.not_sure = True
            elif what == "snooze":
                row.snoozed_until = today + timedelta(weeks=max(1, min(weeks or SNOOZE_WEEKS, 26)))
            elif what == "skip":
                row.asked_on = row.asked_on or today
                if not asked:
                    every = row.every_months or item.every
                    row.snoozed_until = add_months(today, every)
            elif what == "every":
                if months is None or not 1 <= months <= 240:
                    raise HouseError("Say how many months, 1 to 240.")
                row.every_months = None if months == item.every else months
            else:
                row.on = what == "on"
        job = await self.job(business_id, key, today)
        return _said(job, what, asked, ends=[by_key[k].name for k in ends]), before

    async def restore(self, business_id: UUID, before: dict[str, Any]) -> None:
        async with self._sessions() as session, session.begin():
            for key, saved in before.items():
                if saved is None:
                    await session.execute(
                        delete(HouseholdHouseItemRecord).where(
                            HouseholdHouseItemRecord.business_id == business_id,
                            HouseholdHouseItemRecord.key == key,
                        )
                    )
                    continue
                row = await self._row(session, business_id, key)
                for f in _FIELDS:
                    value = saved.get(f)
                    if f in ("last_done", "prev_done", "snoozed_until", "asked_on", "picked_on"):
                        value = date.fromisoformat(value) if value else None
                    setattr(row, f, value if f != "done_by" else value or "")

    async def tick(self, business_id: UUID, key: str, *, done: bool) -> HouseJob:
        """A tap on the counter screen: done today, or (the same day) not after all."""

        by_key = (await self.house_list(business_id)).by_key
        item = by_key.get(key)
        if item is None:
            raise HouseError("I don't have that house job.")
        today = await self.today(business_id)
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, key)
            if done and row.last_done != today:
                row.prev_done, row.last_done = row.last_done, today
                row.snoozed_until, row.not_sure = None, False
                if item.kind == FIX:
                    row.fixed = True
            elif not done and row.last_done == today:
                row.last_done, row.prev_done = row.prev_done, None
                if item.kind == FIX:
                    row.fixed = False
        return await self.job(business_id, key, today)


def _iso(value: object) -> object:
    return value.isoformat() if isinstance(value, date) else value


def _still_open(job: HouseJob) -> bool:
    if job.state in ("off", "fixed", "snoozed"):
        return False
    picked = job.picked_on
    return not (job.last_done and picked and job.last_done >= picked)


def _said(job: HouseJob, what: str, asked: bool, *, ends: list[str]) -> str:
    name = f'"{job.name}"'
    if what == "done":
        when = f" on {say_day(job.last_done)}" if job.last_done else ""
        by = f" by {job.done_by}" if job.done_by else ""
        if job.item.kind == FIX:
            off = f" I turned off {', '.join(ends)}." if ends else ""
            return f"Marked {name} done{when}{by}.{off}"
        nxt = f" Next: about {say_month(job.due_on)}." if job.due_on else ""
        return f"Marked {name} done{when}{by}.{nxt}"
    if what == "not_done":
        return f"OK, {name} is on the list. {job.item.reason}"
    if what == "not_sure":
        return f"OK, I'll treat {name} as due. Why it matters: {job.item.reason}"
    if what == "snooze" and job.snoozed_until:
        return f"Snoozed {name} until {say_day(job.snoozed_until)}."
    if what == "skip":
        if asked and not job.snoozed_until:
            return f"OK, I won't ask about {name} again."
        until = f" until about {say_month(job.snoozed_until)}" if job.snoozed_until else ""
        return f"Skipped {name}{until}."
    if what == "every":
        return f"{job.name}: every {job.every} months now."
    return f"Turned {name} {'on' if job.on else 'off'}."
