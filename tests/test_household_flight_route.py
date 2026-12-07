from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.flight_route import (
    AeroKeyError,
    HouseholdFlightRoutes,
    distance_nm,
    off_route_nm,
)
from gvas.scheduling.household.flights import Flight, HouseholdFlights, Position
from scheduling_fixtures import Clock
from test_household_reminders import _household

TEB = {"name": "Teterboro", "city": "Teterboro", "latitude": 40.85, "longitude": -74.06}
PBI = {"name": "Palm Beach Intl", "city": "West Palm Beach", "latitude": 26.68, "longitude": -80.10}


class Aero:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.refuse = False
        self.eta = "2026-12-01T19:30:00Z"

    async def flights(self, ident: str) -> list[dict[str, Any]]:
        self.calls.append(f"flights/{ident}")
        if self.refuse:
            raise AeroKeyError("401")
        return [
            {"ident": ident, "cancelled": False, "actual_off": "2026-12-01T17:00:00Z",
             "actual_on": None, "estimated_on": self.eta, "progress_percent": 30,
             "origin": {"code": "KTEB", "timezone": "America/New_York"},
             "destination": {"code": "KPBI", "timezone": "America/New_York"}},
        ]  # fmt: skip

    async def airport(self, code: str) -> dict[str, Any]:
        self.calls.append(f"airports/{code}")
        return TEB if code == "KTEB" else PBI


def at(lat: float, lon: float, *, up: bool = True, kt: int = 450) -> Position:
    return Position(up, 41000, kt, 200, lat, lon, datetime(2026, 12, 1, 18, tzinfo=UTC))


def test_great_circle_distance_and_off_route() -> None:
    teb, pbi = (40.85, -74.06), (26.68, -80.10)
    assert 900 < distance_nm(teb, pbi) < 920
    assert off_route_nm((33.8, -77.1), teb, pbi) < 15
    assert off_route_nm((33.8, -79.0), teb, pbi) > 30


@pytest.mark.asyncio
async def test_first_tap_looks_up_then_reopens_estimate_locally(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 18, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "EJA846", date(2026, 12, 1), by="Screen")
    flight = Flight("EJA846", date(2026, 12, 1), None)
    now = [start]
    aero = Aero()
    routes = HouseholdFlightRoutes(factory, aero, clock=lambda: now[0])

    for i in range(5):  # open, close, reopen five times: only the first asks FlightAware
        now[0] = start + timedelta(minutes=i)
        view = await routes.view(business_id, flight, at(34.9 - i * 0.05, -76.5))
    assert aero.calls == ["flights/EJA846", "airports/KTEB", "airports/KPBI"]
    assert view.status == "connected" and view.estimated and view.lookups_this_month == 3
    assert view.origin and view.origin.code == "KTEB" and view.destination
    assert 40 < (view.percent or 0) < 70 and view.eta and view.updated_at == start

    now[0] = start + timedelta(minutes=15)  # diverted well off the line: one more lookup
    await routes.view(business_id, flight, at(33.8, -70.0))
    assert aero.calls[-1] == "flights/EJA846" and len(aero.calls) == 4
    now[0] += timedelta(minutes=1)
    await routes.view(business_id, flight, at(33.8, -70.0))
    assert len(aero.calls) == 4  # at most every 10 minutes, however wrong it looks

    landed = await routes.view(business_id, flight, at(26.68, -80.10, up=False, kt=0))
    assert len(aero.calls) == 4 and not landed.estimated  # spacing holds the ground refresh


@pytest.mark.asyncio
async def test_cap_key_refused_and_not_set_up(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 18, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "EJA122", date(2026, 12, 1), by="Screen")
    flight = Flight("EJA122", date(2026, 12, 1), None)
    plain = await HouseholdFlightRoutes(factory, None).view(business_id, flight, None)
    assert plain.status == "not set up" and plain.origin is None

    aero = Aero()
    aero.refuse = True
    refused = await HouseholdFlightRoutes(factory, aero, clock=lambda: start).view(
        business_id, flight, None
    )
    assert refused.status == "key not accepted" and refused.note

    capped = HouseholdFlightRoutes(factory, Aero(), clock=lambda: start, cap=1)
    view = await capped.view(business_id, flight, None)
    assert view.note and "limit" in view.note and view.origin is None


