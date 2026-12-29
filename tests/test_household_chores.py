from datetime import datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores, sticky_notice
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.records import HouseholdChoreRecord
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


@pytest.mark.asyncio
async def test_display_link_crosses_off_only_its_households_chores(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 17, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    other_id, other_ids = await _household(factory, clock)
    chores = HouseholdChores(factory, clock=clock)
    trash = await chores.add(business_id, "Take out  trash", member_id=ids["Cam"])
    theirs = await chores.add(other_id, "Not yours", member_id=other_ids["Cam"])
    with pytest.raises(ValueError):
        await chores.add(business_id, "Wrong house", member_id=other_ids["Cam"])
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(links, HouseholdCalendar(factory, clock=clock), chores)
    )
    key = {"Authorization": f"Bearer {issued.token}"}
    day = {"start": "2026-12-01", "end": "2026-12-02"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        url = f"/v1/household/display/chores/{trash}"
        assert (await api.post(url, json={"done": True})).status_code == 401
        other = f"/v1/household/display/chores/{theirs}"
        assert (await api.post(other, json={"done": True}, headers=key)).status_code == 404
        assert (
            await api.post(f"/v1/household/display/chores/{uuid4()}", json={"done": True},
                           headers=key)
        ).status_code == 404  # fmt: skip
        ticked = await api.post(url, json={"done": True}, headers=key)
        assert ticked.status_code == 200 and ticked.json()["done_at"] is not None
        [shown] = (await api.get("/v1/household/display", params=day, headers=key)).json()["chores"]
        assert shown["text"] == "Take out trash" and shown["done_at"] is not None
        async with factory() as session:
            row = await session.get(HouseholdChoreRecord, trash)
        assert row is not None and row.done_by == "Kitchen"
        unticked = await api.post(url, json={"done": False}, headers=key)
        assert unticked.json()["done_at"] is None
        await api.post(url, json={"done": True}, headers=key)
        clock.advance(timedelta(hours=8))  # past local midnight
        assert (await api.get("/v1/household/display", params=day, headers=key)).json()[
            "chores"
        ] == []
        stale = await api.post(url, json={"done": False}, headers=key)
        assert stale.status_code == 404
    assert [c.text for c in await chores.board(other_id, LA)] == ["Not yours"]


class Texter:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, business_id: object, phone: str, text: str, *, key: str) -> None:
        self.sent.append((phone, text))


@pytest.mark.asyncio
async def test_screen_adds_and_deletes_only_its_own_todos_and_texts_once_an_hour(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from gvas.scheduling.household.reminders import HouseholdReminders

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 17, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    other_id, other_ids = await _household(factory, clock)
    chores = HouseholdChores(factory, clock=clock)
    texted = await chores.add(business_id, "Texted one", member_id=ids["Cam"])
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], "+19255550100", source="setup by Cameron")
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), chores, adds_per_hour=3, clock=clock
        )
    )
    key = {"Authorization": f"Bearer {issued.token}"}
    url = "/v1/household/display/chores"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        body = {"member_id": str(ids["Cam"]), "text": "Buy  milk"}
        assert (await api.post(url, json=body)).status_code == 401
        theirs = {"member_id": str(other_ids["Cam"]), "text": "Nope"}
        assert (await api.post(url, json=theirs, headers=key)).status_code == 422
        added = await api.post(url, json=body, headers=key)
        assert added.status_code == 201
        assert added.json()["text"] == "Buy milk" and added.json()["added_here"] is True
        emily = await api.post(
            url, json={"member_id": str(ids["Emily"]), "text": "Call Grandma",
                       "due_on": "2026-12-10"}, headers=key,
        )  # fmt: skip
        assert emily.status_code == 201 and emily.json()["due_on"] == "2026-12-10"
        far = {**body, "text": "Someday", "due_on": "2030-01-01"}
        assert (await api.post(url, json=far, headers=key)).status_code == 422
        board = (
            await api.get("/v1/household/display", params={"start": "2026-12-01",
                          "end": "2026-12-02"}, headers=key)
        ).json()["chores"]  # fmt: skip
        assert {c["text"]: c["added_here"] for c in board} == {
            "Texted one": False, "Buy milk": True, "Call Grandma": True,
        }  # fmt: skip
        assert {c["text"]: c["due_on"] for c in board}["Call Grandma"] == "2026-12-10"
        assert (await api.delete(f"{url}/{texted}", headers=key)).status_code == 404
        assert (await api.delete(f"{url}/{emily.json()['id']}", headers=key)).status_code == 204
        assert (await api.delete(f"{url}/{emily.json()['id']}", headers=key)).status_code == 404
        renamed = await api.patch(
            f"{url}/{texted}", json={"text": " Take out  trash "}, headers=key
        )
        assert renamed.status_code == 200 and renamed.json()["text"] == "Take out trash"
        long = {"text": "x" * 121}
        assert (await api.patch(f"{url}/{texted}", json=long, headers=key)).status_code == 422
        gone = await api.delete(f"{url}/{texted}", params={"edited": "true"}, headers=key)
        assert gone.status_code == 204
        again = await api.patch(f"{url}/{texted}", json={"text": "Back"}, headers=key)
        assert again.status_code == 404
        too_many = {**body, "text": "\n".join(f"Thing {n}" for n in range(21))}
        assert (await api.post(url, json=too_many, headers=key)).status_code == 422
        two = await api.post(url, json={**body, "text": "Eggs\n\n  Bread  rolls \n"}, headers=key)
        assert two.status_code == 201 and two.json()["text"] == "Eggs"
        assert (await api.post(url, json={**body, "text": "x"}, headers=key)).status_code == 429

    async with factory() as session:
        row = await session.get(HouseholdChoreRecord, UUID(emily.json()["id"]))
    assert row is not None and row.removed_by == "Kitchen" and row.added_by == "Kitchen"

    texter = Texter()
    assert await chores.send_notices(texter) == 1
    assert texter.sent == [
        (
            "+19255550100",
            "3 new on your sticky, added on the Kitchen:\n1. Buy milk\n2. Eggs\n3. Bread rolls",
        )
    ]
    clock.advance(timedelta(minutes=20))
    await chores.add(business_id, "Bread", member_id=ids["Cam"], added_by="Kitchen")
    assert await chores.send_notices(texter) == 0  # within the hour
    clock.advance(timedelta(minutes=41))
    assert await chores.send_notices(texter) == 1
    assert texter.sent[-1][1] == "1 new on your sticky, added on the Kitchen:\n1. Bread"
    # Emily has no recorded yes: never texted.
    await chores.add(business_id, "Fold laundry", member_id=ids["Emily"], added_by="Kitchen")
    assert await chores.send_notices(texter) == 0
    assert all(phone == "+19255550100" for phone, _ in texter.sent)
    assert other_id != business_id


