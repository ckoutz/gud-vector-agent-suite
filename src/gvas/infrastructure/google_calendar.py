"""Google Calendar behind the scheduling engine's ``ExternalCalendarPort``:
busy times through the freeBusy API (times only, never titles). Access
tokens come from ``access_token`` (refresh-token handling lives with the
credential store); a 401/403 or ``invalid_grant`` means the owner must
reconnect."""

import hashlib
import hmac
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gvas.scheduling.core.sync import (
    BusyBlock,
    ExternalAccessRevokedError,
    ExternalEvent,
    WatchChannel,
)

FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"


class GoogleCalendarError(RuntimeError):
    """Google was unreachable or answered unreadably; retried next round."""


class _Busy(BaseModel):
    model_config = ConfigDict(extra="ignore")
    start: datetime
    end: datetime


class _Calendar(BaseModel):
    model_config = ConfigDict(extra="ignore")
    busy: list[_Busy] = []


class _FreeBusy(BaseModel):
    model_config = ConfigDict(extra="ignore")
    calendars: dict[str, _Calendar] = {}


class GoogleBusyCalendar:
    def __init__(
        self,
        client: httpx.AsyncClient,
        access_token: Callable[[str], Awaitable[str]],
        *,
        calendar_id: str = "primary",
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client = client
        self._access_token = access_token
        self._calendar_id = calendar_id
        self._timeout = timeout_seconds

    async def busy(
        self, credentials_ref: str, start: datetime, end: datetime
    ) -> Sequence[BusyBlock]:
        token = await self._access_token(credentials_ref)
        try:
            response = await self._client.post(
                FREEBUSY_URL,
                json={
                    "timeMin": start.isoformat(),
                    "timeMax": end.isoformat(),
                    "items": [{"id": self._calendar_id}],
                },
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
        except httpx.HTTPError as error:
            raise GoogleCalendarError("google calendar was unreachable") from error
        if response.status_code in (401, 403):
            raise ExternalAccessRevokedError()
        if response.status_code >= 400:
            raise GoogleCalendarError(f"google calendar returned http {response.status_code}")
        try:
            parsed = _FreeBusy.model_validate(response.json())
        except (ValueError, ValidationError) as error:
            raise GoogleCalendarError("google calendar returned an unreadable answer") from error
        calendar = parsed.calendars.get(self._calendar_id, _Calendar())
        return [
            BusyBlock(f"{item.start.isoformat()}/{item.end.isoformat()}", item.start, item.end)
            for item in calendar.busy
        ]


EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/{calendar}/events"


class GoogleVisitWriter:
    """Writes confirmed visits to the business's dedicated Google calendar
    (FS-22). The event id is derived from our event id, so a retry updates
    rather than duplicates, and cancelling deletes that one entry."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        access_token: Callable[[str], Awaitable[str]],
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client = client
        self._access_token = access_token
        self._timeout = timeout_seconds

    @staticmethod
    def google_event_id(event_id: str) -> str:
        # Google ids allow lowercase a-v and digits; a UUID's hex fits.
        return "gv" + event_id.replace("-", "").lower()

    async def _call(
        self, method: str, url: str, credentials_ref: str, body: dict[str, object] | None = None
    ) -> httpx.Response:
        token = await self._access_token(credentials_ref)
        try:
            response = await self._client.request(
                method,
                url,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
        except httpx.HTTPError as error:
            raise GoogleCalendarError("google calendar was unreachable") from error
        if response.status_code in (401, 403):
            raise ExternalAccessRevokedError()
        return response

    async def upsert(
        self,
        credentials_ref: str,
        calendar_id: str,
        *,
        event_id: str,
        start: datetime,
        end: datetime,
        summary: str,
    ) -> None:
        google_id = self.google_event_id(event_id)
        base = EVENTS_URL.format(calendar=calendar_id)
        body: dict[str, object] = {
            "id": google_id,
            "summary": summary,
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
        }
        response = await self._call("PUT", f"{base}/{google_id}", credentials_ref, body)
        if response.status_code == 404:
            response = await self._call("POST", base, credentials_ref, body)
        if response.status_code >= 400:
            raise GoogleCalendarError(f"google calendar returned http {response.status_code}")

    async def delete(self, credentials_ref: str, calendar_id: str, *, event_id: str) -> None:
        url = f"{EVENTS_URL.format(calendar=calendar_id)}/{self.google_event_id(event_id)}"
        response = await self._call("DELETE", url, credentials_ref)
        if response.status_code >= 400 and response.status_code not in (404, 410):
            raise GoogleCalendarError(f"google calendar returned http {response.status_code}")


CALENDAR_LIST_URL = "https://www.googleapis.com/calendar/v3/users/me/calendarList"
#: One household's calendars stay far below this; a runaway is cut off.
MAX_PAGES = 20


class _When(BaseModel):
    model_config = ConfigDict(extra="ignore")
    day: date | None = Field(default=None, alias="date")
    moment: datetime | None = Field(default=None, alias="dateTime")


class _Event(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    status: str = "confirmed"
    summary: str = ""
    location: str = ""
    description: str = ""
    start: _When
    end: _When


class _Page(BaseModel):
    model_config = ConfigDict(extra="ignore")
    items: list[dict[str, object]] = []
    nextPageToken: str | None = None  # noqa: N815


_RATE_LIMITS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"})


def _rate_limited(response: httpx.Response) -> bool:
    """Google answers a quota hit with 403 too; that one is retried, not a revoked grant."""
    try:
        errors = response.json()["error"]["errors"]
        return any(error.get("reason") in _RATE_LIMITS for error in errors)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


class GoogleEventsCalendar:
    """Reads a Google calendar's events (titles and dates) for read-only
    display, with repeats expanded by Google into one item each. Needs the
    ``calendar.events.readonly`` scope; lists calendars with
    ``calendar.calendarlist.readonly``."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        access_token: Callable[[str], Awaitable[str]],
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client = client
        self._access_token = access_token
        self._timeout = timeout_seconds

    async def _pages(self, url: str, token: str, params: dict[str, str]) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        page_token: str | None = None
        for _ in range(MAX_PAGES):
            query = dict(params, pageToken=page_token) if page_token else params
            try:
                response = await self._client.get(
                    url,
                    params=query,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=self._timeout,
                )
            except httpx.HTTPError as error:
                raise GoogleCalendarError("google calendar was unreachable") from error
            if response.status_code == 403 and _rate_limited(response):
                raise GoogleCalendarError("google calendar is rate limiting; retrying later")
            # 404: the calendar was deleted or is no longer shared.
            if response.status_code in (401, 403, 404):
                raise ExternalAccessRevokedError()
            if response.status_code >= 400:
                raise GoogleCalendarError(f"google calendar returned http {response.status_code}")
            try:
                page = _Page.model_validate(response.json())
            except (ValueError, ValidationError) as error:
                raise GoogleCalendarError(
                    "google calendar returned an unreadable answer"
                ) from error
            items.extend(page.items)
            page_token = page.nextPageToken
            if not page_token:
                return items
        raise GoogleCalendarError("google calendar returned too many pages")

    async def events(
        self, credentials_ref: str, calendar_id: str, start: datetime, end: datetime
    ) -> list[ExternalEvent]:
        token = await self._access_token(credentials_ref)
        raw = await self._pages(
            EVENTS_URL.format(calendar=quote(calendar_id, safe="")),
            token,
            {
                "singleEvents": "true",
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "maxResults": "2500",
                "fields": "items(id,status,summary,location,description,start,end),nextPageToken",
            },
        )
        events: list[ExternalEvent] = []
        for item in raw:
            try:
                event = _Event.model_validate(item)
            except ValidationError:
                continue
            if event.status == "cancelled":
                continue
            title = event.summary.strip() or "Busy"
            start_, end_ = event.start, event.end
            if start_.day is not None and end_.day is not None:
                events.append(
                    ExternalEvent(
                        event.id,
                        title,
                        True,
                        starts_on=start_.day,
                        ends_on=end_.day,
                        location=event.location.strip(),
                        description=event.description.strip(),
                    )  # fmt: skip
                )
            elif start_.moment is not None and end_.moment is not None:
                events.append(
                    ExternalEvent(
                        event.id,
                        title,
                        False,
                        starts_at=start_.moment,
                        ends_at=end_.moment,
                        location=event.location.strip(),
                        description=event.description.strip(),
                    )  # fmt: skip
                )
        return events

    async def calendars(self, access_token: str) -> list[tuple[str, str]]:
        """The signed-in account's calendars as (id, name) pairs, under the
        name the account sees (its own rename of a shared calendar) and
        under the calendar's own name when that differs."""

        raw = await self._pages(
            CALENDAR_LIST_URL,
            access_token,
            {
                "minAccessRole": "reader",
                "showHidden": "true",
                "fields": "items(id,summary,summaryOverride),nextPageToken",
            },
        )
        found: list[tuple[str, str]] = []
        for item in raw:
            calendar_id = item.get("id")
            if not isinstance(calendar_id, str):
                continue
            names = {
                name.strip()
                for name in (item.get("summaryOverride"), item.get("summary"))
                if isinstance(name, str) and name.strip()
            }
            found.extend((calendar_id, name) for name in sorted(names))
        return found


TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 (an address, not a secret)


class GoogleAccessTokens:
    """Turns a stored refresh token into a short-lived access token.
    ``invalid_grant`` (revoked, expired, password changed) means reconnect."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: Callable[[str], Awaitable[str]],
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client = client
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._timeout = timeout_seconds

    async def __call__(self, credentials_ref: str) -> str:
        refresh = await self._refresh_token(credentials_ref)
        try:
            response = await self._client.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                },
                timeout=self._timeout,
            )
        except httpx.HTTPError as error:
            raise GoogleCalendarError("google sign-in was unreachable") from error
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code in (400, 401) and body.get("error") == "invalid_grant":
            raise ExternalAccessRevokedError()
        token = body.get("access_token") if response.status_code < 400 else None
        if not isinstance(token, str) or not token:
            raise GoogleCalendarError(f"google sign-in returned http {response.status_code}")
        return token


WATCH_URL = "https://www.googleapis.com/calendar/v3/calendars/{calendar}/events/watch"
STOP_URL = "https://www.googleapis.com/calendar/v3/channels/stop"
WATCH_TTL = timedelta(days=7)


def channel_token(secret: str, channel_id: str) -> str:
    """The token Google echoes on every notice; proves the notice is for a
    channel we opened, without storing anything."""

    return hmac.new(secret.encode(), channel_id.encode(), hashlib.sha256).hexdigest()


def channel_token_ok(secret: str, channel_id: str, token: str) -> bool:
    return hmac.compare_digest(channel_token(secret, channel_id), token)


class GoogleChangeWatch:
    """Opens and closes Google change-notice channels on the owner's calendar."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        access_token: Callable[[str], Awaitable[str]],
        *,
        address: str,
        secret: str,
        calendar_id: str = "primary",
        ttl: timedelta = WATCH_TTL,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client = client
        self._access_token = access_token
        self._address = address
        self._secret = secret
        self._calendar_id = calendar_id
        self._ttl = ttl
        self._timeout = timeout_seconds

    async def _post(
        self, url: str, credentials_ref: str, body: dict[str, object]
    ) -> httpx.Response:
        token = await self._access_token(credentials_ref)
        try:
            response = await self._client.post(
                url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=self._timeout
            )
        except httpx.HTTPError as error:
            raise GoogleCalendarError("google calendar was unreachable") from error
        if response.status_code in (401, 403):
            raise ExternalAccessRevokedError()
        return response

    async def watch(self, credentials_ref: str, *, channel_id: str) -> WatchChannel:
        response = await self._post(
            WATCH_URL.format(calendar=self._calendar_id),
            credentials_ref,
            {
                "id": channel_id,
                "type": "web_hook",
                "address": self._address,
                "token": channel_token(self._secret, channel_id),
                "params": {"ttl": str(int(self._ttl.total_seconds()))},
            },
        )
        if response.status_code >= 400:
            raise GoogleCalendarError(f"google calendar returned http {response.status_code}")
        try:
            body = response.json()
            expires = datetime.fromtimestamp(int(body["expiration"]) / 1000, UTC)
            return WatchChannel(str(body["resourceId"]), expires)
        except (ValueError, KeyError, TypeError) as error:
            raise GoogleCalendarError("google calendar returned an unreadable answer") from error

    async def stop(self, credentials_ref: str, *, channel_id: str, resource_id: str) -> None:
        response = await self._post(
            STOP_URL, credentials_ref, {"id": channel_id, "resourceId": resource_id}
        )
        if response.status_code >= 400 and response.status_code != 404:
            raise GoogleCalendarError(f"google calendar returned http {response.status_code}")
