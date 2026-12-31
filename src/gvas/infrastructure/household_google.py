"""The household's "Connect Google Calendar": the family account signs in
once (read-only), and each member's calendar is found by name and copied
for the counter display. Google sends the browser straight back to the
backend; the signed, expiring state is what proves which household it is."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.config import GoogleCalendarSettings
from gvas.domain.owner import CalendarConnectError
from gvas.infrastructure.calendar_credentials import CalendarTokenCipher, StoredRefreshTokens
from gvas.infrastructure.google_calendar import (
    EVENTS_URL,
    TOKEN_URL,
    GoogleEventsCalendar,
    GoogleVisitWriter,
)
from gvas.infrastructure.google_connect import AUTH_URL, OAuthState
from gvas.scheduling.core.records import SchedulingExternalEventRecord, SchedulingExternalLinkRecord
from gvas.scheduling.core.sync import ACTIVE, ExternalAccessRevokedError
from gvas.scheduling.household.calendar import HouseholdCalendar

HOUSEHOLD_SCOPES = (
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
)
#: Lets Mom Bot add events the family texts in. Asked for, not required: a
#: sign-in without it still copies the calendars, and adding says to reconnect.
ADD_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"
_NOT_SET_UP = "Google Calendar isn't set up for the household yet."
_REFUSED = "Google didn't accept the sign-in. Please try connecting again."

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConnectResult:
    found: list[str]
    missing: list[str]


class HouseholdGoogleConnect:
    def __init__(
        self,
        settings: GoogleCalendarSettings,
        client: httpx.AsyncClient,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        timeout_seconds: float = 10.0,
    ) -> None:
        self._settings = settings
        self._client = client
        self._sessions = session_factory
        self._clock = clock
        self._timeout = timeout_seconds
        self._household = HouseholdCalendar(session_factory, clock=clock)
        self._tokens = StoredRefreshTokens(session_factory, CalendarTokenCipher(settings.token_key))
        self._state = OAuthState(settings.token_key, b"gvas-household-oauth-state:", clock)

    def available(self) -> bool:
        return self._settings.is_configured and bool(self._settings.household_redirect_uri)

    async def start_url(self, business_id: UUID) -> str:
        if not self.available():
            raise CalendarConnectError(_NOT_SET_UP)
        if not await self._household.members(business_id):
            raise CalendarConnectError("Add the household's members first.")
        query = {
            "client_id": self._settings.oauth_client_id,
            "redirect_uri": self._settings.household_redirect_uri,
            "response_type": "code",
            "scope": " ".join((*HOUSEHOLD_SCOPES, ADD_EVENTS_SCOPE)),
            "access_type": "offline",
            "prompt": "consent",
            "state": self._state.make(business_id),
        }
        return f"{AUTH_URL}?{urlencode(query)}"

    async def finish(self, *, code: str, state: str) -> ConnectResult:
        if not self.available():
            raise CalendarConnectError(_NOT_SET_UP)
        business_id = self._state.business(state)
        members = await self._household.members(business_id)
        try:
            response = await self._client.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": self._settings.oauth_client_id,
                    "client_secret": self._settings.oauth_client_secret,
                    "redirect_uri": self._settings.household_redirect_uri,
                },
                timeout=self._timeout,
            )
            grant = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise CalendarConnectError(_REFUSED) from error
        if response.status_code >= 400 or not isinstance(grant, dict):
            raise CalendarConnectError(_REFUSED)
        refresh, access = grant.get("refresh_token"), grant.get("access_token")
        if not isinstance(refresh, str) or not refresh or not isinstance(access, str):
            raise CalendarConnectError(_REFUSED)
        granted = grant.get("scope")
        if not isinstance(granted, str) or not set(HOUSEHOLD_SCOPES) <= set(granted.split()):
            raise CalendarConnectError(
                "Google didn't allow reading the calendars. Please connect again and "
                "leave both boxes ticked."
            )

        async def _unused(_: str) -> str:
            return access

        reader = GoogleEventsCalendar(self._client, _unused, timeout_seconds=self._timeout)
        try:
            listed = await reader.calendars(access)
        except Exception as error:
            raise CalendarConnectError(_REFUSED) from error
        by_name: dict[str, set[str]] = {}
        for calendar_id, name in listed:
            by_name.setdefault(name.casefold(), set()).add(calendar_id)
        matched = {
            member.id: by_name.get(member.name.strip().casefold(), set()) for member in members
        }
        claims: dict[str, int] = {}
        for ids in matched.values():
            for calendar_id in ids:
                claims[calendar_id] = claims.get(calendar_id, 0) + 1
        found: list[str] = []
        missing: list[str] = []
        for member in members:
            matches = matched[member.id]
            # None, two calendars with this name, or a calendar that another
            # member's name also matches: don't guess.
            if len(matches) != 1 or claims[next(iter(matches))] > 1:
                await self._drop_link(business_id, member.id)
                missing.append(member.name)
                continue
            link_id = await self._upsert_link(business_id, member.id, matches.pop())
            await self._tokens.store(link_id, refresh)
            found.append(member.name)
        return ConnectResult(found, missing)

    async def _drop_link(self, business_id: UUID, resource_id: UUID) -> None:
        """A calendar the new sign-in can't see stops being copied (its copy
        goes with it) rather than being read under an older grant."""

        async with self._sessions() as session, session.begin():
            await session.execute(
                delete(SchedulingExternalLinkRecord).where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.resource_id == resource_id,
                    SchedulingExternalLinkRecord.provider == "google",
                    SchedulingExternalLinkRecord.read_events,
                )
            )

    async def _upsert_link(self, business_id: UUID, resource_id: UUID, calendar_id: str) -> UUID:
        async with self._sessions() as session, session.begin():
            link = await session.scalar(
                select(SchedulingExternalLinkRecord).where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.resource_id == resource_id,
                    SchedulingExternalLinkRecord.provider == "google",
                    SchedulingExternalLinkRecord.read_events,
                )
            )
            if link is None:
                link = SchedulingExternalLinkRecord(
                    id=uuid4(), business_id=business_id, resource_id=resource_id,
                    provider="google", read_busy=False, write_events=False,
                    read_events=True, created_at=self._clock(),
                )  # fmt: skip
                session.add(link)
            link.read_calendar_id = calendar_id
            link.status = ACTIVE
            link.last_sync_at = None
            return link.id


async def household_connect_url(
    settings: GoogleCalendarSettings,
    session_factory: async_sessionmaker[AsyncSession],
    business_id: UUID,
) -> str:
    """The sign-in address for the family account (the setup command)."""

    async with httpx.AsyncClient() as client:
        return await HouseholdGoogleConnect(settings, client, session_factory).start_url(
            business_id
        )


class HouseholdEventsUnavailableError(Exception):
    """An event can't be added; the message says what to do, in plain words."""


