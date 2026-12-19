from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import (
    SENDER,
    AddReminder,
    DoneChartDay,
    DoneChore,
    LogDone,
    SetReminderRepeat,
)
from gvas.composition.pilot import HOUSE_ONLY_TOOLS, _PilotWords
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.records import HouseholdReminderRecord
from gvas.scheduling.household.reminders import MONTHLY, ONCE, WEEKLY, HouseholdReminders
from gvas.scheduling.household.routines import HouseholdChoreRules, weekday_mask
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


@pytest.mark.asyncio
async def test_done_after_a_reminder_marks_it_off_at_once_and_undo_puts_it_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 18, 1, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    trash = await reminders.add(
        business_id, title="take out the trash", due_at=datetime(2026, 12, 23, 18, tzinfo=LA),
        repeat=WEEKLY, member_id=ids["Cam"], zone=LA,
    )  # fmt: skip
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    log = LogDone(reminders)

    assert await log.instant(business) is True
    args = {"what": "take out the trash", "about": None, "reminder_id": str(trash), "when": None}
    plan = await log.prepare(business, args)
    said, made = await log.apply_now(business, plan.arguments)
    assert said == 'Marked off "take out the trash", Wed Dec 16, 6:01 PM.'
    assert (await reminders.get(business_id, trash)).last_done_at == clock()  # type: ignore[union-attr]
    assert [e.text for e in await reminders.logs(business_id)] == ["take out the trash"]

    assert await log.undo(business, made) == 'Took back "take out the trash".'
    assert (await reminders.get(business_id, trash)).last_done_at is None  # type: ignore[union-attr]
    assert await reminders.logs(business_id) == []
    assert await log.undo(business, made) == "That's taken back already."

    # Taking back a second "done" leaves the first one.
    first = clock()
    await reminders.log(business_id, "take out the trash", reminder_id=trash)
    clock.advance(timedelta(hours=1))
    _, made = await log.apply_now(business, plan.arguments)
    await log.undo(business, made)
    assert (await reminders.get(business_id, trash)).last_done_at == first  # type: ignore[union-attr]

    pill = {"what": "gave Murphy his pill", "about": "Murphy", "reminder_id": None, "when": None}
    plan = await log.prepare(business, pill)
    logged = 'Logged "gave Murphy his pill" for Murphy, Wed Dec 16, 7:01 PM.'
    assert (await log.apply_now(business, plan.arguments))[0] == logged

    assert await _PilotWords(log).instant(business) is False
    await reminders.set_ask_yes(business_id, on=True)
    assert await log.instant(business) is False
    assert await log.apply(business, plan.arguments) == logged


@pytest.mark.asyncio
async def test_a_chore_is_crossed_off_at_once_and_undo_puts_it_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 18, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    chores = HouseholdChores(factory, clock=clock)
    chore = await chores.add(business_id, "fold the laundry", member_id=ids["Cam"])
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    done = DoneChore(reminders, chores)

    assert await done.instant(business) is True
    plan = await done.prepare(business, {"chore_id": str(chore)})
    said, made = await done.apply_now(business, plan.arguments)
    assert said == 'Crossed off "fold the laundry" on Cam\'s sticky.'
    [row] = await chores.board(business_id, LA)
    assert row.done_at is not None
    with pytest.raises(OwnerChangeRefusedError, match="crossed off already"):
        await done.prepare(business, {"chore_id": str(chore)})

    assert await done.undo(business, made) == 'Put "fold the laundry" back on the board.'
    [row] = await chores.board(business_id, LA)
    assert row.done_at is None

    assert await _PilotWords(done).instant(business) is False


