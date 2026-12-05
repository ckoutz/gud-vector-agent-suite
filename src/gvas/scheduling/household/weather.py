"""Weather at the household's home, from Open-Meteo (free, no key). Fetched
here and kept 30 minutes, so the counter screen never calls out itself."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdSettingsRecord

#: WMO weather codes as (words, icon) for the screen and texts.
_CODES: dict[int, tuple[str, str]] = {
    0: ("Clear", "clear"), 1: ("Mostly clear", "clear"), 2: ("Partly cloudy", "partly"),
    3: ("Cloudy", "cloudy"), 45: ("Fog", "fog"), 48: ("Fog", "fog"),
    51: ("Light drizzle", "rain"), 53: ("Drizzle", "rain"), 55: ("Heavy drizzle", "rain"),
    56: ("Freezing drizzle", "rain"), 57: ("Freezing drizzle", "rain"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"), 67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"), 80: ("Light showers", "rain"), 81: ("Showers", "rain"),
    82: ("Heavy showers", "rain"), 85: ("Snow showers", "snow"), 86: ("Snow showers", "snow"),
    95: ("Thunderstorms", "storm"), 96: ("Thunderstorms", "storm"), 99: ("Thunderstorms", "storm"),
}  # fmt: skip


def condition(code: int) -> tuple[str, str]:
    return _CODES.get(code, ("Cloudy", "cloudy"))


@dataclass(frozen=True)
class HomePlace:
    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class WeatherHour:
    at: datetime
    temp: int
    rain: int
    condition: str
    icon: str


@dataclass(frozen=True)
class WeatherDay:
    day: date
    high: int
    low: int
    rain: int
    condition: str
    icon: str
    sunrise: datetime | None = None
    sunset: datetime | None = None


@dataclass(frozen=True)
class Weather:
    place: str
    temp: int
    condition: str
    icon: str
    is_day: bool
    #: From the day it was fetched through two days after, hour by hour.
    hours: tuple[WeatherHour, ...]
    #: The past week through the next ten days.
    days: tuple[WeatherDay, ...]
    fetched_at: datetime


FetchForecast = Callable[[HomePlace, str], Awaitable[dict[str, Any]]]


class WeatherUnavailableError(Exception):
    """The weather service didn't answer."""


def _round(value: object) -> int:
    return round(float(value)) if isinstance(value, int | float) else 0


def _instant(at: object, zone: ZoneInfo) -> datetime:
    """Open-Meteo times: Unix seconds (exact across daylight saving) or local ISO."""

    if isinstance(at, int | float):
        return datetime.fromtimestamp(at, UTC).astimezone(zone)
    return datetime.fromisoformat(str(at)).replace(tzinfo=zone)


def _day(at: object, offset: int) -> date:
    """A daily time: Unix seconds of local midnight in the response's one fixed
    offset (so not shifted by a daylight-saving change), or an ISO date."""

    if isinstance(at, int | float):
        return datetime.fromtimestamp(at + offset, UTC).date()
    return date.fromisoformat(str(at))


def parse_forecast(body: dict[str, Any], place: str, zone: ZoneInfo, now: datetime) -> Weather:
    current, hourly, daily = body["current"], body["hourly"], body["daily"]
    today = now.astimezone(zone).date()
    hours = []
    for at, temp, rain, code in zip(
        hourly["time"], hourly["temperature_2m"], hourly["precipitation_probability"],
        hourly["weather_code"], strict=True,
    ):  # fmt: skip
        moment = _instant(at, zone)
        if today <= moment.date() <= today + timedelta(days=2) and temp is not None:
            words, icon = condition(int(code or 0))
            hours.append(WeatherHour(moment, _round(temp), _round(rain), words, icon))
    days = []
    rises, sets = daily.get("sunrise") or [], daily.get("sunset") or []
    for n, (day, code, high, low, rain) in enumerate(zip(
        daily["time"], daily["weather_code"], daily["temperature_2m_max"],
        daily["temperature_2m_min"], daily["precipitation_probability_max"], strict=True,
    )):  # fmt: skip
        if high is None or low is None:
            continue
        words, icon = condition(int(code or 0))
        local = _day(day, int(body.get("utc_offset_seconds") or 0))
        rise = _instant(rises[n], zone) if n < len(rises) and rises[n] else None
        down = _instant(sets[n], zone) if n < len(sets) and sets[n] else None
        days.append(WeatherDay(local, _round(high), _round(low), _round(rain),
                               words, icon, rise, down))  # fmt: skip
    words, icon = condition(int(current.get("weather_code") or 0))
    return Weather(
        place=place, temp=_round(current["temperature_2m"]), condition=words, icon=icon,
        is_day=bool(current.get("is_day", 1)), hours=tuple(hours), days=tuple(days),
        fetched_at=now,
    )  # fmt: skip


class HouseholdWeather:
    """One fetch per household per 30 minutes; a failed fetch keeps the last
    forecast for up to 6 hours and waits 5 minutes before trying again."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        fetch: FetchForecast | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        keep: timedelta = timedelta(minutes=30),
    ) -> None:
        self._sessions = sessions
        self._fetch = fetch
        self._clock = clock
        self._keep = keep
        self._cache: dict[UUID, tuple[HomePlace, Weather]] = {}
        self._failed: dict[UUID, datetime] = {}

    async def place(self, business_id: UUID) -> HomePlace | None:
        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        if row is None or row.latitude is None or row.longitude is None:
            return None
        return HomePlace(row.place, row.latitude, row.longitude)

    async def set_place(self, business_id: UUID, place: HomePlace) -> None:
        if not (-90 <= place.latitude <= 90 and -180 <= place.longitude <= 180):
            raise ValueError("That isn't a place on the map.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id)
                session.add(row)
            row.place = place.name.strip()[:80]
            row.latitude, row.longitude = place.latitude, place.longitude
            row.updated_at = self._clock()
        self._cache.pop(business_id, None)

    async def now(self, business_id: UUID, time_zone: str) -> Weather | None:
        """The current forecast, or None with no home set or no forecast yet."""

        if self._fetch is None:
            return None
        now = self._clock()
        place = await self.place(business_id)
        if place is None:
            return None
        kept = self._cache.get(business_id)
        cached = kept[1] if kept is not None and kept[0] == place else None
        if cached is not None and now - cached.fetched_at < self._keep:
            return cached
        failed = self._failed.get(business_id)
        if failed is None or now - failed >= timedelta(minutes=5):
            try:
                zone = ZoneInfo(time_zone)
                body = await self._fetch(place, time_zone)
                fresh = parse_forecast(body, place.name, zone, now)
            except (WeatherUnavailableError, ValueError, KeyError, TypeError):
                self._failed[business_id] = now
            else:
                self._failed.pop(business_id, None)
                self._cache[business_id] = (place, fresh)
                return fresh
        if cached is not None and now - cached.fetched_at < timedelta(hours=6):
            return cached
        return None