class HouseholdEventWriter:
    """Adds an event the family texted in to a member's calendar in Google
    (the Family calendar when no member is given). The next copy round brings
    it onto the counter screen. The event id comes from ours, so a retried add
    doesn't make a second event."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        session_factory: async_sessionmaker[AsyncSession],
        access_token: Callable[[str], Awaitable[str]],
        *,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._client = client
        self._sessions = session_factory
        self._access_token = access_token
        self._timeout = timeout_seconds
        self._household = HouseholdCalendar(session_factory)

    async def _family_link(self, business_id: UUID) -> tuple[str, str]:
        return await self._link(business_id, None)

    async def _link(self, business_id: UUID, member_id: UUID | None) -> tuple[str, str]:
        members = await self._household.members(business_id)
        if member_id is None:
            targets = [m.id for m in members if m.is_group]
            if not targets:
                raise HouseholdEventsUnavailableError("The household has no Family calendar.")
        else:
            targets = [m.id for m in members if m.id == member_id]
            if not targets:
                raise HouseholdEventsUnavailableError("That person isn't in this household.")
        async with self._sessions() as session:
            link = await session.scalar(
                select(SchedulingExternalLinkRecord).where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.resource_id == targets[0],
                    SchedulingExternalLinkRecord.provider == "google",
                    SchedulingExternalLinkRecord.read_events,
                )
            )
        if link is None or not link.credentials_ref or not link.read_calendar_id:
            raise HouseholdEventsUnavailableError(_RECONNECT)
        if link.status != ACTIVE:
            raise HouseholdEventsUnavailableError(_RECONNECT)
        return link.credentials_ref, link.read_calendar_id

    async def add(
        self,
        business_id: UUID,
        *,
        event_id: UUID,
        title: str,
        start: datetime | date,
        end: datetime | date,
        time_zone: str,
        member_id: UUID | None = None,
        location: str = "",
        description: str = "",
        recurrence: str = "",
    ) -> None:
        credentials_ref, calendar_id = await self._link(business_id, member_id)
        if isinstance(start, datetime) and isinstance(end, datetime):
            when: dict[str, object] = {
                "start": {"dateTime": start.isoformat(), "timeZone": time_zone},
                "end": {"dateTime": end.isoformat(), "timeZone": time_zone},
            }
        else:
            when = {"start": {"date": start.isoformat()}, "end": {"date": end.isoformat()}}
        body = {"id": GoogleVisitWriter.google_event_id(str(event_id)), "summary": title, **when}
        if location:
            body["location"] = location
        if description:
            body["description"] = description
        if recurrence:
            body["recurrence"] = [recurrence]
        try:
            token = await self._access_token(credentials_ref)
            response = await self._client.post(
                EVENTS_URL.format(calendar=quote(calendar_id, safe="")),
                json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
        except ExternalAccessRevokedError as error:
            raise HouseholdEventsUnavailableError(_RECONNECT) from error
        except httpx.HTTPError as error:
            raise HouseholdEventsUnavailableError(_TRY_LATER) from error
        if response.status_code in (401, 403):
            raise HouseholdEventsUnavailableError(_RECONNECT)
        # 409: this id is already there, from an earlier try of the same add.
        if response.status_code >= 400 and response.status_code != 409:
            raise HouseholdEventsUnavailableError(_TRY_LATER)
        # A yearly series comes in from Google as single dates, each its own to edit.
        if not recurrence:
            try:
                await self._copy_now(business_id, calendar_id, str(body["id"]), title, start, end,
                                     location, description)  # fmt: skip
            except Exception:
                logger.warning("couldn't put the new event on the screen yet", exc_info=True)
        await self._copy_soon(business_id, calendar_id)

    async def _copy_now(
        self, business_id: UUID, calendar_id: str, google_id: str, title: str,
        start: datetime | date, end: datetime | date, location: str, description: str,
    ) -> None:  # fmt: skip
        """Put the new event in the screen's copy at once, so the next refresh
        shows it; the next copy from Google replaces it with Google's."""

        timed = isinstance(start, datetime) and isinstance(end, datetime)
        async with self._sessions() as session, session.begin():
            for link in await session.scalars(
                select(SchedulingExternalLinkRecord).where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.read_calendar_id == calendar_id,
                    SchedulingExternalLinkRecord.read_events,
                )
            ):
                await session.execute(
                    delete(SchedulingExternalEventRecord).where(
                        SchedulingExternalEventRecord.link_id == link.id,
                        SchedulingExternalEventRecord.external_id == google_id,
                    )
                )
                session.add(
                    SchedulingExternalEventRecord(
                        id=uuid4(), link_id=link.id, external_id=google_id, title=title[:255],
                        all_day=not timed,
                        starts_on=None if timed else start, ends_on=None if timed else end,
                        starts_at=start if timed else None, ends_at=end if timed else None,
                        location=location[:1024] or None, description=description or None,
                    )
                )  # fmt: skip

    async def _copy_soon(self, business_id: UUID, calendar_id: str) -> None:
        """Copy this calendar to the screen next round, not in five minutes.
        Best effort: Google already has the change, and the 5-minute poll
        still brings it if this fails."""

        try:
            await self._mark_copy(business_id, calendar_id)
        except Exception:
            logger.warning("couldn't ask for an early copy; the poll will bring it", exc_info=True)

    async def _mark_copy(self, business_id: UUID, calendar_id: str) -> None:
        async with self._sessions() as session, session.begin():
            for link in await session.scalars(
                select(SchedulingExternalLinkRecord).where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.read_calendar_id == calendar_id,
                    SchedulingExternalLinkRecord.read_events,
                )
            ):
                link.sync_requested_at = datetime.now(UTC)

    async def delete(self, business_id: UUID, *, event_id: UUID, member_id: UUID | None) -> None:
        """Removes an event this app added (its id comes from ``event_id``)."""

        await self.remove(
            business_id, member_id=member_id,
            google_id=GoogleVisitWriter.google_event_id(str(event_id)),
        )  # fmt: skip

    async def change(
        self,
        business_id: UUID,
        *,
        member_id: UUID | None,
        google_id: str,
        title: str | None,
        start: datetime | date,
        end: datetime | date,
        time_zone: str,
        location: str | None,
        description: str | None,
    ) -> None:
        """Changes an event on a member's (or the Family) calendar in Google,
        so phones show the change too; a None field stays as it is."""

        credentials_ref, calendar_id = await self._link(business_id, member_id)
        if isinstance(start, datetime) and isinstance(end, datetime):
            when: dict[str, object] = {
                "start": {"dateTime": start.isoformat(), "timeZone": time_zone, "date": None},
                "end": {"dateTime": end.isoformat(), "timeZone": time_zone, "date": None},
            }
        else:
            when = {
                "start": {"date": start.isoformat(), "dateTime": None},
                "end": {"date": end.isoformat(), "dateTime": None},
            }
        fields = {"summary": title, "location": location, "description": description}
        body = {**{k: v for k, v in fields.items() if v is not None}, **when}
        try:
            token = await self._access_token(credentials_ref)
            response = await self._client.patch(
                EVENTS_URL.format(calendar=quote(calendar_id, safe=""))
                + f"/{quote(google_id, safe='')}",
                json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
        except ExternalAccessRevokedError as error:
            raise HouseholdEventsUnavailableError(_RECONNECT) from error
        except httpx.HTTPError as error:
            raise HouseholdEventsUnavailableError(_TRY_LATER) from error
        if response.status_code in (401, 403):
            raise HouseholdEventsUnavailableError(_RECONNECT)
        if response.status_code in (404, 410):
            raise HouseholdEventsUnavailableError("That event isn't in Google any more.")
        if response.status_code >= 400:
            raise HouseholdEventsUnavailableError(_TRY_LATER)
        await self._copy_soon(business_id, calendar_id)

    async def others(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> bool:
        """Someone else is on the event: guests besides this calendar, or an
        organizer who isn't it. True when Google can't be read (ask first)."""

        credentials_ref, calendar_id = await self._link(business_id, member_id)
        try:
            token = await self._access_token(credentials_ref)
            response = await self._client.get(
                EVENTS_URL.format(calendar=quote(calendar_id, safe=""))
                + f"/{quote(google_id, safe='')}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
        except Exception:
            return True
        if response.status_code >= 400:
            return True
        event = response.json()
        organizer = event.get("organizer") or {}
        if organizer and not organizer.get("self"):
            return True
        return any(not guest.get("self") for guest in event.get("attendees") or ())

    async def remove(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> None:
        """Deletes an event from a member's (or the Family) calendar in Google.
        Google keeps it in the calendar's trash for 30 days."""

        credentials_ref, calendar_id = await self._link(business_id, member_id)
        try:
            token = await self._access_token(credentials_ref)
            response = await self._client.delete(
                EVENTS_URL.format(calendar=quote(calendar_id, safe=""))
                + f"/{quote(google_id, safe='')}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            )
        except ExternalAccessRevokedError as error:
            raise HouseholdEventsUnavailableError(_RECONNECT) from error
        except httpx.HTTPError as error:
            raise HouseholdEventsUnavailableError(_TRY_LATER) from error
        if response.status_code in (401, 403):
            raise HouseholdEventsUnavailableError(_RECONNECT)
        # 404/410: already gone.
        if response.status_code >= 400 and response.status_code not in (404, 410):
            raise HouseholdEventsUnavailableError(_TRY_LATER)
        try:
            async with self._sessions() as session, session.begin():
                links = select(SchedulingExternalLinkRecord.id).where(
                    SchedulingExternalLinkRecord.business_id == business_id,
                    SchedulingExternalLinkRecord.read_calendar_id == calendar_id,
                )
                await session.execute(
                    delete(SchedulingExternalEventRecord).where(
                        SchedulingExternalEventRecord.link_id.in_(links),
                        SchedulingExternalEventRecord.external_id == google_id,
                    )
                )
        except Exception:
            logger.warning("couldn't take the event off the screen yet", exc_info=True)
        await self._copy_soon(business_id, calendar_id)


_RECONNECT = (
    "Google isn't letting me add events yet. Sign the family account in again "
    "with the connect link and allow adding events."
)
_TRY_LATER = "Google didn't take the event. Please try again in a few minutes."
