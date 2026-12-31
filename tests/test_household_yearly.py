from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import SENDER, AddYearly
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.core.sync import ExternalEvent
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import KEPT_OFF_SCREEN
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from scheduling_fixtures import Clock as CalendarClock
from test_household_calendar import FakeEvents as SyncEvents
from test_household_calendar import Unused, household
from test_household_reminders import _household
from test_mom_bot import FakeEvents

LA = ZoneInfo("America/Los_Angeles")


@pytest.mark.asyncio
async def test_a_birthday_is_a_yearly_family_event_with_two_reminders_and_undo(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _household(factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA)))
    reminders = HouseholdReminders(factory)
    events = FakeEvents()
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = AddYearly(reminders, events)
    assert await tool.instant(business) is True
    with pytest.raises(OwnerChangeRefusedError, match="month and day"):
        await tool.prepare(business, {"what": "Mom's birthday", "month": 2, "day": 30})
    plan = await tool.prepare(
        business, {"what": "Mom's birthday", "month": 3, "day": 3, "since": 1956}
    )
    assert plan.summary.startswith('Add "Mom\'s birthday" every March 3 to the Family calendar')
    said, made = await tool.apply_now(business, plan.arguments)
    assert said == (
        'Added "Mom\'s birthday" every March 3 to the Family calendar, '
        "with reminders a week and a day before."
    )
    [added] = events.added
    first = date.fromisoformat(str(plan.arguments["first"]))
    assert (first.month, first.day) == (3, 3)
    assert (added["start"], added["end"]) == (first, first + timedelta(days=1))
    assert added["recurrence"] == "RRULE:FREQ=YEARLY"
    assert added["member_id"] is None
    assert added["description"] == "Since 1956."
    nudges = sorted(await reminders.reminders(business_id), key=lambda r: r.due_at)
    assert [(r.title, r.repeat, r.every) for r in nudges] == [
        ("Mom's birthday is coming up on Mar 3", "monthly", 12),
        ("Mom's birthday is almost here: Mar 3", "monthly", 12),
    ]
    assert nudges[0].due_at == datetime.combine(first - timedelta(days=7), time(9), LA)
    assert await tool.undo(business, made) == "Took that date and its reminders back."
    assert events.deleted == [{"event_id": UUID(str(plan.arguments["event"])), "member_id": None}]
    assert await reminders.reminders(business_id) == []


@pytest.mark.asyncio
async def test_a_yearly_date_already_there_is_not_added_twice(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, _ = await _household(factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA)))
    tool = AddYearly(HouseholdReminders(factory), FakeEvents())
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    plan = await tool.prepare(business, {"what": "Cam's birthday", "month": 7, "day": 3})
    await tool.apply_now(business, plan.arguments)
    # Emily's long list named it again (12/28).
    with pytest.raises(OwnerChangeRefusedError, match="already on July 3 every year"):
        await tool.prepare(business, {"what": "cams Birthday", "month": 7, "day": 3})
    plan = await tool.prepare(business, {"what": "Mary-Jane's birthday", "month": 5, "day": 1})
    await tool.apply_now(business, plan.arguments)
    with pytest.raises(OwnerChangeRefusedError, match="already"):
        await tool.prepare(business, {"what": "Mary Jane\u2019s birthday", "month": 5, "day": 1})
    plan = await tool.prepare(business, {"what": "A.J.'s birthday", "month": 6, "day": 2})
    await tool.apply_now(business, plan.arguments)
    with pytest.raises(OwnerChangeRefusedError, match="already"):
        await tool.prepare(business, {"what": "AJ's birthday", "month": 6, "day": 2})
    assert await tool.prepare(business, {"what": "Cam's birthday", "month": 7, "day": 4})
    assert await tool.prepare(business, {"what": "Mike's birthday", "month": 7, "day": 3})
    private = {"what": "Cam's birthday", "month": 7, "day": 3, "private": True}
    with pytest.raises(OwnerChangeRefusedError) as refused:
        await tool.prepare(business, private)
    assert "already" not in str(refused.value)  # a private copy isn't refused as a repeat


