"""FlightAware AeroAPI v4 (paid per call): a flight's legs and an airport's place.

The key goes only in the x-apikey header and is never logged.
"""

from typing import Any
from urllib.parse import quote

import httpx

from gvas.scheduling.household.flight_route import AeroKeyError, AeroUnavailableError

_BASE = "https://aeroapi.flightaware.com/aeroapi"


class AeroApi:
    def __init__(self, client: httpx.AsyncClient, key: str) -> None:
        self._client = client
        self._key = key

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = await self._client.get(
                _BASE + path, params=params, headers={"x-apikey": self._key}, timeout=15
            )
        except httpx.HTTPError as error:
            raise AeroUnavailableError(type(error).__name__) from None
        if response.status_code in (401, 403):
            raise AeroKeyError(str(response.status_code))
        if response.status_code == 404:
            return {}
        if response.status_code >= 400:
            raise AeroUnavailableError(str(response.status_code))
        try:
            body = response.json()
        except ValueError:
            raise AeroUnavailableError("not JSON") from None
        return body if isinstance(body, dict) else {}

    async def flights(self, ident: str) -> list[dict[str, Any]]:
        body = await self._get(f"/flights/{quote(ident)}", {"max_pages": 1})
        return [f for f in body.get("flights") or [] if isinstance(f, dict)]

    async def airport(self, code: str) -> dict[str, Any]:
        return await self._get(f"/airports/{quote(code)}")
