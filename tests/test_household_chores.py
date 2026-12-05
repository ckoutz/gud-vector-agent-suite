from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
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
