from datetime import date, datetime, timedelta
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
from gvas.scheduling.household.reminders import HouseholdReminders, ReminderError
from gvas.scheduling.household.routines import (
    HouseholdChoreRules,
    pick,
    say_weekdays,
    weekday_mask,
)
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
WEDNESDAY = weekday_mask(["Wednesday"])


class Calendar:
    """Who is working which days, and whether the copy is stale."""

    def __init__(self) -> None:
        self.working: dict[date, set[UUID]] = {}
        self.stale = False

    async def __call__(
        self, business_id: UUID, start: date, end: date
    ) -> tuple[dict[date, set[UUID]], bool]:
        return {d: m for d, m in self.working.items() if start <= d < end}, self.stale

    def work(self, member: UUID, first: date, last: date) -> None:
        day = first
        while day <= last:
            self.working.setdefault(day, set()).add(member)
            day += timedelta(days=1)


def test_weekdays_and_pick() -> None:
    assert weekday_mask(["wed"]) == WEDNESDAY == 1 << 2
    assert say_weekdays(WEDNESDAY | weekday_mask(["Sunday"])) == "Every Wednesday and Sunday"
    assert say_weekdays(weekday_mask(["every day"])) == "Every day"
    for bad in ([], ["Funday"], ["T"]):
        with pytest.raises(ValueError):
            weekday_mask(bad)
    cam, emily = uuid4(), uuid4()
    names = {cam: "Cam", emily: "Emily"}
    assert pick("fixed", (emily,), 0, {emily}, names) == (emily, "", 0)
    assert pick("home", (cam, emily), 0, set(), names) == (cam, "", 0)
    assert pick("home", (cam, emily), 0, {cam}, names) == (emily, "Cam is working", 0)
    assert pick("home", (cam, emily), 0, {cam, emily}, names) == (cam, "nobody is home", 0)
    assert pick("turns", (cam, emily), 0, set(), names) == (cam, "", 1)
    # Cam's turn lands on a work day: Emily covers, and the turn stays Cam's.
    assert pick("turns", (cam, emily), 0, {cam}, names) == (emily, "Cam is working", 0)
    assert pick("turns", (cam, emily), 0, {cam, emily}, names) == (cam, "nobody is home", 1)


@pytest.mark.asyncio
async def test_trash_goes_to_emily_while_cam_is_working_and_stays_put(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 9, 6, tzinfo=LA))  # Wednesday Dec 9
    business_id, ids = await _household(factory, clock)
    calendar = Calendar()
    calendar.work(ids["Cam"], date(2026, 12, 6), date(2026, 12, 12))
    rules = HouseholdChoreRules(factory, working=calendar, clock=clock)
    await rules.add(business_id, "Take out the trash", kind="home",
                    people=[ids["Cam"], ids["Emily"]], weekdays=WEDNESDAY)  # fmt: skip
    [trash] = await rules.today(business_id)
    assert (trash.text, trash.member_id, trash.note) == (
        "Take out the trash", ids["Emily"], "Cam is working",
    )  # fmt: skip

    # Fixed at the start of the day: a later calendar change doesn't move it.
    calendar.working.clear()
    [again] = await rules.today(business_id)
    assert (again.id, again.member_id) == (trash.id, ids["Emily"])

    ahead = await rules.ahead(business_id, days=8)
    assert [(d, who) for d, _, who, _ in ahead] == [
        (date(2026, 12, 9), ids["Emily"]), (date(2026, 12, 16), ids["Cam"]),
    ]  # fmt: skip

    # A tick lasts the day; the next Wednesday is a fresh line.
    ticked = await rules.mark(business_id, trash.id, done=True, by="Kitchen")
    assert ticked is not None and ticked.done_at is not None
    clock.advance(timedelta(days=7))
    [next_week] = await rules.today(business_id)
    assert next_week.id != trash.id and next_week.done_at is None
    assert next_week.member_id == ids["Cam"] and next_week.note == ""
    assert await rules.mark(business_id, trash.id, done=False, by="Kitchen") is None


