from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.core.records import SchedulingResourceRecord
from gvas.scheduling.core.sync import ExternalEvent
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.records import HouseholdScreenChangeRecord
from gvas.scheduling.household.screen import HouseholdScreen, ScreenError, ScreenValues
from scheduling_fixtures import Clock
from test_household_calendar import FakeEvents, Unused, household

WEEK = {"start": "2026-10-25", "end": "2026-11-01"}


@pytest.mark.asyncio
async def test_first_tags_match_todays_rings_and_new_tags_fill_the_day(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, ids = await household(factory, clock)
    screen = HouseholdScreen(factory, clock=clock)
    tags = await screen.tags(business_id)
    assert [(t.name, t.member_id, t.away) for t in tags] == [
        ("Vacation", ids["Family"], False), ("Vacation", ids["Emily"], False),
        ("Vacation", ids["Cam"], False), ("Vacation", ids["Murphy"], False),
        ("Working", ids["Cam"], True),
    ]  # fmt: skip
    assert await screen.tags(business_id) == tags  # made once

    links = HouseholdDisplayLinks(factory, clock=clock)
    link = (await links.issue(business_id, "Kitchen")).id
    trip = await screen.add_tag(
        business_id, name="Trip", trigger="Trip", member_id=None, color="#2f7d4f",
        away=True, link_id=link, by="Kitchen",
    )  # fmt: skip
    sick = await screen.add_tag(
        business_id, name="Sick", trigger="Sick", member_id=ids["Emily"], color="#7a2445",
        away=False, link_id=link, by="Kitchen",
    )  # fmt: skip
    google = FakeEvents()
    google.by_calendar = {
        "family": [ExternalEvent("t1", "Trip: Tahoe", True, starts_on=date(2026, 10, 27),
                                 ends_on=date(2026, 10, 29))],
        "cam": [ExternalEvent("s1", "Sick day", True, starts_on=date(2026, 10, 27),
                              ends_on=date(2026, 10, 28))],
        "emily": [ExternalEvent("s2", "sick", True, starts_on=date(2026, 10, 27),
                                ends_on=date(2026, 10, 28))],
    }  # fmt: skip
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    view = await HouseholdCalendar(factory, clock=clock).view(
        business_id, date(2026, 10, 25), date(2026, 11, 1)
    )
    tagged = {e.title: (e.tag, e.away) for e in view.events}
    assert tagged["Trip: Tahoe"] == (trip.id, True)
    assert tagged["Sick day"] == (None, False)  # Sick reads Emily's calendar only
    assert tagged["sick"] == (sick.id, False)

    await screen.edit_tag(
        business_id, trip.id, name="Trip", trigger="Trip", member_id=None, color="#2f7d4f",
        enabled=False, away=True, link_id=link, by="Kitchen",
    )  # fmt: skip
    view = await HouseholdCalendar(factory, clock=clock).view(
        business_id, date(2026, 10, 25), date(2026, 11, 1)
    )
    assert next(e for e in view.events if e.title == "Trip: Tahoe").tag is None

    with pytest.raises(ScreenError, match="colours"):
        await screen.add_tag(business_id, name="Off", trigger="Off", member_id=None,
                             color="#123456", away=False, link_id=link, by="Kitchen")  # fmt: skip
    with pytest.raises(ScreenError, match="1 to 40"):
        await screen.add_tag(business_id, name=" ", trigger="Off", member_id=None,
                             color="#2f7d4f", away=False, link_id=link, by="Kitchen")  # fmt: skip
    other, other_ids = await household(factory, clock)
    with pytest.raises(ScreenError, match="household"):
        await screen.add_tag(business_id, name="Off", trigger="Off",
                             member_id=other_ids["Cam"], color="#2f7d4f", away=False,
                             link_id=link, by="Kitchen")  # fmt: skip
    with pytest.raises(ScreenError, match="isn't on this screen"):
        await screen.edit_tag(other, trip.id, name="Trip", trigger="Trip", member_id=None,
                              color="#2f7d4f", enabled=True, away=True, link_id=link,
                              by="Kitchen")  # fmt: skip
    logged = {what for _, _, what in await screen.changes(business_id)}
    assert logged == {
        'Status tag "Trip" is now "Trip" (Trip, everyone, green, off, away for chores)',
        'Added status tag "Sick" (Sick, Emily, berry)',
        'Added status tag "Trip" (Trip, everyone, green)',
    }


@pytest.mark.asyncio
async def test_settings_are_per_screen_logged_and_only_change_the_screen(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, ids = await household(factory, clock)
    other_id, other_ids = await household(factory, clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    kitchen = await links.issue(business_id, "Kitchen")
    hall = await links.issue(business_id, "Hall")
    elsewhere = await links.issue(other_id, "Theirs")
    now = [0.0]
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=HouseholdScreen(factory, clock=clock), changes_per_hour=8,
            monotonic=lambda: now[0],
        )
    )  # fmt: skip

    def key(issued) -> dict[str, str]:  # type: ignore[no-untyped-def]
        return {"Authorization": f"Bearer {issued.token}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.get("/v1/household/display/settings")).status_code == 401
        first = await api.get("/v1/household/display/settings", headers=key(kitchen))
        assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
        body = first.json()
        assert body["values"] == ScreenValues().model_dump(mode="json")
        assert len(body["tags"]) == 5 and "#2f7d4f" in body["palette"]

        values = body["values"] | {"night": "on", "text": "l", "clock": "24", "saver": True,
                                   "idle": "board",
                                   "boxes": {"chores": True, "due": True, "coming": True,
                                             "oma": False}}  # fmt: skip
        saved = await api.put("/v1/household/display/settings", json=values, headers=key(kitchen))
        assert saved.status_code == 200 and saved.json()["values"]["night"] == "on"
        hall_view = await api.get("/v1/household/display", params=WEEK, headers=key(hall))
        assert hall_view.json()["screen"]["night"] == "auto"  # each screen its own
        kitchen_view = await api.get("/v1/household/display", params=WEEK, headers=key(kitchen))
        assert kitchen_view.json()["screen"]["boxes"]["oma"] is False

        # Nothing but how the screen looks: unknown keys and odd values are refused.
        hours = values | {"night": "auto", "night_from": "22:30", "night_to": "05:45"}
        saved = await api.put("/v1/household/display/settings", json=hours, headers=key(kitchen))
        assert saved.status_code == 200 and saved.json()["values"]["night_from"] == "22:30"
        assert ScreenValues().night_from == "21:00" and ScreenValues().night_to == "06:00"
        for bad in (
            {"pairing": "x"},
            {"night": "dusk"},
            {"volume": 300},
            {"night_from": "25:00"},
            {"night_to": "6am"},
        ):
            refused = await api.put(
                "/v1/household/display/settings", json=values | bad, headers=key(kitchen)
            )
            assert refused.status_code == 422

        tag = await api.post(
            "/v1/household/display/settings/tags", headers=key(kitchen),
            json={"name": "Trip", "trigger": "Trip", "member_id": None, "color": "#0f766e",
                  "away": True},
        )  # fmt: skip
        assert tag.status_code == 201
        trip = next(t for t in tag.json()["tags"] if t["name"] == "Trip")
        theirs = await api.put(
            f"/v1/household/display/settings/tags/{trip['id']}", headers=key(elsewhere),
            json={"name": "Mine", "trigger": "Mine", "color": "#0f766e"},
        )  # fmt: skip
        assert theirs.status_code == 422
        color = await api.put(
            f"/v1/household/display/settings/colors/{ids['Emily']}", headers=key(kitchen),
            json={"color": "#b8456b"},
        )  # fmt: skip
        assert color.status_code == 200
        assert (
            next(m for m in color.json()["members"] if m["name"] == "Emily")["color"] == "#b8456b"
        )
        foreign = await api.put(
            f"/v1/household/display/settings/colors/{other_ids['Emily']}", headers=key(kitchen),
            json={"color": "#b8456b"},
        )  # fmt: skip
        assert foreign.status_code == 422
        for _ in range(4):
            await api.put("/v1/household/display/settings", json=values, headers=key(kitchen))
        limited = await api.put("/v1/household/display/settings", json=values, headers=key(kitchen))
        assert limited.status_code == 429
        now[0] += 3601
        assert (await api.put("/v1/household/display/settings", json=values,
                              headers=key(kitchen))).status_code == 200  # fmt: skip

        await links.revoke(business_id, kitchen.id)
        gone = await api.get("/v1/household/display/settings", headers=key(kitchen))
        assert gone.status_code == 401

    async with factory() as session:
        log = list(await session.scalars(
            select(HouseholdScreenChangeRecord)
            .where(HouseholdScreenChangeRecord.business_id == business_id)
            .order_by(HouseholdScreenChangeRecord.at)
        ))  # fmt: skip
        emily = await session.get(SchedulingResourceRecord, ids["Emily"])
    assert {row.by for row in log} == {"Kitchen"}
    assert {row.what for row in log} >= {
        "Settings: night auto → on; text m → l; boxes {'chores': True, 'due': True, "
        "'coming': True, 'oma': True} → {'chores': True, 'due': True, 'coming': True, "
        "'oma': False}; clock 12 → 24; saver False → True; idle photos → board",
        'Added status tag "Trip" (Trip, everyone, teal)',
        "Emily's colour is now rose",
    }
    assert emily is not None and emily.color == "#b8456b"


@pytest.mark.asyncio
async def test_a_deleted_status_tag_only_takes_the_rule_away(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, ids = await household(factory, clock)
    screen = HouseholdScreen(factory, clock=clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    trip = await screen.add_tag(
        business_id, name="Trip", trigger="Trip", member_id=None, color="#2f7d4f",
        away=True, link_id=issued.id, by="Kitchen",
    )  # fmt: skip
    google = FakeEvents()
    google.by_calendar = {
        "family": [ExternalEvent("t1", "Trip: Tahoe", True, starts_on=date(2026, 10, 27),
                                 ends_on=date(2026, 10, 29))],
    }  # fmt: skip
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            screen=screen,
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    base = "/v1/household/display/settings/tags"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        assert (await api.delete(f"{base}/{trip.id}")).status_code == 401
        gone = await api.delete(f"{base}/{trip.id}", headers=key)
        assert gone.status_code == 200
        assert "Trip" not in {t["name"] for t in gone.json()["tags"]}
        assert (await api.delete(f"{base}/{trip.id}", headers=key)).status_code == 422
    view = await HouseholdCalendar(factory, clock=clock).view(
        business_id, date(2026, 10, 25), date(2026, 11, 1)
    )
    tahoe = next(e for e in view.events if e.title == "Trip: Tahoe")
    assert tahoe.tag is None  # the Google event itself is still there
    logged = {what for _, _, what in await screen.changes(business_id)}
    assert 'Status tag "Trip" was deleted' in logged