@pytest.mark.asyncio
async def test_a_surprise_goes_on_the_texters_own_calendar_off_the_screen(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _household(factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA)))
    reminders = HouseholdReminders(factory)
    events = FakeEvents()
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = AddYearly(reminders, events)
    ask = {"what": "Emily's birthday", "month": 2, "day": 29, "private": True}
    with pytest.raises(OwnerChangeRefusedError):
        await tool.prepare(business, ask)  # nobody known is texting
    token = SENDER.set(ids["Cam"])
    try:
        plan = await tool.prepare(business, ask)
        await tool.apply_now(business, plan.arguments)
    finally:
        SENDER.reset(token)
    [added] = events.added
    assert added["member_id"] == ids["Cam"]
    assert added["recurrence"] == "RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=-1"
    assert KEPT_OFF_SCREEN in added["description"]
    assert await reminders.reminders(business_id) == []
    assert len(await reminders.reminders(business_id, viewer=ids["Cam"])) == 2


@pytest.mark.asyncio
async def test_a_count_said_sets_the_year_and_the_date_is_kept_for_the_screen(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, _ = await _household(factory, Clock(datetime(2026, 12, 1, 8, tzinfo=LA)))
    reminders = HouseholdReminders(factory)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tool = AddYearly(reminders, FakeEvents())
    plan = await tool.prepare(
        business, {"what": "Kathy's birthday", "month": 8, "day": 16, "turns": 61}
    )
    first = date.fromisoformat(str(plan.arguments["first"]))
    assert plan.arguments["since"] == first.year - 61
    _, made = await tool.apply_now(business, plan.arguments)
    [kept] = await reminders.yearly(business_id)
    assert (kept.title, kept.month, kept.day, kept.since) == (
        "Kathy's birthday",
        8,
        16,
        first.year - 61,
    )
    await tool.undo(business, made)
    assert await reminders.yearly(business_id) == []


@pytest.mark.asyncio
async def test_the_screen_shows_yearly_dates_in_their_own_look_not_as_events(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, CalendarClock()
    business_id, _ = await household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    shown, surprise = uuid4(), uuid4()
    base = "gv" + shown.hex
    google = SyncEvents()
    google.by_calendar = {
        "family": [
            ExternalEvent(f"{base}_20261028", "Kathy's bday", True,
                          starts_on=date(2026, 10, 28), ends_on=date(2026, 10, 29)),
            ExternalEvent("dentist", "Dentist", True,
                          starts_on=date(2026, 10, 27), ends_on=date(2026, 10, 28)),
        ],
    }  # fmt: skip
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    await reminders.keep_yearly(
        business_id, event_id=shown, title="Kathy's birthday", month=10, day=28,
        since=1965, private=False,
    )  # fmt: skip
    await reminders.keep_yearly(
        business_id, event_id=surprise, title="Emily's birthday", month=10, day=30,
        since=None, private=True,
    )  # fmt: skip
    # Deleted on Google: not shown.
    await reminders.keep_yearly(
        business_id, event_id=uuid4(), title="Gone", month=10, day=29, since=None,
        private=False,
    )  # fmt: skip
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen iPad")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            reminders=reminders,
        )
    )  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        body = (
            await api.get(
                "/v1/household/display", params={"start": "2026-10-25", "end": "2026-11-01"},
                headers={"Authorization": f"Bearer {issued.token}"},
            )
        ).json()  # fmt: skip
    assert body["yearly"] == [
        {
            "id": str(shown),
            "title": "Kathy's bday",
            "month": 10,
            "day": 28,
            "since": 1965,
            "sticker": None,
        }
    ]
    assert [e["title"] for e in body["events"]] == ["Dentist"]
