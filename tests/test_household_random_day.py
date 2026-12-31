from collections.abc import Sequence
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import SENDER, AddRandomDayReminder
from gvas.scheduling.core.sync import ExternalEvent
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.reminders import RANDOM_DAY, HouseholdReminders
from scheduling_fixtures import Clock
from test_household_calendar import FakeEvents, Unused, household

LA = ZoneInfo("America/Los_Angeles")


class Texter:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, business_id: object, phone: str, text: str, *, key: str) -> None:
        self.sent.append((phone, text))


def _working(event_id: str, start: date, end: date) -> ExternalEvent:
    return ExternalEvent(event_id, "Working", True, starts_on=start, ends_on=end)


@pytest.mark.asyncio
async def test_a_random_day_each_month_skips_work_days_and_today_and_stays_private(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 20, 8, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    google = FakeEvents()
    # A made-up calendar: Cam works every day left in January but the 25th.
    google.by_calendar = {
        "cam": [
            _working("w1", date(2027, 1, 18), date(2027, 1, 25)),
            _working("w2", date(2027, 1, 26), date(2027, 2, 1)),
        ],
        # Emily's work days and the Family calendar don't count for Cam.
        "emily": [_working("e1", date(2027, 1, 25), date(2027, 1, 26))],
        "family": [_working("f1", date(2027, 2, 1), date(2027, 2, 2))],
    }
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]

    offered: list[list[date]] = []

    def first(days: Sequence[date]) -> date:
        offered.append(list(days))
        return days[0]

    reminders = HouseholdReminders(factory, clock=clock, choose=first)
    await reminders.consent(business_id, ids["Cam"], "+19255550100", source="setup by Cameron")
    await reminders.consent(business_id, ids["Emily"], "+19255550101", source="joined")
    tool = AddRandomDayReminder(reminders)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")

    token = SENDER.set(ids["Cam"])
    try:
        plan = await tool.prepare(business, {"what": "buy flowers"})
        assert plan.summary == (
            'Pick a random non-work day each month and remind you "buy flowers" at 9:00 AM, '
            "just for you?"
        )
        said, made = await tool.apply_now(business, plan.arguments)
    finally:
        SENDER.reset(token)
    assert offered == [[date(2027, 1, 25)]]
    assert said == (
        "Done: I'll pick a random non-work day each month and remind you at 9:00 AM "
        '(just for you). First one: Mon Jan 25. The text will only say "buy flowers".'
    )

    assert await reminders.reminders(business_id) == []
    assert await reminders.reminders(business_id, viewer=ids["Emily"]) == []
    [kept] = await reminders.reminders(business_id, viewer=ids["Cam"])
    assert (kept.repeat, kept.due_at) == (RANDOM_DAY, datetime(2027, 1, 25, 9, tzinfo=LA))

    clock.advance(datetime(2027, 1, 25, 9, 1, tzinfo=LA) - clock())
    texter = Texter()
    assert await reminders.send_due(texter) == 1
    assert texter.sent == [("+19255550100", 'Reminder: buy flowers\nReply "done" when it\'s done.')]
    # February: every day is free again (the Family calendar's work day too).
    assert offered[-1] == [date(2027, 2, 1) + timedelta(days=n) for n in range(28)]
    [kept] = await reminders.reminders(business_id, viewer=ids["Cam"])
    assert kept.due_at == datetime(2027, 2, 1, 9, tzinfo=LA)

    assert await tool.undo(business, made) == "Took that reminder back."
    assert await reminders.reminders(business_id, viewer=ids["Cam"]) == []


@pytest.mark.asyncio
async def test_a_random_day_reminder_moves_to_next_month_when_this_one_is_all_work(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 30, 8, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    google = FakeEvents()
    google.by_calendar = {"cam": [_working("w1", date(2027, 1, 31), date(2027, 2, 3))]}
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    reminders = HouseholdReminders(factory, clock=clock, choose=lambda days: days[0])
    picked = await reminders.next_random_day(
        business_id, ids["Cam"], at=datetime(2027, 1, 1, 9).time(), zone=LA
    )
    assert picked == datetime(2027, 2, 3, 9, tzinfo=LA)


@pytest.mark.asyncio
async def test_a_random_day_reminder_is_only_for_the_person_texting(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 20, 8, tzinfo=LA))
    business_id, _ = await household(factory, clock)
    tool = AddRandomDayReminder(HouseholdReminders(factory, clock=clock))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    with pytest.raises(Exception, match="person texting"):
        await tool.prepare(business, {"what": "buy flowers"})


@pytest.mark.asyncio
async def test_a_random_day_skips_a_fully_worked_month_and_counts_work_without_rings(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 30, 8, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    google = FakeEvents()
    # Emily has no work rings; her "Shift" days still count. All of February is work.
    google.by_calendar = {"emily": [ExternalEvent("s1", "Shift", True, starts_on=date(2027, 1, 31),
                                                  ends_on=date(2027, 3, 2))]}  # fmt: skip
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    reminders = HouseholdReminders(factory, clock=clock, choose=lambda days: days[0])
    picked = await reminders.next_random_day(
        business_id, ids["Emily"], at=datetime(2027, 1, 1, 9).time(), zone=LA
    )
    assert picked == datetime(2027, 3, 2, 9, tzinfo=LA)


@pytest.mark.asyncio
async def test_a_shift_added_on_the_picked_day_moves_it_without_a_text(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 20, 8, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock, choose=lambda days: days[0])
    await reminders.consent(business_id, ids["Cam"], "+19255550100", source="setup by Cameron")
    await reminders.add(
        business_id, title="buy flowers", due_at=datetime(2027, 1, 25, 9, tzinfo=LA),
        repeat=RANDOM_DAY, zone=LA, private_to=ids["Cam"],
    )  # fmt: skip
    google = FakeEvents()
    google.by_calendar = {"cam": [_working("w1", date(2027, 1, 25), date(2027, 1, 27))]}
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    clock.advance(datetime(2027, 1, 25, 9, 1, tzinfo=LA) - clock())
    texter = Texter()
    assert await reminders.send_due(texter) == 0
    assert texter.sent == []
    [kept] = await reminders.reminders(business_id, viewer=ids["Cam"])
    assert kept.due_at == datetime(2027, 1, 27, 9, tzinfo=LA)