@pytest.mark.asyncio
async def test_first_tap_shows_flightaware_arrival_and_no_data_is_remembered(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 18, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "EJA846", date(2026, 12, 1), by="Screen")
    flight = Flight("EJA846", date(2026, 12, 1), None)
    aero = Aero()
    first = await HouseholdFlightRoutes(factory, aero, clock=lambda: start).view(
        business_id, flight, at(34.9, -76.5)
    )
    assert not first.estimated and first.eta == datetime(2026, 12, 1, 19, 30, tzinfo=UTC)

    await HouseholdFlights(factory, None).set(business_id, "EJA999", date(2026, 12, 1), by="Screen")
    hidden = Flight("EJA999", date(2026, 12, 1), None)
    blocked = Aero()

    async def none(ident: str) -> list[dict[str, Any]]:
        blocked.calls.append(ident)
        return []

    blocked.flights = none  # type: ignore[method-assign]
    routes = HouseholdFlightRoutes(factory, blocked, clock=lambda: start)
    for _ in range(3):
        view = await routes.view(business_id, hidden, at(34.9, -76.5))
    assert blocked.calls == [
        "EJA999",
        "N999QS",
    ]  # both forms, once and view.note and "public" in view.note


def test_pick_prefers_todays_leg_over_one_that_landed() -> None:
    from gvas.scheduling.household.flight_route import pick

    now = datetime(2026, 12, 2, 9, tzinfo=UTC)
    legs = [
        {
            "fa_flight_id": "y",
            "actual_off": "2026-12-02T03:00:00Z",
            "actual_on": "2026-12-02T05:00:00Z",
        },
        {"fa_flight_id": "t", "scheduled_out": "2026-12-02T16:00:00Z"},
    ]
    assert (pick(legs, now) or {})["fa_flight_id"] == "t"


@pytest.mark.asyncio
async def test_cap_holds_under_concurrent_taps(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    import asyncio

    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 18, tzinfo=UTC)
    routes = HouseholdFlightRoutes(factory, Aero(), clock=lambda: start, cap=3)
    got = await asyncio.gather(*(routes._count(start) for _ in range(8)))
    assert sum(got) == 3


async def test_before_takeoff_the_route_carries_the_takeoff_time(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 15, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "EJA629", date(2026, 12, 1), by="Screen")
    aero = Aero()

    async def waiting(ident: str) -> list[dict[str, Any]]:
        aero.calls.append(ident)
        return [
            {"ident": ident, "cancelled": False, "actual_off": None, "actual_on": None,
             "scheduled_out": "2026-12-01T16:30:00Z", "estimated_off": "2026-12-01T16:45:00Z",
             "estimated_on": "2026-12-01T19:30:00Z", "progress_percent": 0,
             "origin": {"code": "KTEB"}, "destination": {"code": "KPBI"}},
            {"fa_flight_id": "D", "ident": ident, "registration": "N999QS", "cancelled": False,
             "actual_off": None, "scheduled_out": "2026-12-02T09:00:00Z",
             "origin": {"code": "KPBI"}, "destination": {"code": "KBOS"}},
        ]  # fmt: skip

    aero.flights = waiting  # type: ignore[method-assign]
    view = await HouseholdFlightRoutes(factory, aero, clock=lambda: start).view(
        business_id, Flight("EJA629", date(2026, 12, 1), None), None
    )
    assert view.departed_at is None
    assert view.leaves_at == datetime(2026, 12, 1, 16, 45, tzinfo=UTC)


