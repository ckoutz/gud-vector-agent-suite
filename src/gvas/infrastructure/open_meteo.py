"""Open-Meteo forecasts (free, no key) for the household weather."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from gvas.scheduling.household.weather import FetchForecast, HomePlace, WeatherUnavailableError

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"


def open_meteo(client: httpx.AsyncClient) -> FetchForecast:
    async def fetch(place: HomePlace, time_zone: str) -> dict[str, Any]:
        try:
            response = await client.get(
                _FORECAST_URL,
                params={
                    "latitude": place.latitude, "longitude": place.longitude,
                    "current": "temperature_2m,weather_code,is_day",
                    "hourly": "temperature_2m,precipitation_probability,weather_code",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max,sunrise,sunset",
                    "temperature_unit": "fahrenheit", "timezone": time_zone,
                    "past_days": 7, "forecast_days": 10, "timeformat": "unixtime",
                },
                timeout=10,
            )  # fmt: skip
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise WeatherUnavailableError(str(error)) from error
        body: dict[str, Any] = response.json()
        return body

    return fetch


def open_meteo_zip(client: httpx.AsyncClient) -> Callable[[str], Awaitable[HomePlace | None]]:
    """Where a US ZIP code is, for a pilot family's weather."""

    async def find(zip_code: str) -> HomePlace | None:
        try:
            response = await client.get(
                _GEOCODE_URL,
                params={"name": zip_code, "count": 1, "countryCode": "US", "format": "json"},
                timeout=10,
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise WeatherUnavailableError(str(error)) from error
        results = response.json().get("results") or []
        if not results:
            return None
        found = results[0]
        try:
            return HomePlace(
                str(found.get("name") or zip_code), float(found["latitude"]),
                float(found["longitude"]),
            )  # fmt: skip
        except (KeyError, TypeError, ValueError):
            return None

    return find