@pytest.mark.asyncio
async def test_turns_skip_a_working_day_and_flag_a_stale_calendar(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 7, 7, tzinfo=LA))  # Monday
    business_id, ids = await _household(factory, clock)
    calendar = Calendar()
    rules = HouseholdChoreRules(factory, working=calendar, clock=clock)
    await rules.add(business_id, "Dishes", kind="turns", people=[ids["Cam"], ids["Emily"]],
                    weekdays=weekday_mask(["every day"]))  # fmt: skip
    seen = []
    calendar.work(ids["Cam"], date(2026, 12, 9), date(2026, 12, 9))
    calendar.stale = True
    for _ in range(4):
        [dishes] = await rules.today(business_id)
        seen.append((dishes.member_id, dishes.note))
        clock.advance(timedelta(days=1))
    assert seen == [
        (ids["Cam"], "calendar not updated"),
        (ids["Emily"], "calendar not updated"),
        (ids["Emily"], "Cam is working, calendar not updated"),  # Cam's turn, he's working
        (ids["Cam"], "calendar not updated"),  # so he goes next
    ]


@pytest.mark.asyncio
async def test_rules_check_people_and_remove(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 6, 9, tzinfo=LA))  # Sunday
    business_id, ids = await _household(factory, clock)
    _, other = await _household(factory, clock)
    family = await HouseholdCalendar(factory, clock=clock).add_member(
        business_id, name="Family", time_zone="America/Los_Angeles", is_group=True
    )
    rules = HouseholdChoreRules(factory, working=Calendar(), clock=clock)
    sunday = weekday_mask(["Sunday"])
    await HouseholdReminders(factory, clock=clock).set_does_chores(
        business_id, ids["Murphy"], on=False
    )
    for kind, people in (("fixed", [ids["Cam"], ids["Emily"]]), ("turns", []),
                         ("turns", [ids["Cam"], ids["Murphy"]]),
                         ("home", [ids["Cam"], ids["Cam"]]), ("weird", [ids["Cam"]]),
                         ("fixed", [other["Cam"]]), ("fixed", [family]),
                         ("turns", [uuid4() for _ in range(9)])):  # fmt: skip
        with pytest.raises(ValueError):
            await rules.add(business_id, "Plants", kind=kind, people=people, weekdays=sunday)
    plants = await rules.add(
        business_id, "Water the plants", kind="fixed", people=[ids["Emily"]], weekdays=sunday
    )
    assert await rules.decide_all() == 1
    [line] = await rules.today(business_id)
    assert line.member_id == ids["Emily"]
    with pytest.raises(ReminderError, match="Water the plants"):
        await HouseholdReminders(factory, clock=clock).set_does_chores(
            business_id, ids["Emily"], on=False
        )
    assert await rules.remove(business_id, plants)
    assert not await rules.remove(business_id, plants)
    assert await rules.today(business_id) == []
    assert await rules.mark(business_id, line.id, done=True, by="Kitchen") is None


@pytest.mark.asyncio
async def test_display_shows_and_ticks_todays_chores_only_for_its_household(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 9, 17, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    other_id, other_ids = await _household(factory, clock)
    rules = HouseholdChoreRules(factory, working=Calendar(), clock=clock)
    await rules.add(business_id, "Trash", kind="fixed", people=[ids["Cam"]], weekdays=WEDNESDAY)
    await rules.add(other_id, "Theirs", kind="fixed", people=[other_ids["Cam"]],
                    weekdays=WEDNESDAY)  # fmt: skip
    [theirs] = await rules.today(other_id)
    links = HouseholdDisplayLinks(factory, clock=clock)
    issued = await links.issue(business_id, "Kitchen")
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            routines=rules,
        )
    )  # fmt: skip
    key = {"Authorization": f"Bearer {issued.token}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        shown = await api.get(
            "/v1/household/display", params={"start": "2026-12-09", "end": "2026-12-10"},
            headers=key,
        )  # fmt: skip
        [trash] = shown.json()["routines"]
        assert trash["text"] == "Trash" and trash["member_id"] == str(ids["Cam"])
        url = f"/v1/household/display/routines/{trash['id']}"
        assert (await api.post(url, json={"done": True})).status_code == 401
        other = f"/v1/household/display/routines/{theirs.id}"
        assert (await api.post(other, json={"done": True}, headers=key)).status_code == 404
        ticked = await api.post(url, json={"done": True}, headers=key)
        assert ticked.status_code == 200 and ticked.json()["done_at"] is not None
