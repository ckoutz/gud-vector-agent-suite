"""Cam's flight for today on the counter screen, seen through free ADS-B data
(adsb.lol, adsb.fi, then OpenSky; all in OpenSky's state-row shape).

The flight is set by Cameron's text (after YES) or typed on the screen. Only
where the plane is comes from OpenSky: in the air or not, height, speed and
heading. Route and arrival time aren't in that data.

OpenSky allows anonymous callers about 400 credits a day, so: the whole-sky
list (4 credits) is read at most every 10 minutes and only until the plane is
found, then just that plane is asked about, and every answer is kept a minute.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdFlightRecord

#: An airline-style callsign (EJA917) or a US tail number (N123AB).
CALLSIGN = re.compile(r"^(?:[A-Z]{3}\d{1,4}[A-Z]{0,2}|N\d{1,5}[A-Z]{0,2})$")
KEEP = timedelta(minutes=3)
SEARCH_EVERY = timedelta(minutes=15)
# Anonymous OpenSky allows 400 credits a UTC day; a lookup with no area costs 4.
CREDITS_A_DAY = 380
LOOKUP_CREDITS = 4

#: Given a plane's ICAO hex, its state vectors; given None, the planes flying
#: the callsign (or the whole sky, for OpenSky).
FetchStates = Callable[[str | None, str], Awaitable[list[list[Any]]]]


class FlightUnavailableError(Exception):
    """OpenSky didn't answer."""


class FlightError(ValueError):
    pass


#: A NetJets tail typed without its N (629QS).
QS_TAIL = re.compile(r"^\d{1,4}QS$")
#: A NetJets flight typed as its number alone (629).
_DIGITS = re.compile(r"^\d{1,4}$")
#: NetJets flies a plane as EJA629 or under its tail N629QS, interchangeably.
_EJA = re.compile(r"^EJA0*(\d{1,4})$")
_QS = re.compile(r"^N(\d{1,4})QS$")


def callsign(text: str) -> str:
    """EJA917 from 'eja 917', 'EJA-917' or '917', N629QS from '629QS'; raises
    FlightError if it isn't one."""

    sign = re.sub(r"[\s-]", "", text).upper()
    if QS_TAIL.match(sign):
        sign = "N" + sign
    elif _DIGITS.match(sign):
        sign = "EJA" + sign
    if not CALLSIGN.match(sign):
        raise FlightError("That doesn't look like a flight number; try one like EJA917.")
    return sign


@dataclass(frozen=True)
class Flight:
    callsign: str
    day: date
    icao24: str | None


@dataclass(frozen=True)
class Position:
    airborne: bool
    altitude_ft: int | None
    speed_kt: int | None
    heading: int | None
    latitude: float | None
    longitude: float | None
    seen_at: datetime


def _num(row: list[Any], i: int) -> float | None:
    v = row[i] if len(row) > i else None
    return float(v) if isinstance(v, int | float) else None


def _bare(sign: str) -> str:
    """EJA846 for EJA0846, to match a typed number to a broadcast one either way."""

    return re.sub(r"^([A-Z]{3})0+(?=\d)", r"\1", sign)


def _signs(sign: str) -> tuple[str, ...]:
    """What the plane may broadcast for a typed sign: a NetJets EJA629 is
    often seen only as its tail N629QS, and the other way round."""

    bare = _bare(sign)
    if m := _EJA.match(sign):
        return (bare, f"N{m.group(1)}QS")
    if m := _QS.match(sign):
        return (bare, f"EJA{m.group(1)}")
    return (bare,)


def searched_for(sign: str) -> tuple[str, ...]:
    """Every name a typed sign is looked for under, the typed one first."""

    return tuple(dict.fromkeys((sign, *_signs(sign))))


def _sign(row: list[Any]) -> str:
    return str(row[1] or "").strip().upper() if len(row) > 1 else ""


def position(row: list[Any]) -> Position:
    alt = _num(row, 13) if _num(row, 13) is not None else _num(row, 7)
    speed, track, seen = _num(row, 9), _num(row, 10), _num(row, 4)
    return Position(
        airborne=not bool(row[8]),
        altitude_ft=round(alt * 3.28084) if alt is not None else None,
        speed_kt=round(speed * 1.94384) if speed is not None else None,
        heading=round(track) % 360 if track is not None else None,
        latitude=_num(row, 6),
        longitude=_num(row, 5),
        seen_at=datetime.fromtimestamp(seen, UTC) if seen else datetime.now(UTC),
    )


