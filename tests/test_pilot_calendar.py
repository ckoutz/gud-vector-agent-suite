"""Oma's own calendar for pilot families: events kept in Oma's database (no
Google) show on the family's screen, Oma adds and deletes them after YES,
the morning summary reads them, and no family reaches another's. Cameron's
household keeps Google and its own editable names."""

import base64
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import MomBotReadTools, mom_bot_change_tools
from gvas.composition.pilot import PILOT_PROMPT, PILOT_READ_TOOLS, oma_words
from gvas.composition.production import _editable, _household_events
from gvas.config import GoogleCalendarSettings, HouseholdScreenSettings, PilotSettings
from gvas.infrastructure.household_google import (
    HouseholdEventsUnavailableError,
    HouseholdEventWriter,
)
from gvas.interfaces.http.household import create_household_display_router
from gvas.pilot.calendar import PilotEventWriter
from gvas.pilot.families import PilotFamilies
from gvas.scheduling.core.records import SchedulingExternalLinkRecord
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.calendar import EVENT_TEXT, OMA_CALENDAR, HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import HouseholdDisplayEvents
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.reminders import EVERYONE
from scheduling_fixtures import Clock, seed_business
from test_household_calendar import FakeEvents, Unused

ZONE = "America/Los_Angeles"
LA = ZoneInfo(ZONE)
SATURDAY = date(2026, 12, 5)
WEEK = {"start": "2026-11-29", "end": "2026-12-06"}


async def pilot_family(
    factory: async_sessionmaker[AsyncSession], clock: Clock, word: str
) -> dict[str, UUID]:
    families = PilotFamilies(factory, clock=clock)
    invite = await families.invite(f"{word} family")
    person = await HouseholdCalendar(factory, clock=clock).add_member(
        invite.business_id, name=f"{word}kid", time_zone=ZONE, color="#2266aa"
    )
    await families.open_calendars(invite.business_id)
    view = await HouseholdCalendar(factory, clock=clock).view(
        invite.business_id, SATURDAY, SATURDAY + timedelta(days=1)
    )
    [group] = [m.id for m in view.members if m.is_group]
    return {"household": invite.business_id, "person": person, "group": group}


def household(family: dict[str, UUID]) -> Any:
    return SimpleNamespace(business_id=family["household"], timezone=ZONE)


def screen(factory: async_sessionmaker[AsyncSession], clock: Clock) -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            HouseholdDisplayLinks(factory, clock=clock),
            HouseholdCalendar(factory, clock=clock),
            HouseholdChores(factory, clock=clock),
            display_events=HouseholdDisplayEvents(
                factory, PilotEventWriter(factory, clock=clock), clock=clock
            ),
            editable_members=frozenset({EVERYONE}),
            clock=clock,
        )
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api")


async def titles(
    factory: async_sessionmaker[AsyncSession], clock: Clock, family: dict[str, UUID]
) -> list[str]:
    view = await HouseholdCalendar(factory, clock=clock).view(
        family["household"], date(2026, 11, 29), date(2027, 1, 31)
    )
    return sorted(e.title for e in view.events)