@pytest.mark.asyncio
async def test_trash_is_out_crosses_off_the_chart_day_at_once_and_undo_puts_it_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 18, tzinfo=LA))  # a Wednesday
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    rules = HouseholdChoreRules(factory, clock=clock)
    wednesday = weekday_mask(["Wednesday"])
    await rules.add(business_id, "Take out the trash", kind="fixed", people=[ids["Cam"]],
                    weekdays=wednesday)  # fmt: skip
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    done = DoneChartDay(reminders, rules)

    assert await done.instant(business) is True
    with pytest.raises(OwnerChangeRefusedError, match="isn't on today's chore chart"):
        await done.prepare(business, {"what": "dishes"})
    plan = await done.prepare(business, {"what": "trash"})
    said, made = await done.apply_now(business, plan.arguments)
    assert said == 'Marked off "Take out the trash" for Cam on the chore chart, Wed Dec 16.'
    [day] = await rules.today(business_id)
    assert (day.member_id, day.done_at) == (ids["Cam"], clock())
    with pytest.raises(OwnerChangeRefusedError, match="crossed off already"):
        await done.prepare(business, {"what": "the trash is out"})

    assert await done.undo(business, made) == 'Put "Take out the trash" back on the chore chart.'
    [day] = await rules.today(business_id)
    assert day.done_at is None
    assert (await done.prepare(business, {"what": "the trash is out"})).arguments == plan.arguments

    await rules.add(business_id, "Take out the recycling", kind="fixed", people=[ids["Cam"]],
                    weekdays=wednesday)  # fmt: skip
    with pytest.raises(OwnerChangeRefusedError, match="Which one"):
        await done.prepare(business, {"what": "take out"})

    clock.advance(timedelta(days=1))
    assert await done.undo(business, made) == "That chore chart day is over."
    with pytest.raises(OwnerChangeRefusedError, match="chore chart day is over"):
        await done.apply_now(business, plan.arguments)

    # Pilot families don't get it at all.
    assert done.spec.name in HOUSE_ONLY_TOOLS


