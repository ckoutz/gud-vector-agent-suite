"""Free community ADS-B feeds (adsb.lol, adsb.fi) in the readsb format, no key.

OpenSky drops connections from Railway, so these come first. Their answers are
turned into OpenSky-shaped state rows so the flight code reads one shape.
"""

import time
from typing import Any

import httpx

from gvas.scheduling.household.flights import FetchStates, FlightUnavailableError

_FEET = 0.3048
_KNOT = 0.514444


def _n(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) else None


def _row(plane: dict[str, Any], now: float) -> list[Any]:
    ground = plane.get("alt_baro") == "ground"
    baro, geom, speed = _n(plane.get("alt_baro")), _n(plane.get("alt_geom")), _n(plane.get("gs"))
    seen = now - (_n(plane.get("seen_pos")) or _n(plane.get("seen")) or 0.0)
    return [
        str(plane.get("hex") or "").lower(), str(plane.get("flight") or ""), "", seen, seen,
        _n(plane.get("lon")), _n(plane.get("lat")),
        0.0 if ground else (baro * _FEET if baro is not None else None), ground,
        speed * _KNOT if speed is not None else None, _n(plane.get("track")), None, None,
        None if ground else (geom * _FEET if geom is not None else None),
    ]  # fmt: skip


def readsb(client: httpx.AsyncClient, by_hex: str, by_callsign: str) -> FetchStates:
    """by_hex and by_callsign are URL templates with one {} each."""

    async def fetch(icao24: str | None, sign: str) -> list[list[Any]]:
        url = by_hex.format(icao24) if icao24 else by_callsign.format(sign)
        try:
            response = await client.get(
                url, timeout=10, headers={"User-Agent": "oma-household-counter"}
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise FlightUnavailableError(str(error)) from error
        now = (_n(body.get("now")) or time.time() * 1000) / 1000
        planes = body.get("ac") or body.get("aircraft") or []
        return [_row(p, now) for p in planes if _n(p.get("lat")) is not None]

    return fetch


def first_answer(*sources: FetchStates) -> FetchStates:
    """The first tracker that answers (an empty answer counts)."""

    async def fetch(icao24: str | None, sign: str) -> list[list[Any]]:
        last = FlightUnavailableError("no flight tracker set up")
        for source in sources:
            try:
                return await source(icao24, sign)
            except FlightUnavailableError as error:
                last = error
        raise last

    return fetch
