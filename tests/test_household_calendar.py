import base64
import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.config import GoogleCalendarSettings
from gvas.domain.owner import CalendarConnectError
from gvas.infrastructure.google_calendar import GoogleCalendarError, GoogleEventsCalendar
from gvas.infrastructure.household_google import HOUSEHOLD_SCOPES, HouseholdGoogleConnect
from gvas.interfaces.http.household import (
    create_household_display_router,
    create_household_google_router,
)
from gvas.scheduling.core.records import SchedulingExternalLinkRecord
from gvas.scheduling.core.sync import ExternalAccessRevokedError, ExternalEvent
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.records import HouseholdDisplayLinkRecord
from gvas.scheduling.household.rules import VACATION, WORKING, block_kind, block_title
from gvas.scheduling.household.screen import StatusTag, first_tag
from scheduling_fixtures import START, Clock, seed_business

KEY = base64.b64encode(bytes(range(32))).decode()
SETTINGS = GoogleCalendarSettings(
    _env_file=None,
    oauth_client_id="client",
    oauth_client_secret="secret",  # noqa: S106 (a test value)
    household_redirect_uri="https://api.example/v1/household/google/callback",
).model_copy(update={"token_key": KEY})


def test_title_rule() -> None:
    assert block_kind("Vacation: Tahoe", all_day=True, work_blocks=False) == VACATION
    assert block_kind("  vacation", all_day=True, work_blocks=False) == VACATION
    assert block_kind("WORKING", all_day=True, work_blocks=True) == WORKING
    assert block_kind("Working", all_day=True, work_blocks=False) is None
    assert block_kind("Emily's birthday", all_day=True, work_blocks=True) is None
    assert block_kind("Vacation call", all_day=False, work_blocks=False) is None
    for kind, detail in ((VACATION, "Tahoe"), (WORKING, ""), (VACATION, "")):
        assert block_kind(block_title(kind, detail), all_day=True, work_blocks=True) == kind


def test_any_form_of_work_is_a_work_block() -> None:
    for title in (
        "Work",
        "work trip",
        "Working Christmas",
        "Worked",
        "Shift",
        "Shift: nights",
        "Work-trip",
        "Workingman",
    ):
        assert block_kind(title, all_day=True, work_blocks=True) == WORKING, title
    for title in (
        "Workout",
        "Work dinner",
        "Work on the deck",
        "Shifting furniture",
        "Homework",
        "Night shift",
    ):
        assert block_kind(title, all_day=True, work_blocks=True) is None, title
    assert block_kind("Work", all_day=True, work_blocks=False) is None  # Family, Emily
    assert block_kind("Work", all_day=False, work_blocks=True) is None


def test_the_working_tag_reads_any_form_of_work() -> None:
    cam, emily = uuid4(), uuid4()
    working = StatusTag(uuid4(), "Working", "Working", cam, "#d0612a", True, True, 0)
    for title in ("Work", "Work trip", "Shift", "Working"):
        assert first_tag([working], title, cam) is working, title
    assert first_tag([working], "Work", emily) is None
    assert first_tag([working], "Workout", cam) is None
    other = StatusTag(uuid4(), "Gym", "Work", cam, "#4b5563", True, False, 0)
    assert first_tag([other], "Workout", cam) is other  # a tag of their own still reads its trigger


class FakeEvents:
    def __init__(self) -> None:
        self.by_calendar: dict[str, list[ExternalEvent]] = {}
        self.revoked: set[str] = set()

    async def events(
        self, credentials_ref: str, calendar_id: str, start: datetime, end: datetime
    ) -> list[ExternalEvent]:
        if calendar_id in self.revoked:
            raise ExternalAccessRevokedError()
        return self.by_calendar.get(calendar_id, [])


class Unused:
    async def busy(self, *_: object) -> list[object]:
        return []

    async def upsert(self, *_: object, **__: object) -> None:
        raise AssertionError("household links never write")

    async def delete(self, *_: object, **__: object) -> None:
        raise AssertionError("household links never write")