class HouseholdFlights:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        fetch: FetchStates | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        credits_a_day: int = CREDITS_A_DAY,
        search_every: timedelta = SEARCH_EVERY,
    ) -> None:
        self._sessions = sessions
        self._credits = credits_a_day
        self._search_every = search_every
        #: False while the last lookup got no answer from any tracker.
        self.reachable = True
        self._fetch = fetch
        self._clock = clock
        self._seen: dict[str, tuple[datetime, Position | None]] = {}
        self._searched: dict[str, datetime] = {}
        self._spent: tuple[date, int] = (date.min, 0)

    async def set(self, business_id: UUID, text: str, day: date, *, by: str) -> Flight:
        sign = callsign(text)
        now = self._clock()
        async with self._sessions.begin() as session:
            await self._clear(session, business_id, now)
            session.add(HouseholdFlightRecord(
                id=uuid4(), business_id=business_id, callsign=sign, day=day,
                icao24=None, set_by=by[:80], created_at=now,
            ))  # fmt: skip
        self._searched.pop(sign, None)
        return Flight(sign, day, None)

    async def clear(self, business_id: UUID) -> None:
        async with self._sessions.begin() as session:
            await self._clear(session, business_id, self._clock())

    @staticmethod
    async def _clear(session: AsyncSession, business_id: UUID, now: datetime) -> None:
        await session.execute(
            update(HouseholdFlightRecord)
            .where(HouseholdFlightRecord.business_id == business_id)
            .where(HouseholdFlightRecord.cleared_at.is_(None))
            .values(cleared_at=now)
        )

    async def today(self, business_id: UUID, day: date) -> Flight | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(HouseholdFlightRecord)
                .where(HouseholdFlightRecord.business_id == business_id)
                .where(HouseholdFlightRecord.day == day)
                .where(HouseholdFlightRecord.cleared_at.is_(None))
                .order_by(HouseholdFlightRecord.created_at.desc())
                .limit(1)
            )
        return Flight(row.callsign, row.day, row.icao24) if row else None

    async def live(self, business_id: UUID, day: date) -> tuple[Flight | None, Position | None]:
        """Today's flight and where the plane is, or None when OpenSky can't see it."""

        flight = await self.today(business_id, day)
        if flight is None or self._fetch is None:
            return flight, None
        now = self._clock()
        key = f"{flight.callsign}/{flight.icao24}"
        cached = self._seen.get(key)
        if cached and now - cached[0] < KEEP:
            return flight, cached[1]
        found: Position | None = None
        try:
            if flight.icao24:
                if not self._afford(now):
                    return flight, cached[1] if cached else None
                rows = await self._fetch(flight.icao24, flight.callsign)
                # a blank callsign is still it
                if rows and _bare(_sign(rows[0])) in ("", *_signs(flight.callsign)):
                    found = position(rows[0])
                elif rows:  # the plane flies another callsign now: look for Cam's again
                    flight = Flight(flight.callsign, flight.day, None)
                    await self._remember(business_id, flight)
            elif self._afford(now, spend=False) and (
                now - self._searched.get(flight.callsign, datetime.min.replace(tzinfo=UTC))
                >= self._search_every
            ):
                self._searched[flight.callsign] = now
                self._afford(now)
                signs = _signs(flight.callsign)
                row = None
                for n, ask in enumerate(searched_for(flight.callsign)):
                    if n and not self._afford(now):  # each other name costs a lookup too
                        break
                    sky = await self._fetch(None, ask)
                    row = next((r for r in sky if _bare(_sign(r)) in signs), None)
                    if row:
                        break
                if row:
                    found = position(row)
                    flight = Flight(flight.callsign, flight.day, str(row[0]).lower())
                    await self._remember(business_id, flight)
            else:
                return flight, None
        except FlightUnavailableError:  # wait out KEEP before trying again
            self.reachable = False
            self._seen[key] = (now, cached[1] if cached else None)
            return flight, cached[1] if cached else None
        self.reachable = True
        self._seen[f"{flight.callsign}/{flight.icao24}"] = (now, found)
        return flight, found

    def _afford(self, now: datetime, *, spend: bool = True) -> bool:
        day = now.astimezone(UTC).date()
        spent = self._spent[1] if self._spent[0] == day else 0
        if spent + LOOKUP_CREDITS > self._credits:
            return False
        if spend:
            self._spent = (day, spent + LOOKUP_CREDITS)
        return True

    async def _remember(self, business_id: UUID, flight: Flight) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(HouseholdFlightRecord)
                .where(HouseholdFlightRecord.business_id == business_id)
                .where(HouseholdFlightRecord.callsign == flight.callsign)
                .where(HouseholdFlightRecord.day == flight.day)
                .where(HouseholdFlightRecord.cleared_at.is_(None))
                .values(icao24=flight.icao24)
            )