@pytest.mark.asyncio
async def test_a_pet_gets_no_todos_and_family_does(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from types import SimpleNamespace
    from typing import Any

    from gvas.composition.household_tools import AddChore, AddChoreRule
    from gvas.domain.owner_assistant import OwnerChangeRefusedError
    from gvas.scheduling.household.reminders import HouseholdReminders
    from gvas.scheduling.household.routines import HouseholdChoreRules

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 17, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    family = await HouseholdCalendar(factory, clock=clock).add_member(
        business_id, name="Family", time_zone="America/Los_Angeles", is_group=True
    )
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.set_does_chores(business_id, ids["Murphy"], on=False)
    chores = HouseholdChores(factory, clock=clock)
    with pytest.raises(ValueError, match="not a pet"):
        await chores.add(business_id, "Treat", member_id=ids["Murphy"])
    await chores.add(business_id, "RSVP to Dana", member_id=family)
    [view] = [m for m in (await HouseholdCalendar(factory, clock=clock).members(business_id))
              if m.name == "Murphy"]  # fmt: skip
    assert not view.does_chores

    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = AddChore(reminders, chores)
    with pytest.raises(OwnerChangeRefusedError, match="Murphy can't have to-dos"):
        await tool.prepare(business, {"what": "Feed Murphy", "about": "Murphy"})
    plan = await tool.prepare(business, {"what": "Feed Murphy", "about": "Family"})
    assert plan.arguments["member"] == str(family)
    rules = AddChoreRule(reminders, HouseholdChoreRules(factory, clock=clock))
    with pytest.raises(OwnerChangeRefusedError, match="Murphy can't have chores"):
        await rules.prepare(
            business, {"what": "Walk", "days": ["Monday"], "kind": "turns",
                       "people": ["Cam", "Murphy"]},
        )  # fmt: skip


def test_sticky_notice_puts_each_item_on_its_own_line() -> None:
    five = ["Unpack Christmas", "Bedding laundry", "Hang picture frames in hallway",
            "Print photos for hallway", "Film Rey's video"]  # fmt: skip
    assert sticky_notice(five, "Counter iPad") == (
        "5 new on your sticky, added on the Counter iPad:\n1. Unpack Christmas\n"
        "2. Bedding laundry\n3. Hang picture frames in hallway\n4. Print photos for hallway\n"
        "5. Film Rey's video"
    )
    assert sticky_notice(["Take donations to bin", "Pay gardener"], None) == (
        "2 new on your sticky:\n1. Take donations to bin\n2. Pay gardener"
    )
    snug = ["a" * 100, "b" * 100, "c" * 60]
    assert sticky_notice(snug, None).endswith("3. " + "c" * 60)
    many = sticky_notice([f"Item number {n} " + "x" * 40 for n in range(12)], "Kitchen")
    assert len(many) <= 300 and many.endswith("more") and "\n1. Item number 0" in many
