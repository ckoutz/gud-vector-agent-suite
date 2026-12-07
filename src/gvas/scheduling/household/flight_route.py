"""Cam's flight route from FlightAware AeroAPI, asked for only when the plane is tapped.

The first tap stores the route, airports and FlightAware's arrival estimate.
Later taps estimate progress here from the free position (distance flown along
the great circle, arrival = distance left / ground speed). FlightAware is asked
again only when reality and the stored route disagree, under a hard monthly cap.
"""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.flights import Flight, Position, searched_for
from gvas.scheduling.household.records import (
    HouseholdAirportRecord,
    HouseholdFlightAwareUsageRecord,
    HouseholdFlightRecord,
    HouseholdHiddenLegRecord,
)

MONTHLY_CAP = 200
NO_DATA = "FlightAware has no public data for this flight (often blocked for privacy)."
OFF_ROUTE_NM = 30.0
DRIFT = timedelta(minutes=15)
OLD = timedelta(hours=2)
#: However wrong things look, FlightAware is asked at most this often.
SPACING = timedelta(minutes=10)
KEY_RETRY = timedelta(minutes=30)
#: After landing, the plane's next legs are asked for again only this often.
NEXT_FRESH = timedelta(hours=4)
#: A landing this recent is today's; an older one may be yesterday's, so it's asked again.
LANDED_RECENTLY = timedelta(hours=12)
EARTH_NM = 3440.065


class AeroKeyError(Exception):
    """FlightAware refused the key."""


class AeroUnavailableError(Exception):
    """FlightAware didn't answer."""


