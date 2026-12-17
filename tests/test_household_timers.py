from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import StartTimer, StopTimer
from gvas.composition.pilot import _PilotWords
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.timers import HouseholdTimers
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
WEEK = {"start": "2026-12-01", "end": "2026-12-08"}
PATH = "/v1/household/display"


@pytest.mark.asyncio
async def test_screen_timers_count_down_on_every_screen_and_stop_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    other_id, _ = await _household(factory, Clock(start))
    now = [start]
    timers = HouseholdTimers(factory, clock=lambda: now[0])
    links = HouseholdDisplayLinks(factory, clock=Clock(start))
    kitchen, hall = (
        await links.issue(business_id, "Kitchen"),
        await links.issue(business_id, "Hall"),
    )
    theirs = await links.issue(other_id, "Theirs")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=Clock(start)),
            HouseholdChores(factory, clock=Clock(start)), timers=timers, clock=lambda: now[0],
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.post(PATH + "/timers", json={"seconds": 60})).status_code == 401
        pasta = await api.post(
            PATH + "/timers", json={"label": "  Pasta  ", "seconds": 540}, headers=key(kitchen)
        )
        assert pasta.status_code == 201 and pasta.headers["cache-control"] == "no-store"
        assert pasta.json()["label"] == "Pasta"
        oven = await api.post(PATH + "/timers", json={"seconds": 60}, headers=key(hall))
        assert oven.json()["label"] == "Timer"
        for bad in ({"seconds": 0}, {"seconds": 12 * 3600 + 1}, {"label": "x" * 61, "seconds": 5}):
            assert (
                await api.post(PATH + "/timers", json=bad, headers=key(hall))
            ).status_code == 422

        view = await api.get(PATH, params=WEEK, headers=key(hall))
        assert [t["label"] for t in view.json()["timers"]] == ["Timer", "Pasta"]
        assert view.json()["timers"][1]["ends_at"] == pasta.json()["ends_at"]
        assert (await api.get(PATH, params=WEEK, headers=key(theirs))).json()["timers"] == []

        # Another household can't stop it; stopping twice is fine.
        stop = PATH + f"/timers/{pasta.json()['id']}"
        assert (await api.delete(stop, headers=key(theirs))).status_code == 204
        assert len((await api.get(PATH, params=WEEK, headers=key(hall))).json()["timers"]) == 2
        assert (await api.delete(stop, headers=key(kitchen))).status_code == 204
        assert (await api.delete(stop, headers=key(kitchen))).status_code == 204

        # A finished timer keeps ringing until stopped, then drops off after 30 minutes.
        now[0] = start + timedelta(minutes=20)
        left = (await api.get(PATH, params=WEEK, headers=key(kitchen))).json()["timers"]
        assert [t["label"] for t in left] == ["Timer"]
        now[0] = start + timedelta(minutes=32)
        assert (await api.get(PATH, params=WEEK, headers=key(kitchen))).json()["timers"] == []

        for _ in range(8):
            await api.post(PATH + "/timers", json={"seconds": 60}, headers=key(kitchen))
        ninth = await api.post(PATH + "/timers", json={"seconds": 60}, headers=key(kitchen))
        assert ninth.status_code == 422 and "8 timers" in ninth.json()["detail"]


@pytest.mark.asyncio
async def test_oma_starts_and_stops_timers_by_text_after_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 17, 30, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    reminders = HouseholdReminders(factory, clock=Clock(start))
    timers = HouseholdTimers(factory, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    begin, end = StartTimer(reminders, timers), StopTimer(reminders, timers)

    for bad in ({"minutes": 0}, {"minutes": 721}, {"minutes": "soon"}):
        with pytest.raises(OwnerChangeRefusedError, match="how long"):
            await begin.prepare(business, {"label": "Pasta", **bad})
    plan = await begin.prepare(business, {"label": "Pasta", "minutes": 9.5})
    assert plan.summary == 'Start a 9 minutes 30 seconds "Pasta" timer on the counter screen?'
    assert await timers.running(business_id) == []  # nothing until YES
    said = await begin.apply(business, plan.arguments)
    assert said == '"Pasta" timer started; it rings on the counter screen at 5:39 PM.'
    hour = await begin.prepare(business, {"label": "Roast", "minutes": 90})
    assert hour.summary.startswith("Start a 1 hour 30 minutes")
    await begin.apply(business, hour.arguments)

    with pytest.raises(OwnerChangeRefusedError, match="No timer"):
        await end.prepare(business, {"label": "eggs"})
    stop = await end.prepare(business, {"label": "pasta"})
    assert stop.summary == 'Stop the "Pasta" timer?'
    assert await end.apply(business, stop.arguments) == 'Stopped the "Pasta" timer.'
    assert [t.label for t in await timers.running(business_id)] == ["Roast"]
    every = await end.prepare(business, {})
    assert every.summary == 'Stop the "Roast" timer?'


@pytest.mark.asyncio
async def test_timers_start_and_stop_at_once_with_undo_but_a_pilot_family_says_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 17, 30, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    timers = HouseholdTimers(factory, clock=clock)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    begin, end = StartTimer(reminders, timers), StopTimer(reminders, timers)
    assert await begin.instant(business) is True
    assert await end.instant(business) is True

    plan = await begin.prepare(business, {"label": "Pasta", "minutes": 9})
    said, made = await begin.apply_now(business, plan.arguments)
    assert said == '"Pasta" timer started; it rings on the counter screen at 5:39 PM.'
    assert await begin.undo(business, made) == 'Stopped the "Pasta" timer.'
    assert await timers.running(business_id) == []
    assert await begin.undo(business, made) == '"Pasta" had stopped already.'

    await begin.apply_now(business, plan.arguments)
    clock.advance(timedelta(minutes=5))
    stop = await end.prepare(business, {"label": "pasta"})
    said, made = await end.apply_now(business, stop.arguments)
    assert said == 'Stopped the "Pasta" timer.'
    assert await timers.running(business_id) == []
    assert await end.undo(business, made) == 'Started "Pasta" (4 minutes left) again.'
    [again] = await timers.running(business_id)
    assert (again.label, again.ends_at) == ("Pasta", datetime(2026, 12, 1, 17, 39, tzinfo=LA))
    assert await end.apply_now(business, stop.arguments) == (
        "Those timers had already stopped.",
        [],
    )

    # Stopped at once, so a name stops that timer only, or asks which.
    await timers.stop(business_id, again.id)
    for label in ("Pasta", "Pasta sauce", "Pasta water"):
        await begin.apply_now(business, {"label": label, "seconds": 600})
    stop = await end.prepare(business, {"label": "pasta"})
    assert stop.summary == 'Stop the "Pasta" timer?'
    await end.apply_now(business, stop.arguments)
    with pytest.raises(OwnerChangeRefusedError, match="Which one: Pasta sauce or Pasta water"):
        await end.prepare(business, {"label": "pasta"})
    pilot = StopTimer(reminders, timers, narrow=False)
    listed = await pilot.prepare(business, {"label": "pasta"})
    assert listed.summary == 'Stop the "Pasta sauce", "Pasta water" timers?'
    assert (await end.prepare(business, {})).summary == listed.summary

    for tool in (begin, end):
        assert await _PilotWords(tool).instant(business) is False
    await reminders.set_ask_yes(business_id, on=True)
    assert await begin.instant(business) is False
