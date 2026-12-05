from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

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
    parse_forecast,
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
    assert {h.at.date() for h in first.hours} == {today + timedelta(days=d) for d in range(3)}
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
            weather=weather, clock=clock,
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
    assert len(read["next_hours"]) == 12 and len(read["days"]) == 7


@pytest.mark.asyncio
async def test_a_new_home_is_fetched_at_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    household = await seed_business(factory, "home")
    fetch = Forecasts(clock)
    weather = HouseholdWeather(factory, fetch, clock=clock)
    await weather.set_place(household, CONCORD)
    assert await weather.now(household, LA) is not None
    elsewhere = HomePlace("Walnut Creek, California", 37.9, -122.06)
    await HouseholdWeather(factory, None).set_place(household, elsewhere)
    assert await weather.now(household, LA) is not None
    assert [place for place, _ in fetch.calls] == [CONCORD, elsewhere]


def test_unix_hours_stay_exact_across_daylight_saving() -> None:
    zone = ZoneInfo(LA)
    # 2026-11-01 01:00 happens twice in Los Angeles; Unix seconds keep both hours apart.
    start = int(datetime(2026, 11, 1, 7, tzinfo=UTC).timestamp())
    hours = [start + 3600 * i for i in range(4)]
    body = forecast(date(2026, 11, 1))
    body["hourly"] = {"time": hours, "temperature_2m": [50.0] * 4,
                      "precipitation_probability": [0] * 4, "weather_code": [0] * 4}  # fmt: skip
    # Daily times use the response's one offset (PDT here), even past the change.
    body["utc_offset_seconds"] = -7 * 3600
    body["daily"]["time"] = [
        int(datetime(2026, 11, 1, 7, tzinfo=UTC).timestamp()) + 86400 * d for d in range(10)
    ]
    parsed = parse_forecast(body, "home", zone, datetime(2026, 11, 1, 8, tzinfo=UTC))
    assert [h.at.astimezone(UTC).hour for h in parsed.hours] == [7, 8, 9, 10]
    assert [h.at.strftime("%H %Z") for h in parsed.hours] == [
        "00 PDT",
        "01 PDT",
        "01 PST",
        "02 PST",
    ]
    assert [d.day for d in parsed.days[:3]] == [date(2026, 11, d) for d in (1, 2, 3)]


def test_days_carry_sunrise_and_sunset_when_given() -> None:
    zone = ZoneInfo(LA)
    body = forecast(date(2026, 12, 5))
    days = body["daily"]["time"]
    body["daily"]["sunrise"] = [f"{d}T07:11" for d in days]
    body["daily"]["sunset"] = [f"{d}T16:51" for d in days[:-1]]
    parsed = parse_forecast(body, CONCORD.name, zone, datetime(2026, 12, 5, 18, tzinfo=UTC))
    first = parsed.days[0]
    assert first.sunrise == datetime.fromisoformat(f"{days[0]}T07:11").replace(tzinfo=zone)
    assert first.sunset is not None and first.sunset.hour == 16
    assert parsed.days[-1].sunset is None
    plain = parse_forecast(forecast(date(2026, 12, 5)), CONCORD.name, zone,
                           datetime(2026, 12, 5, 18, tzinfo=UTC))  # fmt: skip
    assert plain.days[0].sunrise is None
