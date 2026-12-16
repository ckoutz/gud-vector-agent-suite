"""A pilot family's Emily gets her own Oma calendar like anyone else; in
Cameron's household Oma still never writes to Emily's calendar."""

from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import mom_bot_change_tools
from gvas.composition.pilot import oma_words
from gvas.interfaces.http.household import create_household_display_router
from gvas.pilot.calendar import PilotEventWriter
from gvas.pilot.families import PilotFamilies
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import HouseholdDisplayEvents
from gvas.scheduling.household.reminders import (
    EVERYONE,
    HouseholdReminders,
    may_write_calendar,
)
from scheduling_fixtures import Clock, seed_business
from test_mom_bot import FakeEvents

ZONE = "America/Los_Angeles"
LA = ZoneInfo(ZONE)
WEEK = {"start": "2026-11-29", "end": "2026-12-06"}
SOCCER = {"title": "Soccer", "start": "2026-12-05T09:00", "about": "Emily"}


def test_the_rule_is_lifted_only_when_asked() -> None:
    assert may_write_calendar("Emily") is False
    assert may_write_calendar(" emily ") is False
    assert may_write_calendar("Cam") is True
    assert may_write_calendar("Emily", everyone=True) is True


@pytest.mark.asyncio
async def test_a_pilot_familys_emily_gets_her_own_calendar(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    families = PilotFamilies(factory, clock=clock)
    invite = await families.invite("Lee family")
    family = invite.business_id
    emily = await HouseholdCalendar(factory, clock=clock).add_member(
        family, name="Emily", time_zone=ZONE
    )
    await families.open_calendars(family)
    await HouseholdReminders(factory, clock=clock).set_text_events(family, emily, on=True)
    writer = PilotEventWriter(factory, clock=clock)
    display = HouseholdDisplayEvents(factory, writer, clock=clock, writes_all=True)
    tools = {
        tool.spec.name: tool
        for tool in oma_words(True).changes(
            mom_bot_change_tools(
                factory,
                events=writer,
                display_events=display,
                editable=frozenset({EVERYONE}),
                writes_all=True,
                now=clock,
            )  # fmt: skip
        )
    }
    add = tools["change_add_event"]
    business: Any = SimpleNamespace(business_id=family, timezone=ZONE)
    plan = await add.prepare(business, SOCCER)
    assert plan.summary.startswith('Add "Soccer" to Emily\'s calendar')
    await add.apply(business, plan.arguments)
    view = await HouseholdCalendar(factory, clock=clock).view(
        family, date(2026, 12, 5), date(2026, 12, 6)
    )
    assert [(e.title, e.member_id) for e in view.events] == [("Soccer", emily)]

    app = FastAPI()
    app.include_router(
        create_household_display_router(
            HouseholdDisplayLinks(factory, clock=clock),
            HouseholdCalendar(factory, clock=clock),
            HouseholdChores(factory, clock=clock),
            display_events=display,
            editable_members=frozenset({EVERYONE}),
            writes_all=True,
            clock=clock,
        )
    )
    token = (await HouseholdDisplayLinks(factory, clock=clock).issue(family, "iPad")).token
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        made = await api.post(
            "/v1/household/display/events", headers=headers,
            json={"title": "Piano", "day": "2026-12-03", "time": "16:00",
                  "member_id": str(emily)},
        )  # fmt: skip
        assert made.status_code == 201 and made.json()["calendar"] == "Emily's calendar"
        shown = (await api.get("/v1/household/display", params=WEEK, headers=headers)).json()
    [her] = [m for m in shown["members"] if m["name"] == "Emily"]
    assert her["own_calendar"] is True
    assert {e["title"]: e["editable"] for e in shown["events"]} == {"Soccer": True, "Piano": True}


@pytest.mark.asyncio
async def test_the_household_never_writes_to_emilys_calendar(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    home = await seed_business(factory, "home")
    calendar = HouseholdCalendar(factory, clock=clock)
    emily = await calendar.add_member(home, name="Emily", time_zone=ZONE)
    await calendar.add_member(home, name="Cam", time_zone=ZONE)
    await calendar.add_member(home, name="Family", time_zone=ZONE, is_group=True)
    reminders = HouseholdReminders(factory, clock=clock)
    # Even with Emily's events switched on in her settings.
    await reminders.set_text_events(home, emily, on=True)
    assert await reminders.event_calendar(home, "Emily") == (
        None, "the Family calendar (Emily's isn't connected yet)"
    )  # fmt: skip

    # Even if the household's screen were set to edit everyone's calendars.
    events = FakeEvents()
    tools = {
        tool.spec.name: tool
        for tool in mom_bot_change_tools(
            factory, events=events, editable=frozenset({EVERYONE}), now=clock
        )  # fmt: skip
    }
    business: Any = SimpleNamespace(business_id=home, timezone=ZONE)
    plan = await tools["change_add_event"].prepare(business, SOCCER)
    assert "the Family calendar (Emily's isn't connected yet)" in plan.summary
    await tools["change_add_event"].apply(business, plan.arguments)
    assert events.added[-1]["member_id"] is None
    display = HouseholdDisplayEvents(factory, events, clock=clock)  # type: ignore[arg-type]
    assert await display._calendar(home, emily) == (
        None, "the Family calendar (Emily's isn't connected yet)"
    )  # fmt: skip
