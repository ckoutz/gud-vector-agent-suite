from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import (
    LogDone,
    RepeatAfterLog,
    _next,
    mom_bot_change_tools,
)
from gvas.composition.pilot import HOUSE_ONLY_TOOLS
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.scheduling.household.records import HouseholdReminderRecord
from gvas.scheduling.household.reminders import (
    MONTHLY,
    ONCE,
    HouseholdReminders,
    Reminder,
    after_log,
)
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


def test_a_month_after_the_31st_is_the_last_day_of_next_month() -> None:
    nine = datetime(2027, 1, 16, 9, tzinfo=LA)

    def month(logged: datetime) -> datetime | None:
        return after_log(logged, at=nine, repeat=MONTHLY, every=1, zone=LA)

    assert month(datetime(2027, 1, 31, 20, tzinfo=LA)) == datetime(2027, 2, 28, 9, tzinfo=LA)
    assert month(datetime(2028, 1, 31, 20, tzinfo=LA)) == datetime(2028, 2, 29, 9, tzinfo=LA)
    assert month(datetime(2026, 12, 16, 21, 15, tzinfo=LA)) == datetime(2027, 1, 16, 9, tzinfo=LA)


@pytest.mark.asyncio
async def test_monthly_after_the_last_dose_follows_each_logged_dose(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 18, 22, 44, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    jan_1 = datetime(2027, 1, 1, 9, tzinfo=LA)
    pill = await reminders.add(
        business_id, title="Murphy's Simparica", due_at=jan_1, member_id=ids["Murphy"], zone=LA
    )
    tool = RepeatAfterLog(reminders)
    assert not hasattr(tool, "instant")  # always asks YES
    assert "change_repeat_after_log" in HOUSE_ONLY_TOOLS
    assert "change_repeat_after_log" in {c.spec.name for c in mom_bot_change_tools(factory)}
    monthly = {"reminder_id": str(pill), "repeat": MONTHLY, "every": 1}

    # Nothing logged: nothing to count from, so ask; never pick a date.
    with pytest.raises(OwnerChangeRefusedError, match="when it was last given"):
        await tool.prepare(business, monthly)

    await reminders.log(
        business_id, "gave Simparica Trio", member_id=ids["Murphy"],
        logged_at=datetime(2026, 12, 16, 21, 15, tzinfo=LA),
    )  # fmt: skip
    plan = await tool.prepare(business, monthly)
    assert plan.summary == (
        "Make \"Murphy's Simparica\" every month, counted from each time it's logged? "
        "Last logged Wed Dec 16, 9:15 PM, so next Sat Jan 16, 9:00 AM "
        "(instead of Fri Jan 1, 9:00 AM)."
    )
    # Proposed only: the Jan 1 reminder stays until the YES.
    [still] = await reminders.reminders(business_id)
    assert (still.repeat, still.due_at, still.follows_log) == (ONCE, jan_1, False)

    assert await tool.apply(business, plan.arguments) == (
        "Done: \"Murphy's Simparica\" is every month, counted from each time it's logged; "
        "next Sat Jan 16, 9:00 AM."
    )
    [saved] = await reminders.reminders(business_id)
    assert (saved.id, saved.repeat, saved.every, saved.follows_log) == (pill, MONTHLY, 1, True)
    assert saved.due_at == datetime(2027, 1, 16, 9, tzinfo=LA)
    assert saved.last_done_at == datetime(2026, 12, 16, 21, 15, tzinfo=LA)

    # Backfilled older doses never move it.
    for day in (10, 14):
        await reminders.log(
            business_id, "Simparica", reminder_id=pill,
            logged_at=datetime(2026, 12, day, 8, tzinfo=LA),
        )  # fmt: skip
        [same] = await reminders.reminders(business_id)
        assert same.due_at == datetime(2027, 1, 16, 9, tzinfo=LA)
        assert same.last_done_at == datetime(2026, 12, 16, 21, 15, tzinfo=LA)

    log = LogDone(reminders)
    # A late dose, said without naming the reminder: the next one moves to a month after it.
    clock.now = datetime(2027, 1, 20, 20, tzinfo=LA)
    plan = await log.prepare(business, {"what": "gave Murphy his Simparica", "about": "Murphy"})
    assert plan.arguments["reminder"] == str(pill)
    said, late = await log.apply_now(business, plan.arguments)
    assert said == (
        'Marked off "gave Murphy his Simparica", Wed Jan 20, 8:00 PM. '
        'Next "Murphy\'s Simparica": Sat Feb 20, 9:00 AM.'
    )
    # Undo puts the next date back.
    assert await log.undo(business, late) == 'Took back "gave Murphy his Simparica".'
    [back] = await reminders.reminders(business_id)
    assert back.due_at == datetime(2027, 1, 16, 9, tzinfo=LA)

    # Texted at 9, then logged that evening as given at 8 that morning: answered, not "no dose".
    async with factory() as session, session.begin():
        row = await session.get(HouseholdReminderRecord, pill)
        assert row is not None
        row.last_sent_at = datetime(2027, 1, 16, 9, tzinfo=LA)
    clock.now = datetime(2027, 1, 16, 20, tzinfo=LA)
    [texted] = await reminders.reminders(business_id)
    assert "no dose logged since" in _next(texted, LA)
    given = await reminders.log(
        business_id, "Simparica", reminder_id=pill, logged_at=datetime(2027, 1, 16, 8, tzinfo=LA)
    )
    [answered] = await reminders.reminders(business_id)
    assert _next(answered, LA) == "Tue Feb 16, 9:00 AM"
    await reminders.unlog(business_id, given)

    # An early dose moves it earlier.
    clock.now = datetime(2027, 1, 10, 8, tzinfo=LA)
    plan = await log.prepare(business, {"what": "simparico given", "about": "Murphy"})
    said, _ = await log.apply_now(business, plan.arguments)
    assert said.endswith('Next "Murphy\'s Simparica": Wed Feb 10, 9:00 AM.')

    # A dose on the 31st: next is the last day of February.
    clock.now = datetime(2027, 1, 31, 19, tzinfo=LA)
    said, _ = await log.apply_now(
        business, (await log.prepare(business, {"what": "Simparica", "about": "Murphy"})).arguments
    )
    assert said.endswith('Next "Murphy\'s Simparica": Sun Feb 28, 9:00 AM.')
    clock.now = datetime(2027, 2, 28, 19, tzinfo=LA)
    said, _ = await log.apply_now(
        business, (await log.prepare(business, {"what": "Simparica", "about": "Murphy"})).arguments
    )
    assert said.endswith('Next "Murphy\'s Simparica": Sun Mar 28, 9:00 AM.')

    # A different booster for Murphy doesn't count as this one.
    booster = await reminders.add(
        business_id, title="Murphy's rabies booster", due_at=datetime(2027, 6, 1, 9, tzinfo=LA),
        member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    await reminders.log(
        business_id, "rabies booster", member_id=ids["Murphy"],
        logged_at=datetime(2026, 12, 1, 9, tzinfo=LA),
    )  # fmt: skip
    await tool.apply(
        business,
        (await tool.prepare(
            business, {"reminder_id": str(booster), "repeat": MONTHLY, "every": 12}
        )).arguments,
    )  # fmt: skip
    plan = await log.prepare(business, {"what": "distemper booster", "about": "Murphy"})
    assert plan.arguments["reminder"] is None
    await reminders.cancel(business_id, booster)

    # Something else logged for Murphy doesn't touch it.
    other, _ = await log.apply_now(
        business,
        (await log.prepare(business, {"what": "heartworm pill", "about": "Murphy"})).arguments,
    )
    assert other == 'Logged "heartworm pill" for Murphy, Sun Feb 28, 7:00 PM.'
    [kept] = await reminders.reminders(business_id)
    assert kept.due_at == datetime(2027, 3, 28, 9, tzinfo=LA)


@pytest.mark.asyncio
async def test_counting_from_a_dose_long_past_asks_for_the_next_date(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 18, 22, 44, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    flea = await reminders.add(
        business_id, title="flea pill", due_at=datetime(2027, 1, 1, 9, tzinfo=LA),
        member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    await reminders.log(
        business_id, "flea pill", member_id=ids["Murphy"],
        logged_at=clock.now - timedelta(days=60),
    )  # fmt: skip
    tool = RepeatAfterLog(reminders)
    with pytest.raises(OwnerChangeRefusedError, match="has passed already"):
        await tool.prepare(business, {"reminder_id": str(flea), "repeat": MONTHLY, "every": 1})
    # Every 3 months from that dose still lies ahead.
    plan = await tool.prepare(business, {"reminder_id": str(flea), "repeat": MONTHLY, "every": 3})
    assert "every 3 months" in plan.summary and "next Tue Jan 19, 9:00 AM" in plan.summary
    [saved] = await reminders.reminders(business_id)
    assert saved.repeat == ONCE


def test_a_texted_dose_not_logged_yet_says_so() -> None:
    from dataclasses import replace
    from uuid import uuid4

    texted = Reminder(
        uuid4(), "Murphy's Simparica", "Murphy", datetime(2027, 2, 16, 9, tzinfo=LA), MONTHLY, 1,
        datetime(2026, 12, 16, 21, 15, tzinfo=LA), follows_log=True,
        last_sent_at=datetime(2027, 1, 16, 9, tzinfo=LA),
    )  # fmt: skip
    assert _next(texted, LA) == (
        "Tue Feb 16, 9:00 AM (texted Sat Jan 16, 9:00 AM, no dose logged since)"
    )
    logged = replace(texted, last_done_at=datetime(2027, 1, 16, 10, tzinfo=LA))
    assert _next(logged, LA) == "Tue Feb 16, 9:00 AM"
    # Moved later by hand and never texted: just the new date.
    assert _next(replace(texted, last_sent_at=None), LA) == "Tue Feb 16, 9:00 AM"
    assert _next(replace(texted, follows_log=False), LA) == "Tue Feb 16, 9:00 AM"
