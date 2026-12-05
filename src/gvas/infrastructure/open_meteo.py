"""Open-Meteo forecasts (free, no key) for the household weather."""

from typing import Any

import httpx

from gvas.scheduling.household.weather import FetchForecast, HomePlace, WeatherUnavailableError

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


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
