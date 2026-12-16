from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import SetFlight
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.flights import FlightUnavailableError, HouseholdFlights
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
WEEK = {"start": "2026-12-01", "end": "2026-12-08"}
PATH = "/v1/household/display"
# OpenSky state vector: icao24, callsign, country, time_position, last_contact, lon, lat,
# baro_altitude m, on_ground, velocity m/s, true_track, vertical_rate, sensors, geo_altitude m.
UP = ["a77ec5", "EJA917  ", "United States", 1796600000, 1796600000,
      -104.67, 39.86, 12496.8, False, 246.73, 87.13, 0, None, 12573.0]  # fmt: skip
OTHER = ["abc123", "UAL1    ", "United States", 0, 0, 0, 0, 1000, False, 100, 10, 0, None, 1000]


class Sky:
    def __init__(self) -> None:
        self.calls: list[str | None] = []
        self.down = False
        self.rows = [OTHER, UP]

    async def __call__(self, icao24: str | None, sign: str = "") -> list[list[Any]]:
        self.calls.append(icao24)
        if self.down:
            raise FlightUnavailableError("timeout")
        return [r for r in self.rows if icao24 is None or r[0] == icao24]


@pytest.mark.asyncio
async def test_flight_typed_on_the_screen_is_tracked_cheaply_and_drops_off_tomorrow(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 9, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    other_id, _ = await _household(factory, Clock(start))
    now = [start]
    sky = Sky()
    flights = HouseholdFlights(factory, sky, clock=lambda: now[0])
    links = HouseholdDisplayLinks(factory, clock=Clock(start))
    kitchen, theirs = await links.issue(business_id, "Kitchen"), await links.issue(other_id, "X")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=Clock(start)),
            HouseholdChores(factory, clock=Clock(start)), flights=flights, clock=lambda: now[0],
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.put(PATH + "/flight", json={"flight": "EJA917"})).status_code == 401
        empty = await api.get(PATH + "/flight", headers=key(kitchen))
        assert empty.json()["flight"] is None and sky.calls == []  # no flight, no lookups
        for bad in ("hello", "EJA", "12345"):
            put = await api.put(PATH + "/flight", json={"flight": bad}, headers=key(kitchen))
            assert put.status_code == 422
        put = await api.put(PATH + "/flight", json={"flight": "eja 917"}, headers=key(kitchen))
        assert put.json() == {"callsign": "EJA917", "day": "2026-12-01"}
        assert (await api.get(PATH, params=WEEK, headers=key(kitchen))).json()["flight"] == {
            "callsign": "EJA917", "day": "2026-12-01",
        }  # fmt: skip
        assert (await api.get(PATH, params=WEEK, headers=key(theirs))).json()["flight"] is None

        live = (await api.get(PATH + "/flight", headers=key(kitchen))).json()
        assert live["found"] and live["airborne"]
        assert (live["altitude_ft"], live["speed_kt"], live["heading"]) == (41250, 480, 87)
        assert (live["latitude"], live["longitude"]) == (39.86, -104.67)
        assert sky.calls == [None]  # the whole sky once, to learn the plane's hex
        await api.get(PATH + "/flight", headers=key(kitchen))
        assert sky.calls == [None]  # kept 3 minutes
        now[0] += timedelta(minutes=4)
        sky.rows = [UP[:8] + [True, 5.0] + UP[10:]]
        landed = (await api.get(PATH + "/flight", headers=key(kitchen))).json()
        assert landed["found"] and not landed["airborne"] and sky.calls == [None, "a77ec5"]
        now[0] += timedelta(minutes=4)
        sky.down = True  # OpenSky down: the last answer stands
        stale = (await api.get(PATH + "/flight", headers=key(kitchen))).json()
        assert stale["found"] and stale["reachable"] is False

        now[0] = start + timedelta(days=1)
        assert (await api.get(PATH + "/flight", headers=key(kitchen))).json()["flight"] is None
        assert (await api.get(PATH, params=WEEK, headers=key(kitchen))).json()["flight"] is None

        now[0] = start + timedelta(days=1, hours=1)
        sky.down, sky.rows = False, [OTHER]
        await api.put(PATH + "/flight", json={"flight": "EJA917"}, headers=key(kitchen))
        assert not (await api.get(PATH + "/flight", headers=key(kitchen))).json()["found"]
        calls = len(sky.calls)
        now[0] += timedelta(minutes=5)  # not seen yet: the whole sky only every 15 minutes
        assert not (await api.get(PATH + "/flight", headers=key(kitchen))).json()["found"]
        assert len(sky.calls) == calls
        assert (await api.delete(PATH + "/flight", headers=key(kitchen))).status_code == 204
        assert (await api.get(PATH + "/flight", headers=key(kitchen))).json()["flight"] is None


@pytest.mark.asyncio
async def test_oma_sets_cams_flight_by_text_after_yes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 23, 30, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    flights = HouseholdFlights(factory, None, clock=Clock(start))
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = SetFlight(HouseholdReminders(factory, clock=Clock(start)), flights, Clock(start))

    with pytest.raises(OwnerChangeRefusedError, match="flight number"):
        await tool.prepare(business, {"flight": "tomorrow"})
    plan = await tool.prepare(business, {"flight": "eja917"})
    assert plan.summary == "Show flight EJA917 as Alex's flight today on the counter screen?"
    assert await flights.today(business_id, start.date()) is None  # nothing until YES
    said = await tool.apply(business, plan.arguments)
    assert said == "EJA917 is on the counter screen as Alex's flight today; tap the plane."
    flight = await flights.today(business_id, start.date())  # LA's day, not UTC's
    assert flight is not None and flight.callsign == "EJA917"

    late = SetFlight(
        HouseholdReminders(factory, clock=Clock(start)), flights, Clock(start + timedelta(hours=1))
    )
    with pytest.raises(OwnerChangeRefusedError, match="yesterday"):
        await late.apply(business, plan.arguments)  # a YES after midnight doesn't move it a day


