"""Pilot families kept apart: one family's screen key and one family's Oma
never see, tick or remove another family's members, events, to-dos, chore
rules, reminders, shopping or timers."""

import json
from datetime import date, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import READ_TOOLS, MomBotReadTools
from gvas.domain.identifiers import BusinessId
from gvas.domain.repositories import BusinessRecord
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.core.records import SchedulingExternalLinkRecord
from gvas.scheduling.core.sync import ExternalEvent
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.routines import HouseholdChoreRules
from gvas.scheduling.household.timers import HouseholdTimers
from scheduling_fixtures import START, Clock, seed_business
from test_household_calendar import FakeEvents, Unused

ZONE = "America/Los_Angeles"
WEEK = {"start": "2026-10-25", "end": "2026-11-01"}


async def family(
    factory: async_sessionmaker[AsyncSession], clock: Clock, word: str
) -> dict[str, UUID]:
    """A family whose every name and line carries ``word``."""

    household = await seed_business(factory, f"{word}-family")
    calendar = HouseholdCalendar(factory, clock=clock)
    person = await calendar.add_member(household, name=f"{word}mom", time_zone=ZONE)
    group = await calendar.add_member(household, name="Family", time_zone=ZONE, is_group=True)
    async with factory() as session, session.begin():
        session.add(
            SchedulingExternalLinkRecord(
                id=person, business_id=household, resource_id=person, provider="google",
                read_busy=False, write_events=False, read_events=True,
                read_calendar_id=f"{word}-calendar", credentials_ref=f"{word}-google",
                status="active", created_at=clock(),
            )
        )  # fmt: skip
    chore = await HouseholdChores(factory, clock=clock).add(
        household, f"{word} feed the fish", member_id=person
    )
    [line] = await HouseholdGroceries(factory, clock=clock).add(household, [f"{word} milk"], by="x")
    await HouseholdReminders(factory, clock=clock).add(
        household, title=f"{word} dentist", due_at=START + timedelta(days=1),
        member_id=person, zone=ZoneInfo(ZONE),
    )  # fmt: skip
    await HouseholdChoreRules(factory, clock=clock).add(
        household, f"{word} trash", kind="fixed", people=[person], weekdays=0b1111111
    )
    await HouseholdTimers(factory, clock=clock).start(household, f"{word} pasta", 540, by="x")
    return {"household": household, "person": person, "group": group, "chore": chore,
            "grocery": line.id}  # fmt: skip


async def two_families(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> tuple[dict[str, UUID], dict[str, UUID]]:
    alpha, bravo = await family(factory, clock, "alpha"), await family(factory, clock, "bravo")
    google = FakeEvents()
    tuesday = date(2026, 10, 27)
    google.by_calendar = {
        f"{word}-calendar": [
            ExternalEvent(f"{word}-1", f"{word} soccer", True, tuesday, tuesday + timedelta(1))
        ]
        for word in ("alpha", "bravo")
    }
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    return alpha, bravo


def screen_api(factory: async_sessionmaker[AsyncSession], clock: Clock) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            HouseholdDisplayLinks(factory, clock=clock),
            HouseholdCalendar(factory, clock=clock),
            HouseholdChores(factory, clock=clock),
            routines=HouseholdChoreRules(factory, clock=clock),
            timers=HouseholdTimers(factory, clock=clock),
            groceries=HouseholdGroceries(factory, clock=clock),
            reminders=HouseholdReminders(factory, clock=clock),
            clock=clock,
        )
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api")


def said(value: Any) -> str:
    return json.dumps(value, default=str).casefold()


@pytest.mark.asyncio
async def test_each_familys_screen_shows_only_its_own_family(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    alpha, bravo = await two_families(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    keys = {
        "alpha": (await links.issue(alpha["household"], "alpha iPad")).token,
        "bravo": (await links.issue(bravo["household"], "bravo iPad")).token,
    }
    async with screen_api(factory, clock) as api:
        for word, other in (("alpha", "bravo"), ("bravo", "alpha")):
            seen = await api.get(
                "/v1/household/display", params=WEEK,
                headers={"Authorization": f"Bearer {keys[word]}"},
            )  # fmt: skip
            assert seen.status_code == 200
            text = seen.text.casefold()
            for mine in ("mom", "soccer", "feed the fish", "milk", "trash", "pasta"):
                assert f"{word}{' ' if mine != 'mom' else ''}{mine}" in text
            assert other not in text


@pytest.mark.asyncio
async def test_a_familys_screen_cannot_tick_another_familys_lines(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    alpha, bravo = await two_families(factory, clock)
    key = (await HouseholdDisplayLinks(factory, clock=clock).issue(alpha["household"], "a")).token
    as_alpha = {"Authorization": f"Bearer {key}"}
    async with screen_api(factory, clock) as api:
        chore = await api.post(
            f"/v1/household/display/chores/{bravo['chore']}", json={"done": True}, headers=as_alpha
        )
        line = await api.post(
            f"/v1/household/display/groceries/{bravo['grocery']}", json={"done": True},
            headers=as_alpha,
        )  # fmt: skip
        assert chore.status_code == line.status_code == 404
    board = await HouseholdChores(factory, clock=clock).board(bravo["household"], ZoneInfo(ZONE))
    assert [c.done_at for c in board if c.id == bravo["chore"]] == [None]
    items = await HouseholdGroceries(factory, clock=clock).items(bravo["household"])
    assert [g.done_at for g in items] == [None]
    assert not await HouseholdChores(factory, clock=clock).remove(
        alpha["household"], bravo["chore"]
    )
    assert await HouseholdGroceries(factory, clock=clock).tick(
        alpha["household"], bravo["grocery"], done=True
    ) is None  # fmt: skip


@pytest.mark.asyncio
async def test_each_familys_oma_reads_only_its_own_family(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    alpha, bravo = await two_families(factory, clock)
    oma = MomBotReadTools(factory, now=clock)
    args: dict[str, dict[str, Any]] = {
        "calendar": {"start_day": "2026-10-25", "days": 14},
        "logs": {"search": ""},
    }
    for word, other, ids in (("alpha", "bravo", alpha), ("bravo", "alpha", bravo)):
        business = BusinessRecord(
            business_id=BusinessId(ids["household"]), slug=f"{word}-family", name=word
        )
        everything = ""
        for tool in READ_TOOLS:
            if tool.name in {"weather", "house", "house_pros"}:
                continue
            everything += said(await oma.run(business, tool.name, args.get(tool.name, {})))
        for mine in ("mom", " soccer", " feed the fish", " milk", " dentist", " trash"):
            assert f"{word}{mine}" in everything
        assert other not in everything
