from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import AddGroceries, CheckGroceries
from gvas.composition.pilot import _PilotWords
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
WEEK = {"start": "2026-12-01", "end": "2026-12-08"}
PATH = "/v1/household/display"


@pytest.mark.asyncio
async def test_one_shared_list_ticks_like_chores_and_clears_checked(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    other_id, _ = await _household(factory, Clock(start))
    now = [start]
    groceries = HouseholdGroceries(factory, clock=lambda: now[0])
    links = HouseholdDisplayLinks(factory, clock=Clock(start))
    kitchen = await links.issue(business_id, "Kitchen")
    hall = await links.issue(business_id, "Hall")
    theirs = await links.issue(other_id, "Theirs")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=Clock(start)),
            HouseholdChores(factory, clock=Clock(start)), groceries=groceries,
            clock=lambda: now[0],
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    async def lines(issued) -> list[tuple[str, bool]]:  # type: ignore[no-untyped-def]
        view = await api.get(PATH, params=WEEK, headers=key(issued))
        return [(g["text"], g["done_at"] is not None) for g in view.json()["groceries"]]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.post(PATH + "/groceries", json={"text": "milk"})).status_code == 401
        added = await api.post(
            PATH + "/groceries", json={"text": " milk ,  2 lemons, "}, headers=key(kitchen)
        )
        assert added.status_code == 201 and added.headers["cache-control"] == "no-store"
        assert [g["text"] for g in added.json()] == ["milk", "2 lemons"]
        now[0] = start + timedelta(seconds=1)
        again = await api.post(PATH + "/groceries", json={"text": "Milk, eggs"}, headers=key(hall))
        assert [g["text"] for g in again.json()] == ["eggs"]
        assert (
            await api.post(PATH + "/groceries", json={"text": " , "}, headers=key(hall))
        ).status_code == 422
        assert await lines(hall) == [("milk", False), ("2 lemons", False), ("eggs", False)]
        assert await lines(theirs) == []

        milk, lemons = added.json()[0]["id"], added.json()[1]["id"]
        tick = await api.post(PATH + f"/groceries/{milk}", json={"done": True}, headers=key(hall))
        assert tick.status_code == 200 and tick.json()["done_at"]
        assert (
            await api.post(PATH + f"/groceries/{milk}", json={"done": True}, headers=key(theirs))
        ).status_code == 404
        assert await lines(kitchen) == [("2 lemons", False), ("eggs", False), ("milk", True)]
        # Checked milk is off the open list, so adding it again is a new line.
        now[0] = start + timedelta(seconds=2)
        await api.post(PATH + "/groceries", json={"text": "milk"}, headers=key(kitchen))
        reopened = await api.post(
            PATH + f"/groceries/{milk}", json={"done": False}, headers=key(hall)
        )
        assert reopened.json()["id"] != milk and reopened.json()["done_at"] is None
        assert await lines(kitchen) == [("2 lemons", False), ("eggs", False), ("milk", False)]
        assert (await api.post(PATH + "/groceries/clear", headers=key(kitchen))).status_code == 204
        assert await lines(kitchen) == [("2 lemons", False), ("eggs", False), ("milk", False)]

        await api.post(PATH + f"/groceries/{lemons}", json={"done": True}, headers=key(hall))
        now[0] = start + timedelta(days=1, minutes=1)
        assert await lines(kitchen) == [("eggs", False), ("milk", False)]


@pytest.mark.asyncio
async def test_oma_adds_and_checks_off_groceries_after_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    reminders = HouseholdReminders(factory, clock=Clock(start))
    groceries = HouseholdGroceries(factory, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    add, check = AddGroceries(reminders, groceries), CheckGroceries(reminders, groceries)

    plan = await add.prepare(business, {"items": ["milk", " eggs ", "milk"]})
    assert plan.summary == "Add to the shopping list: milk, eggs?"
    assert await groceries.items(business_id) == []  # nothing until YES
    assert await add.apply(business, plan.arguments) == "Added to the shopping list: milk, eggs."
    with pytest.raises(OwnerChangeRefusedError, match="already on"):
        await add.prepare(business, {"items": ["Milk"]})

    with pytest.raises(OwnerChangeRefusedError, match="not on the shopping list"):
        await check.prepare(business, {"items": ["bread"]})
    await groceries.add(business_id, ["oat milk"], by="Text")
    got = await check.prepare(business, {"items": ["milk"]})
    assert got.summary == "Check off milk?"
    assert await check.apply(business, got.arguments) == "Checked off milk on the shopping list."
    assert sorted((g.done_at is not None, g.text) for g in await groceries.items(business_id)) == [
        (False, "eggs"),
        (False, "oat milk"),
        (True, "milk"),
    ]


@pytest.mark.asyncio
async def test_small_changes_are_made_at_once_with_undo_unless_yes_is_turned_on(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    reminders = HouseholdReminders(factory, clock=Clock(start))
    groceries = HouseholdGroceries(factory, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    add = AddGroceries(reminders, groceries)

    # Off until someone turns it on in Settings.
    assert await reminders.asks_yes(business_id) is False
    assert await add.instant(business) is True
    plan = await add.prepare(business, {"items": ["milk", "eggs"]})
    said, made = await add.apply_now(business, plan.arguments)
    assert said == "Added to the shopping list: milk, eggs."
    await groceries.add(business_id, ["bread"], by="Kitchen")
    assert await add.undo(business, made) == "Took milk, eggs off the shopping list."
    assert [g.text for g in await groceries.items(business_id)] == ["bread"]
    assert await add.undo(business, made) == "Those are off the shopping list already."

    await reminders.set_ask_yes(business_id, on=True)
    assert await add.instant(business) is False
    await reminders.set_ask_yes(business_id, on=False)
    assert await add.instant(business) is True


@pytest.mark.asyncio
async def test_checking_off_is_done_at_once_with_undo_but_a_pilot_family_says_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    reminders = HouseholdReminders(factory, clock=Clock(start))
    groceries = HouseholdGroceries(factory, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    check = CheckGroceries(reminders, groceries)
    await groceries.add(business_id, ["milk", "eggs", "bread"], by="Text")

    assert await check.instant(business) is True
    plan = await check.prepare(business, {"items": ["milk", "eggs"]})
    said, made = await check.apply_now(business, plan.arguments)
    assert said == "Checked off milk, eggs on the shopping list."
    assert {g.text for g in await groceries.items(business_id) if g.done_at} == {"milk", "eggs"}
    assert await check.undo(business, made) == "Put milk, eggs back on the shopping list."
    assert all(g.done_at is None for g in await groceries.items(business_id))

    await groceries.add(business_id, ["oat milk", "oat bread"], by="Text")
    with pytest.raises(OwnerChangeRefusedError, match="Which one: oat milk or oat bread"):
        await check.prepare(business, {"items": ["oat"]})
    await groceries.add(business_id, ["cheddar cheese", "cream cheese"], by="Text")
    plan = await check.prepare(business, {"items": ["cheese", "cream cheese"]})
    assert plan.summary == "Check off cheddar cheese, cream cheese?"

    assert await _PilotWords(check).instant(business) is False
    await reminders.set_ask_yes(business_id, on=True)
    assert await check.instant(business) is False
