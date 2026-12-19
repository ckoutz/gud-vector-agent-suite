from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import SENDER, AddChore, AddReminder, DoneChore
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import CAM_PHONE, Texter, _household

LA = ZoneInfo("America/Los_Angeles")


@pytest.mark.asyncio
async def test_only_cam_is_ever_texted_even_with_emilys_phone_on_file(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    await reminders.consent(business_id, ids["Emily"], "+19255550101", source="test only")
    assert [r.member for r in await reminders.recipients(business_id)] == ["Cam"]
    await reminders.add(
        business_id, title="Vet", due_at=datetime(2026, 12, 1, 9, tzinfo=LA), zone=LA
    )
    clock.advance(timedelta(hours=2))
    texter = Texter()
    assert await reminders.send_due(texter) == 1
    assert [phone for _, phone, *_ in texter.sent] == [CAM_PHONE]


@pytest.mark.asyncio
async def test_private_items_stay_off_the_screen_and_go_only_to_their_owner(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    chores = HouseholdChores(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    nine = datetime(2026, 12, 1, 9, tzinfo=LA)
    shared = await reminders.add(business_id, title="Trash", due_at=nine, zone=LA)
    mine = await reminders.add(
        business_id, title="Gift", due_at=nine, zone=LA, private_to=ids["Cam"]
    )
    hers = await reminders.add(
        business_id, title="Hers", due_at=nine, zone=LA, private_to=ids["Emily"]
    )
    assert [r.id for r in await reminders.reminders(business_id)] == [shared]
    seen = {r.id for r in await reminders.reminders(business_id, viewer=ids["Cam"])}
    assert seen == {shared, mine}
    assert hers not in seen
    clock.advance(timedelta(hours=2))
    texter = Texter()
    await reminders.send_due(texter)
    assert sorted(text.split("\n")[0] for _, _, text, _ in texter.sent) == [
        "Reminder: Gift",
        "Reminder: Trash",
    ]

    open_ = await chores.add(business_id, "Dishes", member_id=ids["Cam"])
    secret = await chores.add(business_id, "Ring", member_id=ids["Cam"], private_to=ids["Cam"])
    assert [c.id for c in await chores.board(business_id, LA)] == [open_]
    assert [c.id for c in await chores.board(business_id, LA, viewer=ids["Emily"])] == [open_]
    assert {c.id for c in await chores.board(business_id, LA, viewer=ids["Cam"])} == {
        open_,
        secret,
    }


@pytest.mark.asyncio
async def test_just_for_me_by_text_keeps_it_to_the_texter(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    chores = HouseholdChores(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    todo = AddChore(reminders, chores)
    ask = {"what": "Buy ring", "about": "Cam", "private": True}
    with pytest.raises(OwnerChangeRefusedError):
        await todo.prepare(business, ask)  # nobody known is texting
    token = SENDER.set(ids["Cam"])
    try:
        plan = await todo.prepare(business, ask)
        assert "just for you" in plan.summary
        said, ring = await todo.apply_now(business, plan.arguments)
        assert said == 'Added the to-do "Buy ring" (just for you, not on the screen).'
        done, _ = await DoneChore(reminders, chores).apply_now(business, {"chore": ring})
        assert done == 'Crossed off "Buy ring".'
        shared = await todo.prepare(business, {"what": "Mop", "about": "Cam"})
        assert shared.arguments["private_to"] is None
        remind = AddReminder(reminders)
        later = await remind.prepare(
            business, {"what": "Gift", "when": "2026-12-02T10:00", "private": True}
        )
        await remind.apply_now(business, later.arguments)
    finally:
        SENDER.reset(token)
    assert [c.text for c in await chores.board(business_id, LA)] == []
    assert [r.title for r in await reminders.reminders(business_id)] == []
    assert [r.title for r in await reminders.reminders(business_id, viewer=ids["Cam"])] == ["Gift"]


@pytest.mark.asyncio
async def test_private_logs_stay_with_the_owner_and_no_private_reminder_for_the_untextable(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    nine = datetime(2026, 12, 1, 9, tzinfo=LA)
    gift = await reminders.add(
        business_id, title="Gift", due_at=nine, zone=LA, private_to=ids["Cam"]
    )
    await reminders.log(business_id, "Bought the gift", reminder_id=gift)
    await reminders.log(business_id, "Fed Murphy")
    assert [e.text for e in await reminders.logs(business_id)] == ["Fed Murphy"]
    assert {e.text for e in await reminders.logs(business_id, viewer=ids["Cam"])} == {
        "Bought the gift",
        "Fed Murphy",
    }
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    token = SENDER.set(ids["Emily"])
    try:
        with pytest.raises(OwnerChangeRefusedError, match="can't text you"):
            await AddReminder(reminders).prepare(
                business, {"what": "Spa", "when": "2026-12-02T10:00", "private": True}
            )
    finally:
        SENDER.reset(token)