@pytest.mark.asyncio
async def test_a_chart_day_is_never_swapped_for_another_and_same_names_say_whose(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 18, tzinfo=LA))  # a Wednesday
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    rules = HouseholdChoreRules(factory, clock=clock)
    wednesday = weekday_mask(["Wednesday"])
    cam, emily = ids["Cam"], ids["Emily"]
    for text, who in (("Wipe the kitchen counters", cam), ("Dishes", cam), ("Dishes", emily)):
        await rules.add(business_id, text, kind="fixed", people=[who], weekdays=wednesday)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    done = DoneChartDay(reminders, rules)

    # Not today's chore: nothing else stands in for it.
    for said in ("kitchen trash", "the trash is out", "counters and trash"):
        with pytest.raises(OwnerChangeRefusedError, match="isn't on today's chore chart"):
            await done.prepare(business, {"what": said})
    plan = await done.prepare(business, {"what": "the counters are done"})
    assert plan.summary == 'Cross off "Wipe the kitchen counters" on the chore chart?'

    await rules.add(
        business_id, "Wipe the counters", kind="fixed", people=[cam], weekdays=wednesday
    )
    [wiped] = [d for d in await rules.today(business_id) if d.text == "Wipe the counters"]
    await rules.mark(business_id, wiped.id, done=True, by="Kitchen")
    with pytest.raises(OwnerChangeRefusedError, match='Did you mean "Wipe the kitchen counters"'):
        await done.prepare(business, {"what": "counters"})
    with pytest.raises(OwnerChangeRefusedError, match="crossed off already"):
        await done.prepare(business, {"what": "wipe the counters"})
    plan = await done.prepare(business, {"what": "wipe the kitchen counters"})
    assert plan.summary == 'Cross off "Wipe the kitchen counters" on the chore chart?'
    await rules.add(business_id, "Trash", kind="fixed", people=[emily], weekdays=wednesday)
    await rules.add(
        business_id, "Take out the trash", kind="fixed", people=[cam], weekdays=wednesday
    )
    token = SENDER.set(cam)
    try:  # the texter's own chore, not someone else's that's named more exactly
        plan = await done.prepare(business, {"what": "trash"})
        assert plan.summary == 'Cross off "Take out the trash" on the chore chart?'
    finally:
        SENDER.reset(token)
    plan = await done.prepare(business, {"what": "trash"})  # no texter: the exact name
    assert plan.summary == 'Cross off "Trash" on the chore chart?'
    with pytest.raises(
        OwnerChangeRefusedError, match="Which one: Cam's Take out the trash or Emily's Trash"
    ):
        await done.prepare(business, {"what": "the trash is out"})

    with pytest.raises(OwnerChangeRefusedError, match="Which one: Cam's Dishes or Emily's Dishes"):
        await done.prepare(business, {"what": "dishes"})
    days = {d.member_id: str(d.id) for d in await rules.today(business_id) if d.text == "Dishes"}
    plan = await done.prepare(business, {"what": "Emily's dishes"})
    assert plan.arguments == {"day": days[emily]}
    token = SENDER.set(cam)
    try:
        assert (await done.prepare(business, {"what": "dishes"})).arguments == {"day": days[cam]}
    finally:
        SENDER.reset(token)
    with pytest.raises(OwnerChangeRefusedError, match="isn't on Murphy's chore chart today"):
        await done.prepare(business, {"what": "Murphy's trash"})
    await rules.add(business_id, "Feed Murphy", kind="fixed", people=[cam], weekdays=wednesday)
    await rules.add(
        business_id, "Feed Murphy and Spot", kind="fixed", people=[cam], weekdays=wednesday
    )
    await rules.add(
        business_id, "Help Emily with the bins", kind="fixed", people=[cam], weekdays=wednesday
    )
    plan = await done.prepare(business, {"what": "feed Murphy"})  # a name in the title
    assert plan.summary == 'Cross off "Feed Murphy" on the chore chart?'
    with pytest.raises(OwnerChangeRefusedError, match="isn't on Emily's chore chart today"):
        await done.prepare(business, {"what": "Emily's bins"})
    await rules.add(business_id, "Take trash out", kind="fixed", people=[cam], weekdays=wednesday)
    plan = await done.prepare(business, {"what": "Emily's trash out"})  # only her chores
    assert plan.summary == 'Cross off "Trash" on the chore chart?'
    [emilys] = [
        d for d in await rules.today(business_id) if d.text == "Dishes" and d.member_id == emily
    ]
    await rules.mark(business_id, emilys.id, done=True, by="Kitchen")
    plan = await done.prepare(business, {"what": "dishes"})  # the one still open
    assert plan.summary == 'Cross off "Dishes" on the chore chart?'
    assert plan.arguments == {"day": days[cam]}


