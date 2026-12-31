from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import HouseholdDisplayEvents
from gvas.scheduling.household.records import HouseholdDisplayEventRecord
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


class Writer:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []
        self.deleted: list[tuple[UUID, UUID | None]] = []
        self.changed: list[dict[str, Any]] = []
        self.removed: list[tuple[UUID | None, str]] = []

    async def add(self, business_id: UUID, **event: Any) -> None:
        self.added.append(event)

    async def delete(self, business_id: UUID, *, event_id: UUID, member_id: UUID | None) -> None:
        self.deleted.append((event_id, member_id))

    async def change(self, business_id: UUID, **event: Any) -> None:
        self.changed.append(event)

    async def remove(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> None:
        self.removed.append((member_id, google_id))

    async def others(self, business_id: UUID, *, member_id: UUID | None, google_id: str) -> bool:
        return False


@pytest.mark.asyncio
async def test_screen_adds_events_and_undoes_only_its_own_within_five_minutes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    _, other_ids = await _household(factory, clock)
    # Emily's own calendar is never written to, even with it on in her settings.
    writer = Writer()
    events = HouseholdDisplayEvents(factory, writer, clock=clock)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            display_events=events, events_per_hour=3,
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    url = "/v1/household/display/events"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        dentist = {"title": "Dentist", "day": "2026-12-08", "time": "14:00",
                   "member_id": str(ids["Cam"])}  # fmt: skip
        assert (await api.post(url, json=dentist)).status_code == 401
        made = await api.post(url, json=dentist, headers=key)
        assert made.status_code == 201
        body = made.json()
        assert (body["calendar"], body["when"]) == ("Cam's calendar", "Tue Dec 8, 2:00 PM")
        [added] = writer.added
        assert added["member_id"] == ids["Cam"]
        assert added["start"] == datetime(2026, 12, 8, 14, tzinfo=LA)
        assert added["end"] == datetime(2026, 12, 8, 15, tzinfo=LA)

        party = await api.post(
            url, json={"title": "Party", "day": "2026-12-19", "member_id": str(ids["Emily"])},
            headers=key,
        )  # fmt: skip
        assert party.json()["calendar"] == "the Family calendar (Emily's isn't connected yet)"
        assert writer.added[-1]["member_id"] is None

        shown = await api.get(
            "/v1/household/display", params={"start": "2026-12-05", "end": "2026-12-06"},
            headers=key,
        )  # fmt: skip
        own = {m["name"]: m["own_calendar"] for m in shown.json()["members"]}
        assert (own["Cam"], own["Emily"]) == (True, False)
        assert (writer.added[-1]["start"], writer.added[-1]["end"]) == (
            date(2026, 12, 19), date(2026, 12, 20),
        )  # fmt: skip
        theirs = {**dentist, "member_id": str(other_ids["Cam"])}
        assert (await api.post(url, json=theirs, headers=key)).status_code == 422
        assert (await api.post(url, json=dentist, headers=key)).status_code == 429

        undo = f"{url}/{body['id']}/undo"
        assert (await api.post(f"{url}/{uuid4()}/undo", headers=key)).status_code == 404
        assert (await api.post(undo, headers=key)).status_code == 204
        assert writer.deleted == [(UUID(body["id"]), ids["Cam"])]
        assert (await api.post(undo, headers=key)).status_code == 404

        clock.advance(timedelta(minutes=6))
        late = f"{url}/{party.json()['id']}/undo"
        assert (await api.post(late, headers=key)).status_code == 404
    assert len(writer.deleted) == 1
    async with factory() as session:
        row = await session.get(HouseholdDisplayEventRecord, UUID(body["id"]))
    assert row is not None and row.created_by == "Kitchen" and row.undone_at is not None
    assert row.starts == "2026-12-08T14:00"
    with pytest.raises(Exception, match="short name"):
        await events.add(business_id, title=" ", day=date(2026, 12, 8), at=time(9),
                         minutes=60, member_id=None, by="Kitchen")  # fmt: skip


@pytest.mark.asyncio
async def test_screen_edits_and_deletes_only_family_and_allowed_calendars(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from sqlalchemy import select

    from gvas.composition.household_tools import apple_maps
    from gvas.scheduling.core.records import SchedulingExternalEventRecord
    from gvas.scheduling.household.records import HouseholdDisplayEventChangeRecord
    from test_household_calendar import household

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    async with factory() as session, session.begin():
        for name, ref, title in (
            ("Cam", "g1", "Dentist"),
            ("Emily", "g2", "Surprise"),
            ("Family", "g3", "Dinner"),
        ):
            session.add(
                SchedulingExternalEventRecord(
                    id=uuid4(), link_id=ids[name], external_id=ref, title=title, all_day=False,
                    starts_at=datetime(2026, 12, 8, 14, tzinfo=LA),
                    ends_at=datetime(2026, 12, 8, 15, tzinfo=LA),
                    location="1200 Main St, Springfield" if ref == "g1" else None,
                    description="Bring the card" if ref == "g1" else None,
                )
            )  # fmt: skip
    writer = Writer()
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            display_events=HouseholdDisplayEvents(factory, writer, clock=clock),
            editable_members=frozenset({"cam"}),
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    base = "/v1/household/display"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        shown = await api.get(base, params={"start": "2026-12-08", "end": "2026-12-09"},
                              headers=key)  # fmt: skip
        events = {e["title"]: e for e in shown.json()["events"]}
        assert (events["Dentist"]["location"], events["Dentist"]["notes"]) == (
            "1200 Main St, Springfield", "Bring the card",
        )  # fmt: skip
        assert [events[t]["editable"] for t in ("Dentist", "Surprise", "Dinner")] == [
            True, False, True,
        ]  # fmt: skip
        assert [events[t]["ref"] for t in ("Dentist", "Surprise", "Dinner")] == ["g1", None, "g3"]

        change = {"member_id": str(ids["Cam"]), "ref": "g1", "title": "Dentist (moved)",
                  "day": "2026-12-09", "time": "15:00", "minutes": 30,
                  "location": "1300 Main St", "notes": ""}  # fmt: skip
        emily = change | {"member_id": str(ids["Emily"]), "ref": "g2"}
        assert (await api.post(f"{base}/events/edit", json=emily, headers=key)).status_code == 403
        assert (await api.post(f"{base}/events/edit", json=change)).status_code == 401
        edited = await api.post(f"{base}/events/edit", json=change, headers=key)
        assert edited.json() == {"when": "Wed Dec 9, 3:00 PM"}
        [made] = writer.changed
        assert (made["google_id"], made["member_id"], made["location"]) == (
            "g1", ids["Cam"], "1300 Main St",
        )  # fmt: skip
        assert made["start"] == datetime(2026, 12, 9, 15, tzinfo=LA)
        assert made["end"] == datetime(2026, 12, 9, 15, 30, tzinfo=LA)

        gone = {"member_id": str(ids["Family"]), "ref": "nope"}
        missing = await api.post(f"{base}/events/delete", json=gone, headers=key)
        assert missing.status_code == 422
        assert writer.removed == []
        assert (await api.post(f"{base}/events/delete", json=gone | {"ref": "g3"},
                               headers=key)).status_code == 204  # fmt: skip
        assert (
            await api.post(
                f"{base}/events/delete",
                json={"member_id": str(ids["Emily"]), "ref": "g2"},
                headers=key,
            )
        ).status_code == 403
        assert writer.removed == [(ids["Family"], "g3")]
    async with factory() as session:
        left = set(await session.scalars(select(SchedulingExternalEventRecord.external_id)))
        log = [
            (r.action, r.title, r.changed_by)
            for r in await session.scalars(
                select(HouseholdDisplayEventChangeRecord).order_by(
                    HouseholdDisplayEventChangeRecord.changed_at,
                    HouseholdDisplayEventChangeRecord.action,
                )
            )
        ]
    assert left >= {"g1", "g2"} and "g3" not in left
    assert sorted(log) == [("delete", "Dinner", "Kitchen"), ("edit", "Dentist", "Kitchen")]
    assert (
        apple_maps("1200 Main St, Springfield")
        == "https://maps.apple.com/?q=1200+Main+St%2C+Springfield"
    )


@pytest.mark.asyncio
async def test_screen_takes_a_status_off_for_a_day_or_the_range_with_a_short_undo(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from sqlalchemy import select

    from gvas.scheduling.core.records import SchedulingExternalEventRecord
    from test_household_calendar import household

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    async with factory() as session, session.begin():
        for name, ref, title, days in (
            ("Cam", "w1", "Working", 7),
            ("Cam", "w2", "Working", 7),
            ("Cam", "w3", "Working", 1),
            ("Emily", "v1", "Vacation", 3),
            ("Cam", "t1", "Gym", 0),
        ):
            session.add(
                SchedulingExternalEventRecord(
                    id=uuid4(), link_id=ids[name], external_id=ref, title=title,
                    all_day=days > 0,
                    starts_on=date(2026, 12, 6) if days else None,
                    ends_on=date(2026, 12, 6) + timedelta(days=days) if days else None,
                    starts_at=None if days else datetime(2026, 12, 6, 9, tzinfo=LA),
                    ends_at=None if days else datetime(2026, 12, 6, 10, tzinfo=LA),
                )
            )  # fmt: skip
    writer = Writer()
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            display_events=HouseholdDisplayEvents(factory, writer, clock=clock),
            editable_members=frozenset({"cam"}),
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    url = "/v1/household/display/events/clear-status"
    cam = {"member_id": str(ids["Cam"])}

    async def span(ref: str) -> tuple[date | None, date | None] | None:
        async with factory() as session:
            row = await session.scalar(
                select(SchedulingExternalEventRecord).where(
                    SchedulingExternalEventRecord.external_id == ref
                )
            )
        return None if row is None else (row.starts_on, row.ends_on)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        emily = {"member_id": str(ids["Emily"]), "ref": "v1"}
        assert (await api.post(url, json=emily, headers=key)).status_code == 403
        timed = await api.post(url, json=cam | {"ref": "t1"}, headers=key)
        assert timed.status_code == 422
        outside = await api.post(url, json=cam | {"ref": "w1", "day": "2026-12-13"}, headers=key)
        assert outside.status_code == 422
        assert (writer.changed, writer.removed, writer.added) == ([], [], [])

        # A middle day splits Sun-Sat around Wednesday.
        mid = await api.post(url, json=cam | {"ref": "w1", "day": "2026-12-09"}, headers=key)
        assert mid.json()["title"] == "Working"
        [short] = writer.changed
        assert (short["google_id"], short["start"], short["end"]) == (
            "w1", date(2026, 12, 6), date(2026, 12, 9),
        )  # fmt: skip
        [rest] = writer.added
        assert (rest["title"], rest["start"], rest["end"], rest["member_id"]) == (
            "Working", date(2026, 12, 10), date(2026, 12, 13), ids["Cam"],
        )  # fmt: skip
        assert await span("w1") == (date(2026, 12, 6), date(2026, 12, 9))

        # If Google refuses the second piece, the range is put back.
        async def refuse(business_id: UUID, **event: Any) -> None:
            raise RuntimeError("Google said no.")

        writer.add = refuse  # type: ignore[method-assign]
        refused = await api.post(url, json=cam | {"ref": "w2", "day": "2026-12-09"}, headers=key)
        assert refused.status_code == 422
        assert (writer.changed[-1]["google_id"], writer.changed[-1]["end"]) == (
            "w2", date(2026, 12, 13),
        )  # fmt: skip
        assert await span("w2") == (date(2026, 12, 6), date(2026, 12, 13))
        del writer.add
        writer.changed.pop()
        writer.changed.pop()

        # Undo puts the range back and takes the second piece off.
        undo = f"{url}/{mid.json()['undo']}/undo"
        assert (await api.post(undo)).status_code == 401
        assert (await api.post(undo, headers=key)).status_code == 204
        assert writer.changed[-1]["start"] == date(2026, 12, 6)
        assert writer.changed[-1]["end"] == date(2026, 12, 13)
        assert writer.deleted == [(rest["event_id"], ids["Cam"])]
        assert await span("w1") == (date(2026, 12, 6), date(2026, 12, 13))
        assert (await api.post(undo, headers=key)).status_code == 404

        # The first day shortens it; the whole range (or a 1-day status) is deleted.
        first = await api.post(url, json=cam | {"ref": "w1", "day": "2026-12-06"}, headers=key)
        assert first.status_code == 200
        assert (writer.changed[-1]["start"], writer.changed[-1]["end"]) == (
            date(2026, 12, 7), date(2026, 12, 13),
        )  # fmt: skip
        assert len(writer.added) == 1
        whole = await api.post(url, json=cam | {"ref": "w2"}, headers=key)
        one = await api.post(url, json=cam | {"ref": "w3", "day": "2026-12-06"}, headers=key)
        assert writer.removed == [(ids["Cam"], "w2"), (ids["Cam"], "w3")]
        assert await span("w2") is None

        # Too late: after the undo window it stays off.
        clock.advance(timedelta(seconds=30))
        late = await api.post(f"{url}/{one.json()['undo']}/undo", headers=key)
        assert late.status_code == 404
        # Undo of a deleted status puts a new copy in Google.
        clock.advance(timedelta(seconds=-30))
        back = await api.post(f"{url}/{whole.json()['undo']}/undo", headers=key)
        assert back.status_code == 204
        assert (writer.added[-1]["title"], writer.added[-1]["start"], writer.added[-1]["end"]) == (
            "Working", date(2026, 12, 6), date(2026, 12, 13),
        )  # fmt: skip


@pytest.mark.asyncio
async def test_a_move_sends_only_the_new_times_and_the_copy_follows_at_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from sqlalchemy import select

    from gvas.scheduling.core.records import SchedulingExternalEventRecord
    from test_household_calendar import household

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, ids = await household(factory, clock)
    async with factory() as session, session.begin():
        session.add(
            SchedulingExternalEventRecord(
                id=uuid4(), link_id=ids["Cam"], external_id="g1", title="Dentist",
                all_day=False, starts_at=datetime(2026, 12, 8, 14, tzinfo=LA),
                ends_at=datetime(2026, 12, 8, 15, tzinfo=LA), location="1200 Main St",
                description="Bring the card",
            )
        )  # fmt: skip
    writer = Writer()
    events = HouseholdDisplayEvents(factory, writer, clock=clock)
    start, end = datetime(2026, 12, 10, 16, tzinfo=LA), datetime(2026, 12, 10, 17, tzinfo=LA)
    await events.reschedule(business_id, member_id=ids["Cam"], ref="g1", start=start, end=end,
                            by="Oma (text)")  # fmt: skip
    [made] = writer.changed
    assert (made["title"], made["location"], made["description"]) == (None, None, None)
    assert (made["start"], made["end"]) == (start, end)
    async with factory() as session:
        row = await session.scalar(
            select(SchedulingExternalEventRecord).where(
                SchedulingExternalEventRecord.external_id == "g1"
            )
        )
    assert row is not None and (row.starts_at, row.ends_at) == (start, end)
    assert (row.title, row.location, row.description) == (
        "Dentist",
        "1200 Main St",
        "Bring the card",
    )