class AeroLookup(Protocol):
    async def flights(self, ident: str) -> list[dict[str, Any]]: ...

    async def airport(self, code: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Airport:
    code: str
    name: str
    city: str
    latitude: float
    longitude: float
    # The airport's own time zone (like "America/New_York"), from the flight's leg.
    timezone: str | None = None


@dataclass
class NextLeg:
    """The plane's next planned leg after it lands: the plane's, maybe not Cam's."""

    id: str
    ident: str
    origin: str
    destination: str
    leaves_at: datetime
    #: The departure airport's own zone, for its local time.
    timezone: str | None = None


@dataclass
class RouteView:
    #: "connected", "key not accepted" or "not set up", shown as "FlightAware: …".
    status: str
    note: str | None = None
    origin: Airport | None = None
    destination: Airport | None = None
    departed_at: datetime | None = None
    #: Before it leaves: FlightAware's takeoff time, else its gate departure (many
    #: private legs only have that), so the panel says "Leaves", not "Takes off".
    leaves_at: datetime | None = None
    #: FlightAware's own arrival (wheels down) estimate, and when it was fetched.
    flightaware_eta: datetime | None = None
    updated_at: datetime | None = None
    #: The arrival shown: worked out here from the position when `estimated`.
    eta: datetime | None = None
    percent: int | None = None
    estimated: bool = False
    landed: bool = False
    lookups_this_month: int = 0
    next_leg: NextLeg | None = None
    asked: list[str] = field(default_factory=list)


def _rad(p: tuple[float, float]) -> tuple[float, float]:
    return math.radians(p[0]), math.radians(p[1])


def distance_nm(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = _rad(a), _rad(b)
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 2 * EARTH_NM * math.asin(min(1.0, math.sqrt(h)))


def _bearing(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = _rad(a), _rad(b)
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return math.atan2(y, x)


def off_route_nm(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    """How far p is from the great circle a→b."""

    d = distance_nm(a, p) / EARTH_NM
    return (
        abs(math.asin(max(-1.0, min(1.0, math.sin(d) * math.sin(_bearing(a, p) - _bearing(a, b))))))
        * EARTH_NM
    )


def _when(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None


def _leaves(leg: dict[str, Any]) -> Any:
    """Takeoff time, else gate departure (many private legs only have that)."""

    return (
        leg.get("estimated_off")
        or leg.get("scheduled_off")
        or leg.get("estimated_out")
        or leg.get("scheduled_out")
    )


def pick(flights: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    """The leg flying now, else the one whose departure is nearest now."""

    legs = [f for f in flights if not f.get("cancelled")]
    flying = [f for f in legs if f.get("actual_off") and not f.get("actual_on")]
    if flying:
        return flying[0]

    def gap(f: dict[str, Any]) -> float:
        t = _when(f.get("actual_off") or f.get("estimated_off") or f.get("scheduled_out"))
        return abs((t - now).total_seconds()) if t else math.inf

    # A leg that already landed only counts when nothing is still to fly.
    ahead = [f for f in legs if not f.get("actual_on")]
    return sorted(ahead or legs, key=gap)[0] if legs else None


class HouseholdFlightRoutes:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        lookup: AeroLookup | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        cap: int = MONTHLY_CAP,
    ) -> None:
        self._sessions = sessions
        self._lookup = lookup
        self._clock = clock
        self._cap = cap
        self._refused_at: datetime | None = None

    async def view(self, business_id: UUID, flight: Flight, where: Position | None) -> RouteView:
        now = self._clock()
        if self._lookup is None:
            return RouteView("not set up", "Route and arrival need a FlightAware key.")
        stored = await self._stored(business_id, flight)
        why = self._why(stored, flight, where, now)
        note: str | None = None
        status = "connected"
        fetched = False
        if why and stored and why != "first" and now - _when(stored["at"]) < SPACING:  # type: ignore[operator]
            why = None
        if why:
            if self._refused_at and now - self._refused_at < KEY_RETRY:
                status = "key not accepted"
            elif not await self._count(now):
                note = "This month's FlightAware limit is used up, so the route may be out of date."
            else:
                try:
                    fresh = await self._fetch(flight, now, stored, why)
                except AeroKeyError:
                    self._refused_at, status = now, "key not accepted"
                except AeroUnavailableError:
                    note = "FlightAware didn't answer; trying again on the next tap."
                else:
                    self._refused_at, fetched = None, True
                    stored = fresh or {
                        "callsign": flight.callsign, "none": True, "at": now.isoformat(),
                        "asked": [*(stored or {}).get("asked", []), why],
                    }  # fmt: skip
                    await self._store(business_id, flight, stored)
        if status == "key not accepted":
            note = "The FlightAware key wasn't accepted; showing the free data only."
        view = RouteView(status, note, lookups_this_month=await self._used(now))
        if stored and stored.get("none"):
            view.note = view.note or NO_DATA
            view.updated_at = _when(stored.get("at"))
        elif stored:
            self._estimate(view, stored, where, now, local=not fetched)
            if view.landed and status == "connected":
                view.next_leg = await self._next(business_id, flight, stored, now)
        return view

    async def hide(self, business_id: UUID, leg_id: str) -> None:
        """Takes a next leg off the panel for good."""

        async with self._sessions.begin() as session:
            await session.execute(
                pg_insert(HouseholdHiddenLegRecord)
                .values(business_id=business_id, leg_id=leg_id[:80], hidden_at=self._clock())
                .on_conflict_do_nothing()
            )

    async def _next(
        self, business_id: UUID, flight: Flight, stored: dict[str, Any], now: datetime
    ) -> NextLeg | None:
        """The plane's first planned leg after this landing that nobody took off the panel.

        Asked for once after landing (tail number, then flight number), then
        at most every few hours; each ask counts toward the monthly cap."""

        ahead = stored.get("next") or {}
        asked = _when(ahead.get("at"))
        tried = _when(ahead.get("tried"))
        if (asked is None or now - asked >= NEXT_FRESH) and (
            tried is None or now - tried >= SPACING
        ):
            legs = await self._upcoming(flight, stored, now)
            ahead = (
                {**ahead, "tried": now.isoformat()}
                if legs is None
                else {"at": now.isoformat(), "legs": legs}
            )
            stored["next"] = ahead
            await self._store(business_id, flight, stored)
        async with self._sessions() as session:
            hidden = set(
                await session.scalars(
                    select(HouseholdHiddenLegRecord.leg_id).where(
                        HouseholdHiddenLegRecord.business_id == business_id
                    )
                )
            )
        for leg in ahead.get("legs") or []:
            leaves = _when(leg.get("leaves_at"))
            if leg.get("id") not in hidden and leaves and leaves > now - timedelta(hours=1):
                return NextLeg(
                    str(leg["id"]), str(leg.get("ident") or ""), str(leg.get("origin") or ""),
                    str(leg.get("destination") or ""), leaves, leg.get("timezone"),
                )  # fmt: skip
        return None

    async def _upcoming(
        self, flight: Flight, stored: dict[str, Any], now: datetime
    ) -> list[dict[str, Any]] | None:
        """Up to five planned legs after this landing; None when FlightAware couldn't be asked."""

        assert self._lookup is not None
        landed = _when(stored.get("eta")) or now
        for ident in dict.fromkeys(i for i in (stored.get("registration"), flight.callsign) if i):
            if not await self._count(now):
                return None
            try:
                found = await self._lookup.flights(str(ident))
            except (AeroKeyError, AeroUnavailableError):
                return None
            legs: list[dict[str, Any]] = []
            for f in found:
                leaves = _when(_leaves(f))
                if (
                    leaves is None
                    or leaves <= landed
                    or f.get("cancelled")
                    or f.get("actual_off")
                    or not f.get("fa_flight_id")
                    or f.get("fa_flight_id") == stored.get("fa_flight_id")
                    or (
                        stored.get("registration")
                        and f.get("registration")
                        and f.get("registration") != stored.get("registration")
                    )
                ):
                    continue
                start, end = f.get("origin") or {}, f.get("destination") or {}
                legs.append(
                    {
                        "id": str(f["fa_flight_id"]),
                        "ident": str(f.get("ident") or ""),
                        "origin": str(start.get("code_icao") or start.get("code") or ""),
                        "destination": str(end.get("code_icao") or end.get("code") or ""),
                        "leaves_at": leaves.isoformat(),
                        "timezone": start.get("timezone"),
                    }
                )
            if legs:
                return sorted(legs, key=lambda leg: str(leg["leaves_at"]))[:5]
        return []

    def _why(
        self, stored: dict[str, Any] | None, flight: Flight, where: Position | None, now: datetime
    ) -> str | None:
        if stored is None or stored.get("callsign") != flight.callsign:
            return "first"
        done = stored.get("asked", [])
        if where and not where.airborne and not stored.get("landed") and "ground" not in done:
            return "ground"
        if stored.get("none"):
            return None
        o, d = stored.get("origin"), stored.get("destination")
        if (
            where
            and where.airborne
            and o
            and d
            and where.latitude is not None
            and where.longitude is not None
        ):
            here = (where.latitude, where.longitude)
            if (
                off_route_nm(here, (o["latitude"], o["longitude"]), (d["latitude"], d["longitude"]))
                > OFF_ROUTE_NM
            ):
                return "off route"
            eta, theirs = self._local_eta(here, d, where, now), _when(stored.get("eta"))
            if eta and theirs and abs(eta - theirs) > DRIFT:
                return "drift"
        if (
            now - (_when(stored["at"]) or now) > OLD
            and "old" not in done
            and not (
                stored.get("landed") and now - (_when(stored.get("eta")) or now) < LANDED_RECENTLY
            )
        ):
            return "old"
        return None

    @staticmethod
    def _local_eta(
        here: tuple[float, float], d: dict[str, Any], where: Position, now: datetime
    ) -> datetime | None:
        if not where.speed_kt or where.speed_kt < 60:
            return None
        left = distance_nm(here, (d["latitude"], d["longitude"]))
        return now + timedelta(hours=left / where.speed_kt)

    def _estimate(
        self,
        view: RouteView,
        stored: dict[str, Any],
        where: Position | None,
        now: datetime,
        *,
        local: bool,
    ) -> None:
        o, d = stored.get("origin"), stored.get("destination")
        view.origin = Airport(**o) if o else None
        view.destination = Airport(**d) if d else None
        view.departed_at = _when(stored.get("departed_at"))
        view.leaves_at = _when(stored.get("leaves_at"))
        view.flightaware_eta = view.eta = _when(stored.get("eta"))
        view.updated_at = _when(stored.get("at"))
        view.percent = stored.get("percent")
        view.landed = bool(stored.get("landed"))
        view.asked = list(stored.get("asked", []))
        if view.landed:
            view.percent = 100
            return
        if (
            local
            and o
            and d
            and where
            and where.airborne
            and where.latitude is not None
            and where.longitude is not None
        ):
            here = (where.latitude, where.longitude)
            total = distance_nm((o["latitude"], o["longitude"]), (d["latitude"], d["longitude"]))
            left = distance_nm(here, (d["latitude"], d["longitude"]))
            if total > 0:
                view.percent = max(0, min(99, round(100 * (1 - left / total))))
                view.estimated = True
            view.eta = self._local_eta(here, d, where, now) or view.eta

    async def _fetch(
        self, flight: Flight, now: datetime, stored: dict[str, Any] | None, why: str
    ) -> dict[str, Any] | None:
        assert self._lookup is not None
        leg = None
        # International legs are filed under the tail (N629QS), domestic as EJA629.
        for n, ident in enumerate(searched_for(flight.callsign)):
            if n and not await self._count(now):
                return stored  # out of lookups mid-search: keep what was saved
            if leg := pick(await self._lookup.flights(ident), now):
                break
        if leg is None:
            return None
        ends: dict[str, Any] = {}
        for end in ("origin", "destination"):
            place = leg.get(end) or {}
            code = place.get("code_icao") or place.get("code")
            if code:
                found = await self._airport(str(code), now)
                zone = place.get("timezone")
                ends[end] = (
                    {**found.__dict__, "timezone": str(zone) if zone else None} if found else None
                )
        asked = (
            list(stored.get("asked", []))
            if stored and stored.get("callsign") == flight.callsign
            else []
        )
        return {
            "callsign": flight.callsign,
            "fa_flight_id": leg.get("fa_flight_id"),
            "origin": ends.get("origin"),
            "destination": ends.get("destination"),
            "departed_at": leg.get("actual_off") or leg.get("actual_out"),
            "leaves_at": _leaves(leg),
            "registration": leg.get("registration"),
            # The same leg asked again keeps the plane's next legs it already has.
            **(
                {"next": stored["next"]}
                if stored
                and stored.get("next")
                and stored.get("fa_flight_id") == leg.get("fa_flight_id")
                else {}
            ),
            "eta": leg.get("actual_on") or leg.get("estimated_on") or leg.get("scheduled_on"),
            "percent": leg.get("progress_percent"),
            "landed": bool(leg.get("actual_on")),
            "at": now.isoformat(),
            "asked": [*asked, why],
        }

    async def _airport(self, code: str, now: datetime) -> Airport | None:
        async with self._sessions() as session:
            row = await session.get(HouseholdAirportRecord, code)
        if row:
            return Airport(row.code, row.name, row.city, row.latitude, row.longitude)
        if not await self._count(now):
            return None
        assert self._lookup is not None
        info = await self._lookup.airport(code)
        try:
            found = Airport(
                code, str(info.get("name") or code)[:160], str(info.get("city") or "")[:120],
                float(info["latitude"]), float(info["longitude"]),
            )  # fmt: skip
        except (KeyError, TypeError, ValueError):
            return None
        async with self._sessions.begin() as session:
            if await session.get(HouseholdAirportRecord, code) is None:
                session.add(
                    HouseholdAirportRecord(
                        code=found.code, name=found.name, city=found.city,
                        latitude=found.latitude, longitude=found.longitude,
                    )
                )  # fmt: skip
        return found

    async def _used(self, now: datetime) -> int:
        async with self._sessions() as session:
            row = await session.get(
                HouseholdFlightAwareUsageRecord, now.astimezone(UTC).strftime("%Y-%m")
            )
        return row.lookups if row else 0

    async def _count(self, now: datetime) -> bool:
        """Reserve one lookup under the monthly cap; False when it's used up."""

        month = now.astimezone(UTC).strftime("%Y-%m")
        async with self._sessions.begin() as session:
            await session.execute(
                pg_insert(HouseholdFlightAwareUsageRecord)
                .values(month=month, lookups=0)
                .on_conflict_do_nothing()
            )
            row = await session.get(HouseholdFlightAwareUsageRecord, month, with_for_update=True)
            assert row is not None
            if row.lookups >= self._cap:
                return False
            row.lookups += 1
            return True

    def _row(self, business_id: UUID, flight: Flight):  # type: ignore[no-untyped-def]
        return (
            select(HouseholdFlightRecord)
            .where(HouseholdFlightRecord.business_id == business_id)
            .where(HouseholdFlightRecord.day == flight.day)
            .where(HouseholdFlightRecord.callsign == flight.callsign)
            .where(HouseholdFlightRecord.cleared_at.is_(None))
            .order_by(HouseholdFlightRecord.created_at.desc())
            .limit(1)
        )

    async def _stored(self, business_id: UUID, flight: Flight) -> dict[str, Any] | None:
        async with self._sessions() as session:
            row = (await session.execute(self._row(business_id, flight))).scalar_one_or_none()
        try:
            return json.loads(row.route) if row and row.route else None
        except ValueError:
            return None

    async def _store(self, business_id: UUID, flight: Flight, route: dict[str, Any]) -> None:
        async with self._sessions.begin() as session:
            row = (await session.execute(self._row(business_id, flight))).scalar_one_or_none()
            if row:
                row.route = json.dumps(route)
