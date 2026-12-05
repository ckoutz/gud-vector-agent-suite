from datetime import date, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import MomBotReadTools
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.weather import (
    HomePlace,
    HouseholdWeather,
    WeatherUnavailableError,
    condition,
)
from scheduling_fixtures import START, Clock, seed_business

CONCORD = HomePlace("Concord, California", 37.97798, -122.03107)
LA = "America/Los_Angeles"


def forecast(day: date) -> dict[str, Any]:
    hours = [f"{day + timedelta(days=d)}T{h:02d}:00" for d in (-1, 0, 1, 2) for h in range(24)]
    days = [str(day + timedelta(days=d)) for d in range(-1, 9)]
    return {
        "current": {"temperature_2m": 51.4, "weather_code": 2, "is_day": 1},
        "hourly": {"time": hours, "temperature_2m": [50.0] * len(hours),
                   "precipitation_probability": [30] * len(hours),
                   "weather_code": [61] * len(hours)},
        "daily": {"time": days, "weather_code": [3] * len(days),
                  "temperature_2m_max": [58.6] * len(days),
                  "temperature_2m_min": [41.2] * len(days),
                  "precipitation_probability_max": [40] * len(days)},
    }  # fmt: skip


class Forecasts:
    def __init__(self, clock: Clock) -> None:
        self.calls: list[tuple[HomePlace, str]] = []
        self.fail = False
        self._clock = clock

    async def __call__(self, place: HomePlace, time_zone: str) -> dict[str, Any]:
        self.calls.append((place, time_zone))
        if self.fail:
            raise WeatherUnavailableError("down")
        return forecast(self._clock().date())


def test_codes_read_as_words_and_icons() -> None:
    assert condition(0) == ("Clear", "clear")
    assert condition(63) == ("Rain", "rain")
    assert condition(12345) == ("Cloudy", "cloudy")


@pytest.mark.asyncio
async def test_weather_is_kept_30_minutes_and_survives_an_outage(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household = await seed_business(factory, "home")
    fetch = Forecasts(clock)
    weather = HouseholdWeather(factory, fetch, clock=clock)
    assert await weather.now(household, LA) is None and fetch.calls == []
    await weather.set_place(household, CONCORD)
    with pytest.raises(ValueError):
        await weather.set_place(household, HomePlace("Nowhere", 120, 0))

    first = await weather.now(household, LA)
    assert first is not None
    assert (first.place, first.temp, first.condition, first.icon) == (
        "Concord, California",
        51,
        "Partly cloudy",
        "partly",
    )
    assert fetch.calls == [(CONCORD, LA)]
    today = START.astimezone(first.hours[0].at.tzinfo).date()
    assert {h.at.date() for h in first.hours} == {today, today + timedelta(days=1)}
    assert (first.days[0].high, first.days[0].low, first.days[0].rain) == (59, 41, 40)

    clock.advance(timedelta(minutes=29))
    assert await weather.now(household, LA) is first and len(fetch.calls) == 1
    clock.advance(timedelta(minutes=2))
    fetch.fail = True
    assert await weather.now(household, LA) is first and len(fetch.calls) == 2
    clock.advance(timedelta(minutes=1))
    assert await weather.now(household, LA) is first and len(fetch.calls) == 2
    clock.advance(timedelta(hours=6))
    assert await weather.now(household, LA) is None and len(fetch.calls) == 3


@pytest.mark.asyncio
async def test_display_and_mom_bot_read_the_same_forecast(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household = await seed_business(factory, "home")
    await HouseholdCalendar(factory, clock=clock).add_member(household, name="Cam", time_zone=LA)
    fetch = Forecasts(clock)
    weather = HouseholdWeather(factory, fetch, clock=clock)
    await weather.set_place(household, CONCORD)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(household, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            weather=weather,
        )
    )  # fmt: skip
    day = START.date()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        for _ in range(2):
            answer = await api.get(
                "/v1/household/display",
                params={"start": str(day), "end": str(day + timedelta(days=1))},
                headers={"Authorization": f"Bearer {issued.token}"},
            )
            assert answer.status_code == 200
    body = answer.json()["weather"]
    assert (body["temp"], body["icon"], len(body["hours"])) == (51, "partly", 48)
    assert body["hours"][0]["rain"] == 30 and body["days"][0]["high"] == 59
    assert len(fetch.calls) == 1

    tools = MomBotReadTools(factory, now=clock, forecast=fetch)
    read = await tools.run(
        type("B", (), {"business_id": household})(),
        "weather",
        {},
    )
    assert read["now"] == {"temp_f": 51, "sky": "Partly cloudy"}
    assert 12 <= len(read["next_hours"]) <= 13 and len(read["days"]) == 7