@pytest.mark.asyncio
async def test_plane_on_another_callsign_and_a_spent_day_stop_lookups(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 9, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    now = [start]
    sky = Sky()
    flights = HouseholdFlights(factory, sky, clock=lambda: now[0])
    await flights.set(business_id, "EJA917", start.date(), by="Screen")
    flight, seen = await flights.live(business_id, start.date())
    assert seen is not None and flight is not None and flight.icao24 == "a77ec5"

    now[0] += timedelta(minutes=4)
    sky.rows = [["a77ec5", None, *UP[2:]]]  # no callsign this time: still Cam's plane
    flight, seen = await flights.live(business_id, start.date())
    assert seen is not None and flight is not None and flight.icao24 == "a77ec5"

    now[0] += timedelta(minutes=4)
    sky.down, calls = True, len(sky.calls)
    await flights.live(business_id, start.date())
    now[0] += timedelta(minutes=1)
    flight, seen = await flights.live(business_id, start.date())
    assert seen is not None and len(sky.calls) == calls + 1  # an outage waits out the 3 minutes
    sky.down = False

    now[0] += timedelta(minutes=4)
    sky.rows = [["a77ec5", "EJA402  ", *UP[2:]]]  # the same plane, flying someone else
    flight, seen = await flights.live(business_id, start.date())
    assert seen is None and flight is not None and flight.icao24 is None
    assert (await flights.today(business_id, start.date())).icao24 is None  # type: ignore[union-attr]

    sky.rows = [UP]
    for _ in range(
        100
    ):  # a screen left open until the UTC day ends stays inside OpenSky's free credits
        now[0] += timedelta(minutes=4)
        await flights.live(business_id, start.date())
    assert len(sky.calls) * 4 <= 380


@pytest.mark.asyncio
async def test_free_adsb_feeds_answer_in_opensky_rows_and_fall_back_in_order() -> None:
    import httpx

    from gvas.infrastructure.adsb import first_answer, readsb
    from gvas.scheduling.household.flights import callsign, position

    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.host == "down.test":
            return httpx.Response(503)
        plane = {"hex": "AB9792", "flight": "EJA846  ", "alt_baro": 45000,
                 "alt_geom": 45500, "gs": 500.8, "track": 136.6, "lat": 33.26,
                 "lon": -102.45, "seen_pos": 0.2}  # fmt: skip
        landed = {"hex": "a3772d", "flight": "EJA322 ", "alt_baro": "ground", "gs": 4,
                  "lat": 33.6, "lon": -78.9}  # fmt: skip
        return httpx.Response(200, json={"now": 1_796_500_000_000, "ac": [plane, landed]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        fetch = first_answer(
            readsb(client, "https://down.test/hex/{}", "https://down.test/callsign/{}"),
            readsb(client, "https://up.test/hex/{}", "https://up.test/callsign/{}"),
        )
        rows = await fetch(None, "EJA846")
        assert asked == ["https://down.test/callsign/EJA846", "https://up.test/callsign/EJA846"]
        up, down = position(rows[0]), position(rows[1])
        assert rows[0][0] == "ab9792" and rows[0][1].strip() == "EJA846"
        assert up.airborne and up.altitude_ft == 45500 and up.speed_kt == 501
        assert up.heading == 137 and (up.latitude, up.longitude) == (33.26, -102.45)
        assert not down.airborne and down.altitude_ft == 0
        await fetch("ab9792", "EJA846")
        assert asked[-1] == "https://up.test/hex/ab9792"
        with pytest.raises(FlightUnavailableError):
            await first_answer(readsb(client, "https://down.test/{}", "https://down.test/{}"))(
                None, "EJA846"
            )
    assert callsign("eja 0846") == "EJA0846" and callsign("AHY008") == "AHY008"


@pytest.mark.asyncio
async def test_a_typed_leading_zero_still_finds_the_broadcast_callsign(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 9, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    flights = HouseholdFlights(factory, Sky(), clock=lambda: start)
    await flights.set(business_id, "eja 0917", start.date(), by="Screen")
    flight, seen = await flights.live(business_id, start.date())
    assert flight is not None and flight.callsign == "EJA0917"
    assert seen is not None and flight.icao24 == "a77ec5" and flights.reachable


@pytest.mark.asyncio
async def test_a_netjets_flight_is_found_under_its_tail_and_629qs_is_the_tail(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from gvas.scheduling.household.flights import callsign

    assert callsign("629QS") == "N629QS" and callsign("n629qs") == "N629QS"
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 9, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    sky = Sky()
    sky.rows = [OTHER, ["a8391b", "N629QS  ", *UP[2:]]]
    flights = HouseholdFlights(factory, sky, clock=lambda: start)
    for typed in ("EJA629", "629QS"):
        await flights.set(business_id, typed, start.date(), by="Screen")
        flight, seen = await flights.live(business_id, start.date())
        assert seen is not None and seen.airborne
        assert flight is not None and flight.icao24 == "a8391b"
    # Known by its hex now, the tail broadcast is still Cam's EJA629.
    await flights.set(business_id, "EJA629", start.date(), by="Screen")
    later = start + timedelta(minutes=5)
    flights = HouseholdFlights(factory, sky, clock=lambda: later)
    await flights.live(business_id, start.date())
    flight, seen = await flights.live(business_id, start.date())
    assert seen is not None and flight is not None and flight.icao24 == "a8391b"
