from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import HouseholdDisplayEvents
from gvas.scheduling.household.records import HouseholdDisplayEventRecord
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


class Writer:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []
        self.deleted: list[tuple[UUID, UUID | None]] = []

    async def add(self, business_id: UUID, **event: Any) -> None:
        self.added.append(event)

    async def delete(self, business_id: UUID, *, event_id: UUID, member_id: UUID | None) -> None:
        self.deleted.append((event_id, member_id))


@pytest.mark.asyncio
async def test_screen_adds_events_and_undoes_only_its_own_within_five_minutes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    _, other_ids = await _household(factory, clock)
    await HouseholdReminders(factory, clock=clock).set_text_events(
        business_id, ids["Emily"], on=False
    )
    writer = Writer()
    events = HouseholdDisplayEvents(factory, writer, clock=clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            display_events=events, events_per_hour=3,
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    url = "/v1/household/display/events"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        dentist = {"title": "Dentist", "day": "2026-12-08", "time": "14:00",
                   "member_id": str(ids["Cam"])}  # fmt: skip
        assert (await api.post(url, json=dentist)).status_code == 401
        made = await api.post(url, json=dentist, headers=key)
        assert made.status_code == 201
        body = made.json()
        assert (body["calendar"], body["when"]) == ("Cam's calendar", "Tue Dec 8, 2:00 PM")
        [added] = writer.added
        assert added["member_id"] == ids["Cam"]
        assert added["start"] == datetime(2026, 12, 8, 14, tzinfo=LA)
        assert added["end"] == datetime(2026, 12, 8, 15, tzinfo=LA)

        party = await api.post(
            url, json={"title": "Party", "day": "2026-12-19", "member_id": str(ids["Emily"])},
            headers=key,
        )  # fmt: skip
        assert party.json()["calendar"] == "the Family calendar (Emily's isn't connected yet)"
        assert writer.added[-1]["member_id"] is None

        shown = await api.get(
            "/v1/household/display", params={"start": "2026-12-05", "end": "2026-12-06"},
            headers=key,
        )  # fmt: skip
        own = {m["name"]: m["own_calendar"] for m in shown.json()["members"]}
        assert (own["Cam"], own["Emily"]) == (True, False)
        assert (writer.added[-1]["start"], writer.added[-1]["end"]) == (
            date(2026, 12, 19), date(2026, 12, 20),
        )  # fmt: skip
        theirs = {**dentist, "member_id": str(other_ids["Cam"])}
        assert (await api.post(url, json=theirs, headers=key)).status_code == 422
        assert (await api.post(url, json=dentist, headers=key)).status_code == 429

        undo = f"{url}/{body['id']}/undo"
        assert (await api.post(f"{url}/{uuid4()}/undo", headers=key)).status_code == 404
        assert (await api.post(undo, headers=key)).status_code == 204
        assert writer.deleted == [(UUID(body["id"]), ids["Cam"])]
        assert (await api.post(undo, headers=key)).status_code == 404

        clock.advance(timedelta(minutes=6))
        late = f"{url}/{party.json()['id']}/undo"
        assert (await api.post(late, headers=key)).status_code == 404
    assert len(writer.deleted) == 1
    async with factory() as session:
        row = await session.get(HouseholdDisplayEventRecord, UUID(body["id"]))
    assert row is not None and row.created_by == "Kitchen" and row.undone_at is not None
    assert row.starts == "2026-12-08T14:00"
    with pytest.raises(Exception, match="short name"):
        await events.add(business_id, title=" ", day=date(2026, 12, 8), at=time(9),
                         minutes=60, member_id=None, by="Kitchen")  # fmt: skip
