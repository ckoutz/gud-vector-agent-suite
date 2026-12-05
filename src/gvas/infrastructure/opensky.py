"""OpenSky Network's free, anonymous state vectors (no key, 10-second data)."""

from typing import Any

import httpx

from gvas.scheduling.household.flights import FetchStates, FlightUnavailableError

_STATES_URL = "https://opensky-network.org/api/states/all"


def opensky(client: httpx.AsyncClient) -> FetchStates:
    async def fetch(icao24: str | None, sign: str = "") -> list[list[Any]]:
        try:
            response = await client.get(
                _STATES_URL,
                params={"icao24": icao24} if icao24 else None,
                timeout=httpx.Timeout(20, connect=8),
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise FlightUnavailableError(str(error)) from error
        states: list[list[Any]] = response.json().get("states") or []
        return states

    return fetch