@pytest.mark.asyncio
async def test_each_familys_own_events_show_on_its_screen_and_nowhere_else(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    alpha, bravo = (
        await pilot_family(factory, clock, "alpha"),
        await pilot_family(factory, clock, "bravo"),
    )
    writer = PilotEventWriter(factory, clock=clock)
    nine = datetime(2026, 12, 5, 9, tzinfo=LA)
    for word, family in (("alpha", alpha), ("bravo", bravo)):
        await writer.add(
            family["household"], event_id=uuid4(), title=f"{word} soccer", start=nine,
            end=nine + timedelta(hours=1), time_zone=ZONE, member_id=family["person"],
        )  # fmt: skip

    view = await HouseholdCalendar(factory, clock=clock).view(
        alpha["household"], date(2026, 11, 29), date(2026, 12, 6)
    )
    [soccer] = view.events
    assert (soccer.title, soccer.member_id, soccer.start) == ("alpha soccer", alpha["person"], nine)
    assert view.stale is False and view.needs_reconnect is False
    assert {m.name for m in view.members} == {"alphakid", "Family"}

    links = HouseholdDisplayLinks(factory, clock=clock)
    key = (await links.issue(alpha["household"], "alpha iPad")).token
    async with screen(factory, clock) as api:
        seen = await api.get(
            "/v1/household/display", params=WEEK, headers={"Authorization": f"Bearer {key}"}
        )
    assert seen.status_code == 200
    body = seen.json()
    [event] = body["events"]
    assert event["title"] == "alpha soccer" and event["editable"] and event["ref"]
    assert body["stale"] is False and body["needs_reconnect"] is False
    assert "bravo" not in seen.text.casefold()


@pytest.mark.asyncio
async def test_the_screen_adds_edits_and_deletes_and_another_family_cannot(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    alpha, bravo = (
        await pilot_family(factory, clock, "alpha"),
        await pilot_family(factory, clock, "bravo"),
    )
    links = HouseholdDisplayLinks(factory, clock=clock)
    as_alpha = {"Authorization": f"Bearer {(await links.issue(alpha['household'], 'a')).token}"}
    as_bravo = {"Authorization": f"Bearer {(await links.issue(bravo['household'], 'b')).token}"}
    async with screen(factory, clock) as api:
        made = await api.post(
            "/v1/household/display/events", headers=as_alpha,
            json={"title": "Piano", "day": "2026-12-03", "time": "16:00",
                  "member_id": str(alpha["person"])},
        )  # fmt: skip
        assert made.status_code == 201
        [event] = (await api.get("/v1/household/display", params=WEEK, headers=as_alpha)).json()[
            "events"
        ]
        ref = event["ref"]
        edit = {"member_id": str(alpha["person"]), "ref": ref, "title": "Piano lesson",
                "day": "2026-12-04", "time": "17:00", "minutes": 45}  # fmt: skip

        # Bravo's screen reaches neither Alpha's person nor, by its own, Alpha's event.
        assert (await api.post("/v1/household/display/events/edit", headers=as_bravo,
                               json=edit)).status_code >= 400  # fmt: skip
        theirs = {**edit, "member_id": str(bravo["person"])}
        assert (await api.post("/v1/household/display/events/edit", headers=as_bravo,
                               json=theirs)).status_code >= 400  # fmt: skip
        gone = {"member_id": str(bravo["group"]), "ref": ref}
        assert (await api.post("/v1/household/display/events/delete", headers=as_bravo,
                               json=gone)).status_code >= 400  # fmt: skip
        assert await titles(factory, clock, alpha) == ["Piano"]

        changed = await api.post("/v1/household/display/events/edit", headers=as_alpha, json=edit)
        assert changed.status_code == 200
        view = await HouseholdCalendar(factory, clock=clock).view(
            alpha["household"], date(2026, 11, 29), date(2026, 12, 6)
        )
        [moved] = view.events
        assert moved.title == "Piano lesson"
        assert (moved.start, moved.end) == (
            datetime(2026, 12, 4, 17, tzinfo=LA), datetime(2026, 12, 4, 17, 45, tzinfo=LA),
        )  # fmt: skip

        deleted = await api.post(
            "/v1/household/display/events/delete", headers=as_alpha,
            json={"member_id": str(alpha["person"]), "ref": ref},
        )  # fmt: skip
        assert deleted.status_code == 204
    assert await titles(factory, clock, alpha) == []


@pytest.mark.asyncio
async def test_oma_adds_and_deletes_after_yes_and_the_morning_summary_reads_them(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    alpha, bravo = (
        await pilot_family(factory, clock, "alpha"),
        await pilot_family(factory, clock, "bravo"),
    )
    writer = PilotEventWriter(factory, clock=clock)
    tools = {
        tool.spec.name: tool
        for tool in oma_words(True).changes(
            mom_bot_change_tools(
                factory,
                events=writer,
                display_events=HouseholdDisplayEvents(factory, writer, clock=clock),
                editable=frozenset({EVERYONE}),
                now=clock,
            )  # fmt: skip
        )
    }
    add, cancel = tools["change_add_event"], tools["change_cancel_events"]
    plan = await add.prepare(household(alpha), {"title": "Soccer", "start": "2026-12-05T09:00"})
    assert plan.summary == 'Add "Soccer" to the Family calendar, Sat Dec 5, 9:00 AM to 10:00 AM?'
    assert await titles(factory, clock, alpha) == []  # nothing before YES
    assert "Google" not in await add.apply(household(alpha), plan.arguments)
    assert await titles(factory, clock, alpha) == ["Soccer"]
    assert await titles(factory, clock, bravo) == []

    clock.now = datetime(2026, 12, 5, 7, tzinfo=LA)
    morning = await HouseholdMorning(factory, clock=clock).summary(alpha["household"])
    assert "Today: 9 AM Soccer (Family)" in morning
    assert "Soccer" not in await HouseholdMorning(factory, clock=clock).summary(bravo["household"])

    # Bravo's Oma can't find Alpha's event to delete.
    with pytest.raises(Exception):  # noqa: B017, PT011
        await cancel.prepare(household(bravo), {"title": "soccer", "day": "2026-12-05"})
    plan = await cancel.prepare(household(alpha), {"title": "soccer", "day": "2026-12-05"})
    assert "Google" not in plan.summary and "Soccer" in plan.summary
    reply = await cancel.apply(household(alpha), plan.arguments)
    assert reply == 'Deleted 1: "Soccer" (Family, Sat Dec 5, 9:00 AM to 10:00 AM).'
    assert await titles(factory, clock, alpha) == []

    # A family's own title is shown as typed, even with "Google" in it.
    plan = await add.prepare(
        household(alpha), {"title": "Pickup from Google", "start": "2026-12-05T15:00"}
    )
    await add.apply(household(alpha), plan.arguments)
    plan = await cancel.prepare(household(alpha), {"title": "pickup", "day": "2026-12-05"})
    assert plan.summary == 'Delete "Pickup from Google" (Family, Sat Dec 5, 3:00 PM to 4:00 PM)?'


@pytest.mark.asyncio
async def test_yearly_dates_repeat_and_one_add_is_kept_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    alpha = await pilot_family(factory, clock, "alpha")
    writer = PilotEventWriter(factory, clock=clock)
    birthday = uuid4()
    for _ in range(2):  # a retry replaces the first try
        await writer.add(
            alpha["household"], event_id=birthday, title="Gran's birthday",
            start=date(2026, 12, 20), end=date(2026, 12, 21), time_zone=ZONE,
            recurrence="RRULE:FREQ=YEARLY",
        )  # fmt: skip
    calendar = HouseholdCalendar(factory, clock=clock)
    for year in (2026, 2027, 2035):
        view = await calendar.view(alpha["household"], date(year, 12, 1), date(year, 12, 31))
        assert [(e.title, e.start) for e in view.events] == [
            ("Gran's birthday", date(year, 12, 20))
        ]
    with pytest.raises(HouseholdEventsUnavailableError):
        await writer.add(
            alpha["household"], event_id=uuid4(), title="Lessons",
            start=datetime(2026, 12, 2, 9, tzinfo=LA), end=datetime(2026, 12, 2, 10, tzinfo=LA),
            time_zone=ZONE, recurrence="RRULE:FREQ=WEEKLY",
        )  # fmt: skip
    await writer.delete(alpha["household"], event_id=birthday, member_id=None)
    assert await titles(factory, clock, alpha) == []


@pytest.mark.asyncio
async def test_only_a_pilot_family_gets_an_oma_calendar_and_the_copy_job_skips_it(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    home = await seed_business(factory, "household")
    cam = await HouseholdCalendar(factory, clock=clock).add_member(home, name="Cam", time_zone=ZONE)
    writer = PilotEventWriter(factory, clock=clock)
    with pytest.raises(HouseholdEventsUnavailableError, match="only for pilot families"):
        await writer.add(
            home, event_id=uuid4(), title="x", start=SATURDAY,
            end=SATURDAY + timedelta(days=1), time_zone=ZONE, member_id=cam,
        )  # fmt: skip
    with pytest.raises(HouseholdEventsUnavailableError):
        await writer.open(home)
    async with factory() as session:
        assert await session.scalar(
            select(func.count()).select_from(SchedulingExternalLinkRecord).where(
                SchedulingExternalLinkRecord.business_id == home
            )
        ) == 0  # fmt: skip

    alpha = await pilot_family(factory, clock, "alpha")
    await writer.add(
        alpha["household"], event_id=uuid4(), title="Recital", start=SATURDAY,
        end=SATURDAY + timedelta(days=1), time_zone=ZONE,
    )  # fmt: skip
    clock.now += timedelta(hours=3)
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=FakeEvents())  # type: ignore[arg-type]
    assert await titles(factory, clock, alpha) == ["Recital"]
    async with factory() as session:
        links = list(await session.scalars(
            select(SchedulingExternalLinkRecord).where(
                SchedulingExternalLinkRecord.business_id == alpha["household"]
            )
        ))  # fmt: skip
    assert {(link.provider, link.status) for link in links} == {(OMA_CALENDAR, "local")}
    view = await HouseholdCalendar(factory, clock=clock).view(
        alpha["household"], SATURDAY, SATURDAY + timedelta(days=1)
    )
    assert view.stale is False


@pytest.mark.asyncio
async def test_the_household_keeps_google_and_can_never_get_the_oma_calendar(
    monkeypatch: pytest.MonkeyPatch,
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    monkeypatch.setenv("GVAS_GOOGLE_OAUTH_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("GVAS_GOOGLE_OAUTH_CLIENT_SECRET", "not-a-secret")
    monkeypatch.setenv("GVAS_CALENDAR_TOKEN_KEY", base64.b64encode(b"k" * 32).decode())
    monkeypatch.delenv("GVAS_PILOT_ENABLED", raising=False)
    google = GoogleCalendarSettings(_env_file=None)
    home: Any = SimpleNamespace(pilot=PilotSettings(_env_file=None), google=google)
    async with httpx.AsyncClient() as client:
        writer = _household_events(home, client, postgres_session_factory)
        assert isinstance(writer, HouseholdEventWriter)
        assert _editable(home) == HouseholdScreenSettings().editable
        assert EVERYONE not in _editable(home)

        monkeypatch.setenv("GVAS_PILOT_ENABLED", "1")
        pilot: Any = SimpleNamespace(pilot=PilotSettings(_env_file=None), google=google)
        assert isinstance(
            _household_events(pilot, client, postgres_session_factory), PilotEventWriter
        )
        assert _editable(pilot) == {EVERYONE}


def test_pilot_oma_never_says_google() -> None:
    changes = oma_words(True).changes(tuple(mom_bot_change_tools(None)))  # type: ignore[arg-type]
    words = " ".join(
        [PILOT_PROMPT, *(t.description for t in PILOT_READ_TOOLS),
         *(c.spec.description for c in changes)]
    )  # fmt: skip
    assert "Google" not in words


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [False, True])
async def test_find_searches_titles_by_word_a_year_ahead(
    postgres_session_factory: async_sessionmaker[AsyncSession], index: bool
) -> None:
    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 29, 17, tzinfo=LA))
    alpha = await pilot_family(factory, clock, "alpha")
    writer = PilotEventWriter(factory, clock=clock)
    for title, start, end in (
        ("Casey and Jordan's wedding", datetime(2027, 5, 8, 16, tzinfo=LA),
         datetime(2027, 5, 8, 21, tzinfo=LA)),
        ("Jordan's bachelor party", date(2027, 3, 18), date(2027, 3, 22)),
        ("Jordana's birthday", date(2027, 3, 18), date(2027, 3, 19)),
        ("Wedding next year", date(2028, 1, 15), date(2028, 1, 16)),
        ("Zoë's party", date(2027, 6, 1), date(2027, 6, 2)),
    ):  # fmt: skip
        await writer.add(
            alpha["household"], event_id=uuid4(), title=title, start=start, end=end,
            time_zone=ZONE,
        )  # fmt: skip
    oma = MomBotReadTools(factory, now=clock, calendar_index=index)

    async def find(words: str) -> tuple[str, list[str]]:
        found = await oma.run(household(alpha), "calendar", {"find": words, "days": None})
        return found["matched"], [e["calendar_wrote"] for e in found["events"]]

    wedding = "Casey and Jordan's wedding"
    for words in ("Jordan's wedding", "the wedding", "next wedding", "Casey's wedding", "WEDDINGS"):
        assert await find(words) == ("all the words", [wedding])
    assert await find("Jordan") == ("all the words", ["Jordan's bachelor party", wedding])
    assert await find("Riley's wedding") == ("some of the words", [wedding])
    assert await find("Riley") == ("nothing", [])
    assert await find("zoë") == ("all the words", ["Zoë's party"])
    # Soonest first, timed and all-day alike; repeats of one title all show.
    await writer.add(
        alpha["household"], event_id=uuid4(), title="Jordan's wedding brunch",
        start=date(2027, 5, 9), end=date(2027, 5, 10), time_zone=ZONE,
    )  # fmt: skip
    await writer.add(
        alpha["household"], event_id=uuid4(), title="Jordan's wedding brunch",
        start=date(2027, 5, 9), end=date(2027, 5, 10), time_zone=ZONE,
    )  # fmt: skip
    assert await find("Jordan wedding") == (
        "all the words",
        [wedding, "Jordan's wedding brunch", "Jordan's wedding brunch"],
    )
    found = await oma.run(household(alpha), "calendar", {"find": "wedding"})
    assert found["events"][0]["when"] == "Sat May 8, 4:00 PM to 9:00 PM"
    assert found["complete"] == "Searched Tue Dec 29, 2026 through Wed Dec 29, 2027, soonest first."


def test_the_word_index_covers_exactly_what_the_search_reads() -> None:
    from importlib import import_module

    migration = import_module("gvas.infrastructure.migrations.versions.0088_calendar_word_index")
    assert migration.EVENT_TEXT == EVENT_TEXT


@pytest.mark.asyncio
async def test_the_word_index_gives_the_same_answers_as_reading_every_page(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Made-up events over two years, every kind of question: the index finds
    exactly what a year of calendar pages finds, in the same order."""

    factory, clock = postgres_session_factory, Clock(datetime(2026, 12, 29, 17, tzinfo=LA))
    alpha = await pilot_family(factory, clock, "alpha")
    writer = PilotEventWriter(factory, clock=clock)
    names = ["Casey", "Jordan", "Riley", "Zo\u00eb", "Sam", "Avery's", "O\u2019Neil"]
    kinds = [
        "wedding",
        "Weddings",
        "dentist",
        "soccer practice",
        "birthday",
        "bachelor party",
        "vet (Biscuit)",
        "school_play",
        "50% off sale",
        "trip to Palm Springs",
        "ΟΔΟΣ walk",
    ]
    for n in range(160):
        title = f"{names[n % len(names)]} {kinds[n * 3 % len(kinds)]}"
        day = date(2026, 11, 1) + timedelta(days=n * 37 % 800)
        if n % 3:
            start: date | datetime = day
            end: date | datetime = day + timedelta(days=(1, 1, 3)[n % 4 % 3])
        else:
            start = datetime.combine(day, time(7 + n % 14), LA)
            end = start + timedelta(hours=(1, 2, 30)[n % 5 % 3])
        await writer.add(
            alpha["household"], event_id=uuid4(), title=title, start=start, end=end,
            time_zone=ZONE,
        )  # fmt: skip
    async with factory() as session, session.begin():
        await session.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await session.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_scheduling_external_events_words"
                f" ON scheduling_external_events USING gin (({EVENT_TEXT}) gin_trgm_ops)"
            )
        )
    pages = MomBotReadTools(factory, now=clock)
    index = MomBotReadTools(factory, now=clock, calendar_index=True)
    asks = [
        *names,
        *kinds,
        "Jordan's wedding",
        "the wedding",
        "next wedding",
        "WEDDINGS",
        "Kyle",
        "zoe",
        "o'neil",
        "school play",
        "50%",
        "palm",
        "Riley soccer",
        "_",
        "Avery's dentist",
        "biscuit",
        "trip",
        "party",
        "οδος",
        "ΟΔΟΣ",
    ]
    for words in asks:
        for first in ("", "2026-11-15", "2027-06-01", "2027-12-31"):
            ask = {"find": words, "start_day": first}
            assert await index.run(household(alpha), "calendar", ask) == await pages.run(
                household(alpha), "calendar", ask
            ), ask