async def test_after_landing_the_plane_next_leg_shows_and_can_be_taken_off(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 21, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "EJA629", date(2026, 12, 1), by="Screen")
    aero = Aero()
    later = [
        {"fa_flight_id": "B", "ident": "EJA629", "cancelled": False, "actual_off": None,
         "scheduled_out": "2026-12-02T18:01:00Z",
         "origin": {"code": "KDAL", "timezone": "America/Chicago"},
         "destination": {"code": "KIAH"}},
        {"fa_flight_id": "C", "ident": "N629QS", "cancelled": False, "actual_off": None,
         "scheduled_out": "2026-12-03T15:00:00Z",
         "origin": {"code": "KIAH"}, "destination": {"code": "KTEB"}},
        {"fa_flight_id": "X", "ident": "N629QS", "cancelled": True, "actual_off": None,
         "scheduled_out": "2026-12-02T12:00:00Z",
         "origin": {"code": "KDAL"}, "destination": {"code": "KAUS"}},
    ]  # fmt: skip

    async def flights(ident: str) -> list[dict[str, Any]]:
        aero.calls.append(ident)
        if ident == "N629QS":
            return later
        return [
            {"fa_flight_id": "A", "ident": ident, "registration": "N629QS", "cancelled": False,
             "actual_off": "2026-12-01T17:37:00Z", "actual_on": "2026-12-01T20:11:00Z",
             "origin": {"code": "KTEB"}, "destination": {"code": "KPBI"}},
        ]  # fmt: skip

    aero.flights = flights  # type: ignore[method-assign]
    at = [start]
    routes = HouseholdFlightRoutes(factory, aero, clock=lambda: at[0])
    flight = Flight("EJA629", date(2026, 12, 1), None)
    first = await routes.view(business_id, flight, None)
    assert first.landed and first.next_leg is not None
    assert (first.next_leg.id, first.next_leg.origin, first.next_leg.destination) == (
        "B",
        "KDAL",
        "KIAH",
    )
    assert first.next_leg.timezone == "America/Chicago"
    await routes.hide(business_id, "B")
    again = await routes.view(business_id, flight, None)
    assert again.next_leg is not None and again.next_leg.id == "C"
    # One lookup for the route, one for the plane's next legs; hiding asks nothing.
    assert [c for c in aero.calls if not c.startswith("airports/")] == ["EJA629", "N629QS"]
    # A landed route isn't asked for again, and the next legs stay cached for hours.
    at[0] = start + timedelta(hours=3)
    assert (await routes.view(business_id, flight, None)).next_leg.id == "C"  # type: ignore[union-attr]
    assert [c for c in aero.calls if not c.startswith("airports/")] == ["EJA629", "N629QS"]
    # Later: no tail-number legs; the flight number's legs on another plane are skipped.
    later.clear()
    at[0] = start + timedelta(hours=8)
    assert (await routes.view(business_id, flight, None)).next_leg is None
    assert [c for c in aero.calls if not c.startswith("airports/")][2:] == ["N629QS", "EJA629"]


async def test_a_landing_from_yesterday_is_looked_up_again_later(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 2, 8, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "EJA629", date(2026, 12, 2), by="Screen")
    aero = Aero()

    async def flights(ident: str) -> list[dict[str, Any]]:
        aero.calls.append(ident)
        return [
            {"fa_flight_id": "Y", "ident": ident, "registration": "N629QS", "cancelled": False,
             "actual_off": "2026-12-01T09:00:00Z", "actual_on": "2026-12-01T12:00:00Z",
             "origin": {"code": "KTEB"}, "destination": {"code": "KPBI"}},
        ]  # fmt: skip

    aero.flights = flights  # type: ignore[method-assign]
    at = [start]
    routes = HouseholdFlightRoutes(factory, aero, clock=lambda: at[0])
    flight = Flight("EJA629", date(2026, 12, 2), None)
    assert (await routes.view(business_id, flight, None)).landed
    before = len(aero.calls)
    at[0] = start + timedelta(hours=3)
    await routes.view(business_id, flight, None)
    assert aero.calls[before:] == ["EJA629"]


@pytest.mark.asyncio
async def test_an_international_leg_is_found_under_the_tail(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from gvas.scheduling.household.flights import callsign, searched_for

    assert callsign("629") == "EJA629" and callsign("629QS") == "N629QS"
    assert searched_for("EJA629") == ("EJA629", "N629QS")
    assert searched_for("N629QS") == ("N629QS", "EJA629")

    class Tail(Aero):
        async def flights(self, ident: str) -> list[dict[str, Any]]:
            legs = await super().flights(ident)
            return legs if ident == "N629QS" else []

    factory = postgres_session_factory
    start = datetime(2026, 12, 1, 18, tzinfo=UTC)
    business_id, _ = await _household(factory, Clock(start))
    await HouseholdFlights(factory, None).set(business_id, "629", date(2026, 12, 1), by="Screen")
    flight = Flight("EJA629", date(2026, 12, 1), None)
    aero = Tail()
    view = await HouseholdFlightRoutes(factory, aero, clock=lambda: start).view(
        business_id, flight, None
    )
    assert aero.calls[:2] == ["flights/EJA629", "flights/N629QS"]
    assert view.origin and view.origin.code == "KTEB" and view.lookups_this_month == 4