async def household(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> tuple[UUID, dict[str, UUID]]:
    business_id = await seed_business(factory, "household")
    calendar = HouseholdCalendar(factory, clock=clock)
    zone = "America/Los_Angeles"
    ids = {
        "Cam": await calendar.add_member(
            business_id, name="Cam", time_zone=zone, color="#1d6b8f", ring_rank=2,
            work_blocks=True,
        ),
        "Emily": await calendar.add_member(business_id, name="Emily", time_zone=zone, ring_rank=1),
        "Murphy": await calendar.add_member(
            business_id, name="Murphy", time_zone=zone, ring_rank=3
        ),
        "Family": await calendar.add_member(
            business_id, name="Family", time_zone=zone, is_group=True, ring_rank=0
        ),
    }  # fmt: skip
    async with factory() as session, session.begin():
        for name, resource_id in ids.items():
            session.add(
                SchedulingExternalLinkRecord(
                    id=resource_id, business_id=business_id, resource_id=resource_id,
                    provider="google", read_busy=False, write_events=False, read_events=True,
                    read_calendar_id=name.lower(), credentials_ref="family", status="active",
                    created_at=clock(),
                )
            )  # fmt: skip
    return business_id, ids


@pytest.mark.asyncio
async def test_copy_and_view_tag_blocks_and_order_rings(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, ids = await household(factory, clock)
    google = FakeEvents()
    google.by_calendar = {
        "cam": [
            ExternalEvent("w1", "Working", True, starts_on=date(2026, 10, 26),
                          ends_on=date(2026, 11, 2)),
            ExternalEvent("v1", "Vacation: Tahoe", True, starts_on=date(2026, 10, 30),
                          ends_on=date(2026, 11, 3)),
            ExternalEvent("l1", "Lunch with Sam", False,
                          starts_at=datetime(2026, 10, 27, 19, tzinfo=UTC),
                          ends_at=datetime(2026, 10, 27, 20, tzinfo=UTC)),
        ],
        "emily": [
            ExternalEvent("e1", "Working", True, starts_on=date(2026, 10, 27),
                          ends_on=date(2026, 10, 28)),
            ExternalEvent("bad", "Ends first", True, starts_on=date(2026, 10, 28),
                          ends_on=date(2026, 10, 27)),
        ],
        "family": [
            ExternalEvent("f1", "vacation", True, starts_on=date(2026, 10, 31),
                          ends_on=date(2026, 11, 1)),
            ExternalEvent("b1", "Emily's birthday", True, starts_on=date(2026, 10, 29),
                          ends_on=date(2026, 10, 30)),
        ],
    }  # fmt: skip
    result = await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    assert result.copied == 4 and result.failed == 0

    view = await HouseholdCalendar(factory, clock=clock).view(
        business_id, date(2026, 10, 25), date(2026, 11, 1)
    )
    assert [member.name for member in view.members] == ["Cam", "Emily", "Murphy", "Family"]
    blocks = {(event.title, event.member_id): event.block for event in view.events}
    assert blocks[("Working", ids["Cam"])] == WORKING
    assert blocks[("Working", ids["Emily"])] is None  # Emily has no work blocks
    assert blocks[("vacation", ids["Family"])] == VACATION
    assert blocks[("Emily's birthday", ids["Family"])] is None
    assert ("Ends first", ids["Emily"]) not in blocks
    lunch = next(event for event in view.events if event.title == "Lunch with Sam")
    assert lunch.start == datetime(2026, 10, 27, 19, tzinfo=UTC)
    assert isinstance(lunch.start, datetime) and lunch.start.hour == 12
    assert [(ring.member_id, ring.block) for ring in view.rings] == [
        (ids["Family"], VACATION), (ids["Emily"], VACATION), (ids["Cam"], VACATION),
        (ids["Murphy"], VACATION), (ids["Cam"], WORKING),
    ]  # fmt: skip
    assert view.synced_at == clock() and not view.stale and not view.needs_reconnect

    # A later copy replaces the earlier one; nothing older lingers.
    google.by_calendar["cam"] = []
    clock.advance(timedelta(minutes=5))
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    view = await HouseholdCalendar(factory, clock=clock).view(
        business_id, date(2026, 10, 25), date(2026, 11, 1)
    )
    assert all(event.member_id != ids["Cam"] for event in view.events)

    google.revoked.add("emily")
    clock.advance(timedelta(minutes=20))
    result = await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    assert result.reconnect == 1
    view = await HouseholdCalendar(factory, clock=clock).view(
        business_id, date(2026, 10, 25), date(2026, 11, 1)
    )
    assert view.needs_reconnect and view.stale

    other, _ = await household(factory, clock)
    assert all(
        event.member_id not in ids.values()
        for event in (
            await HouseholdCalendar(factory).view(other, START.date(), date(2026, 11, 1))
        ).events
    )
    with pytest.raises(ValueError, match="range"):
        await HouseholdCalendar(factory).view(business_id, date(2026, 10, 1), date(2026, 12, 31))


def _google(handler: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_google_events_are_read_as_dates_or_times() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "pageToken" not in request.url.params:
            return httpx.Response(200, json={"nextPageToken": "p2", "items": [
                {"id": "a", "summary": "Vacation: Tahoe",
                 "start": {"date": "2026-12-25"}, "end": {"date": "2027-01-01"}},
                {"id": "gone", "status": "cancelled", "start": {}, "end": {}},
            ]})  # fmt: skip
        return httpx.Response(200, json={"items": [
            {"id": "b", "start": {"dateTime": "2026-12-04T12:00:00-08:00"},
             "end": {"dateTime": "2026-12-04T13:00:00-08:00"}},
            {"id": "odd", "start": {"date": "2026-12-04"}},
        ]})  # fmt: skip

    async def token(_: str) -> str:
        return "access"

    async with _google(handler) as client:
        events = await GoogleEventsCalendar(client, token).events(
            "ref", "family@group.calendar.google.com", START, START + timedelta(days=30)
        )
    assert [(event.external_id, event.title, event.all_day) for event in events] == [
        ("a", "Vacation: Tahoe", True), ("b", "Busy", False),
    ]  # fmt: skip
    assert events[0].ends_on == date(2027, 1, 1)
    assert seen[0].url.params["singleEvents"] == "true"
    assert "family%40group.calendar.google.com" in str(seen[0].url)

    for status in (401, 404):
        async with _google(lambda _, status=status: httpx.Response(status)) as client:
            with pytest.raises(ExternalAccessRevokedError):
                await GoogleEventsCalendar(client, token).events("ref", "x", START, START)

    quota = {"error": {"errors": [{"reason": "rateLimitExceeded"}]}}
    async with _google(lambda _: httpx.Response(403, json=quota)) as client:
        with pytest.raises(GoogleCalendarError, match="rate limiting"):
            await GoogleEventsCalendar(client, token).events("ref", "x", START, START)
    async with _google(lambda _: httpx.Response(403)) as client:
        with pytest.raises(ExternalAccessRevokedError):
            await GoogleEventsCalendar(client, token).events("ref", "x", START, START)


@pytest.mark.asyncio
async def test_family_sign_in_links_each_calendar_by_name(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id = await seed_business(factory, "household")
    calendar = HouseholdCalendar(factory, clock=clock)
    for name in ("Cam", "Emily", "Murphy", "Family"):
        await calendar.add_member(business_id, name=name, time_zone="America/Los_Angeles")
    scope = " ".join(HOUSEHOLD_SCOPES)
    listed = [
        {"id": "cam-id", "summary": "cam"},
        {"id": "emily-id", "summary": "Emily's shared cal", "summaryOverride": "Emily "},
        {"id": "murphy-id", "summary": "Murphy"},
        {"id": "primary", "summary": "family@example.com"},
        {"id": "family-1", "summary": "Family"}, {"id": "family-2", "summary": "family"},
    ]  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            assert b"redirect_uri=https%3A%2F%2Fapi.example" in request.content
            return httpx.Response(
                200, json={"access_token": "a", "refresh_token": "r", "scope": scope}
            )
        return httpx.Response(200, json={"items": listed})

    async with _google(handler) as client:
        connect = HouseholdGoogleConnect(SETTINGS, client, factory, clock=clock)
        url = await connect.start_url(business_id)
        assert "calendar.events.readonly" in url and "calendar.app.created" not in url
        state = httpx.URL(url).params["state"]
        app = FastAPI()
        app.include_router(create_household_google_router(connect))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://api"
        ) as api:
            forged = await api.get(
                "/v1/household/google/callback", params={"code": "c", "state": state + "x"}
            )
            assert forged.status_code == 400
            page = await api.get(
                "/v1/household/google/callback", params={"code": "c", "state": state}
            )
    assert page.status_code == 200
    assert "Connected: Cam, Emily, Murphy." in page.text and "Family" in page.text
    async with factory() as session:
        links = list(await session.scalars(select(SchedulingExternalLinkRecord)))
    assert sorted(link.read_calendar_id or "" for link in links) == [
        "cam-id", "emily-id", "murphy-id",
    ]  # fmt: skip
    assert all(link.read_events and not link.read_busy and not link.write_events for link in links)
    assert all(link.refresh_token_sealed and "r" != link.refresh_token_sealed for link in links)
    assert json.dumps([link.last_sync_at for link in links]) == "[null, null, null]"

    # A later sign-in that can't see Murphy's calendar stops copying it.
    listed[:] = [item for item in listed if item["id"] != "murphy-id"]
    async with _google(handler) as client:
        connect = HouseholdGoogleConnect(SETTINGS, client, factory, clock=clock)
        result = await connect.finish(code="c", state=state)
    assert result.missing == ["Murphy", "Family"]
    async with factory() as session:
        links = list(await session.scalars(select(SchedulingExternalLinkRecord)))
    assert sorted(link.read_calendar_id or "" for link in links) == ["cam-id", "emily-id"]

    # Unticking the events box on Google's consent screen is refused.
    scope = HOUSEHOLD_SCOPES[1]
    async with _google(handler) as client:
        connect = HouseholdGoogleConnect(SETTINGS, client, factory, clock=clock)
        with pytest.raises(CalendarConnectError, match="both boxes"):
            await connect.finish(code="c", state=state)

    # One calendar whose own name and alias match two members links neither.
    scope = " ".join(HOUSEHOLD_SCOPES)
    listed[:] = [{"id": "z", "summary": "Cam", "summaryOverride": "Murphy"}]
    async with _google(handler) as client:
        connect = HouseholdGoogleConnect(SETTINGS, client, factory, clock=clock)
        result = await connect.finish(code="c", state=state)
    assert result.found == []


@pytest.mark.asyncio
async def test_display_key_opens_only_its_household_until_revoked(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, ids = await household(factory, clock)
    other_id, _ = await household(factory, clock)
    google = FakeEvents()
    google.by_calendar = {
        "cam": [ExternalEvent("w1", "working", True, starts_on=date(2026, 10, 26),
                              ends_on=date(2026, 11, 2))],
    }  # fmt: skip
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen iPad")
    async with factory() as session:
        stored = await session.get(HouseholdDisplayLinkRecord, issued.id)
    assert stored is not None and issued.token not in stored.token_hash

    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock)
        )
    )
    week = {"start": "2026-10-25", "end": "2026-11-01"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.get("/v1/household/display", params=week)).status_code == 401
        in_query = await api.get("/v1/household/display", params=week | {"key": issued.token})
        assert in_query.status_code == 401
        answer = await api.get(
            "/v1/household/display", params=week,
            headers={"Authorization": f"Bearer {issued.token}"},
        )  # fmt: skip
        assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
        body = answer.json()
        assert [m["name"] for m in body["members"]] == ["Cam", "Emily", "Murphy", "Family"]
        assert body["events"] == [
            {"id": body["events"][0]["id"], "member_id": str(ids["Cam"]), "title": "working",
             "all_day": True, "start": "2026-10-26", "end": "2026-11-02", "block": "working",
             "tag": body["events"][0]["tag"], "location": "", "notes": "", "editable": False,
             "ref": None},
        ]  # fmt: skip
        working = next(t for t in body["tags"] if t["id"] == body["events"][0]["tag"])
        assert working["trigger"] == "Working" and working["member_id"] == str(ids["Cam"])
        assert working["away"] and body["screen"]["night"] == "auto"
        assert body["rings"][0] == {"member_id": str(ids["Family"]), "block": "vacation"}
        too_long = await api.get(
            "/v1/household/display", params={"start": "2026-01-01", "end": "2026-12-31"},
            headers={"Authorization": f"Bearer {issued.token}"},
        )  # fmt: skip
        assert too_long.status_code == 422

        assert not await links.revoke(other_id, issued.id)
        assert await links.revoke(business_id, issued.id)
        gone = await api.get(
            "/v1/household/display", params=week,
            headers={"Authorization": f"Bearer {issued.token}"},
        )  # fmt: skip
        assert gone.status_code == 401 and gone.headers["www-authenticate"] == "Bearer"
    [listed] = await links.links(business_id)
    assert listed.revoked_at == clock() and listed.last_seen_at == clock()
    assert await links.links(other_id) == []


@pytest.mark.asyncio
async def test_pairing_code_swaps_once_for_a_key_within_30_minutes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, _ = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue_code(business_id, "Kitchen iPad")
    assert len(issued.token) == 9 and issued.token[4] == "-"
    assert await links.household(issued.token) is None
    assert await links.household(issued.token.replace("-", "")) is None

    ticks = [0.0]
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links,
            HouseholdCalendar(factory, clock=clock),
            HouseholdChores(factory, clock=clock),
            monotonic=lambda: ticks[0],
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:

        async def pair(code: str) -> httpx.Response:
            return await api.post("/v1/household/display/pair", json={"code": code})

        typed = f"  {issued.token.replace('-', '').lower()} "
        paired = await pair(typed)
        assert paired.status_code == 200 and paired.headers["cache-control"] == "no-store"
        token = paired.json()["token"]
        assert await links.household(token) == business_id
        again = await api.post("/v1/household/display/pair", json={"code": issued.token})
        assert again.status_code == 404
        assert (
            await api.post("/v1/household/display/pair", json={"code": "nope"})
        ).status_code == 404

        late = await links.issue_code(business_id, "Late")
        clock.advance(timedelta(minutes=31))
        assert (
            await api.post("/v1/household/display/pair", json={"code": late.token})
        ).status_code == 404
        revoked = await links.issue_code(business_id, "Revoked")
        assert await links.revoke(business_id, revoked.id)
        assert (await pair(revoked.token)).status_code == 404

        for _ in range(6):
            assert (await pair("WRONG-ONE")).status_code == 404
        fresh = await links.issue_code(business_id, "After misses")
        assert (await pair(fresh.token)).status_code == 429
        ticks[0] += 61
        assert (await pair(fresh.token)).status_code == 200