@pytest.mark.asyncio
async def test_a_stated_repeat_goes_on_the_saved_reminder_and_the_reply_says_what_was_saved(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """ "It should be given monthly" about Murphy's one-off Simparica reminder."""

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 18, 20, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    jan_1 = datetime(2027, 1, 1, 9, tzinfo=LA)
    pill = await reminders.add(
        business_id, title="Murphy's Simparica", due_at=jan_1, member_id=ids["Murphy"], zone=LA
    )
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = SetReminderRepeat(reminders)
    assert await tool.instant(business) is True
    assert "change_reminder_repeat" in HOUSE_ONLY_TOOLS

    monthly = {"reminder_id": str(pill), "repeat": MONTHLY, "every": 1,
               "when": "2027-01-16T09:00:00"}  # fmt: skip
    plan = await tool.prepare(business, monthly)
    said, made = await tool.apply_now(business, plan.arguments)
    assert (
        said == 'Done: the reminder "Murphy\'s Simparica" is every month, next Sat Jan 16, 9:00 AM.'
    )
    [saved] = await reminders.reminders(business_id)
    assert (saved.id, saved.repeat, saved.every) == (pill, MONTHLY, 1)
    assert saved.due_at == datetime(2027, 1, 16, 9, tzinfo=LA)

    assert await tool.undo(business, made) == (
        'Put the reminder "Murphy\'s Simparica" back: once, next Fri Jan 1, 9:00 AM.'
    )
    [back] = await reminders.reminders(business_id)
    assert (back.repeat, back.due_at) == (ONCE, jan_1)

    # Said with no day, but the saved date doesn't follow the last dose: ask, never pick.
    await reminders.log(
        business_id, "gave Simparica Trio", member_id=ids["Murphy"],
        logged_at=datetime(2026, 12, 16, 21, 15, tzinfo=LA),
    )  # fmt: skip
    with pytest.raises(OwnerChangeRefusedError, match="which day of the month"):
        await tool.prepare(business, {**monthly, "when": None})
    [still] = await reminders.reminders(business_id)
    assert (still.repeat, still.due_at) == (ONCE, jan_1)
    await reminders.move(business_id, pill, due_at=datetime(2027, 1, 16, 9, tzinfo=LA), zone=LA)

    # No date said and it fits: the saved next date stays, and the reply names it.
    plan = await tool.prepare(business, {**monthly, "when": None})
    said, _ = await tool.apply_now(business, plan.arguments)
    assert (
        said == 'Done: the reminder "Murphy\'s Simparica" is every month, next Sat Jan 16, 9:00 AM.'
    )

    # A dose logged against the reminder in other words still counts.
    clock.advance(timedelta(days=1))
    await reminders.log(
        business_id, "chewable given", reminder_id=pill,
        logged_at=datetime(2026, 12, 18, 21, 15, tzinfo=LA),
    )  # fmt: skip
    with pytest.raises(OwnerChangeRefusedError, match="chewable given"):
        await tool.prepare(business, {**monthly, "when": None})

    # Nothing saved, so never "Done".
    await reminders.cancel(business_id, pill)
    with pytest.raises(OwnerChangeRefusedError):
        await tool.apply_now(business, plan.arguments)
    past = {**monthly, "when": "2026-12-01T09:00:00"}
    other = await reminders.add(business_id, title="vet", due_at=jan_1, zone=LA)
    with pytest.raises(OwnerChangeRefusedError):
        await tool.apply_now(
            business, (await tool.prepare(business, {**past, "reminder_id": str(other)})).arguments
        )
    assert (await reminders.get(business_id, other)).repeat == ONCE  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_a_new_reminder_is_confirmed_with_its_date_time_and_repeat(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 18, 20, 8, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = AddReminder(reminders)
    args = {"what": "Give Murphy his Simparica dose", "when": "2027-01-16T09:00:00",
            "about": "Murphy", "repeat": MONTHLY, "every": 1}  # fmt: skip
    said, _ = await tool.apply_now(business, (await tool.prepare(business, args)).arguments)
    assert said == (
        'Done: I\'ll remind you "Give Murphy his Simparica dose" Sat Jan 16, 9:00 AM, every month.'
    )
    once = {**args, "what": "vet", "repeat": ONCE, "when": "2026-12-01T09:00:00"}
    with pytest.raises(OwnerChangeRefusedError):
        await tool.apply_now(business, (await tool.prepare(business, once)).arguments)
    assert len(await reminders.reminders(business_id)) == 1


@pytest.mark.asyncio
async def test_a_monthly_reminder_keeps_its_saved_day_when_only_the_interval_changes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 30, 10, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    rent = await reminders.add(
        business_id, title="rent", due_at=datetime(2027, 1, 31, 9, tzinfo=LA), repeat=MONTHLY,
        zone=LA,
    )  # fmt: skip
    async with factory() as session, session.begin():
        row = await session.get(HouseholdReminderRecord, rent)
        assert row is not None and row.anchor_day == 31
        row.due_at = datetime(2027, 2, 28, 9, tzinfo=LA)  # sent on Jan 31, next on Feb 28
    await reminders.set_repeat(business_id, rent, repeat=MONTHLY, every=2, due_at=None, zone=LA)
    async with factory() as session:
        row = await session.get(HouseholdReminderRecord, rent)
        assert row is not None and row.anchor_day == 31
