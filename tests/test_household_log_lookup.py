from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import READ_TOOLS, MomBotReadTools
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.reminders import MONTHLY, ONCE, HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


@pytest.mark.asyncio
async def test_a_log_is_found_by_a_misspelling_and_by_whose_it_is(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 21, 15, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.log(business_id, "gave Pawtrex Trio", member_id=ids["Murphy"])
    await reminders.log(business_id, "watered the plants", member_id=ids["Emily"])

    async def found(search: str) -> list[str]:
        return [e.text for e in await reminders.logs(business_id, search=search)]

    for search in ("Pawtrex", "pawtrex trio", "pawtrix", "Murphy's next pawtrix dose",
                   "when did Murphy last get Pawtrex", "Murphy"):  # fmt: skip
        assert await found(search) == ["gave Pawtrex Trio"], search
    assert await found("Emily's pawtrex") == []
    assert await found("heartworm") == []
    assert await found("plants") == ["watered the plants"]
    assert len(await found("")) == 2


@pytest.mark.asyncio
async def test_next_dose_gives_a_date_only_from_a_saved_reminder(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 21, 15, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.log(business_id, "gave Pawtrex Trio", member_id=ids["Murphy"])
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tools = MomBotReadTools(factory, now=clock)
    clock.advance(timedelta(days=2))

    async def asked() -> list[Any]:
        result: list[Any] = await tools.run(business, "logs", {"search": "Murphy's pawtrix"})
        return result

    [entry] = await asked()
    assert entry["what"] == "gave Pawtrex Trio"
    assert entry["about"] == "Murphy"
    assert entry["reminder"] is None
    spec = next(tool for tool in READ_TOOLS if tool.name == "logs")
    assert "never work out a medicine schedule" in spec.description
    assert "offer to set a monthly one" in spec.description

    await reminders.add(
        business_id, title="Murphy's Pawtrex", due_at=datetime(2027, 1, 1, 9, tzinfo=LA),
        repeat=ONCE, member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    await reminders.add(
        business_id, title="water the plants", due_at=datetime(2026, 12, 20, 9, tzinfo=LA),
        repeat=MONTHLY, member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    [entry] = await asked()
    assert entry["reminder"]["what"] == "Murphy's Pawtrex"
    assert entry["reminder"]["repeats"] == "once"
    assert entry["reminder"]["next"].startswith("Fri Jan 1")

    monthly = await reminders.add(
        business_id, title="Murphy's flea pill", due_at=datetime(2027, 1, 14, 9, tzinfo=LA),
        repeat=MONTHLY, member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    await reminders.log(business_id, "gave Pawtrex Trio", member_id=ids["Murphy"],
                        reminder_id=monthly)  # fmt: skip
    newest, _ = await asked()
    assert newest["reminder"]["what"] == "Murphy's flea pill"
    assert newest["reminder"]["repeats"] == "every month"


@pytest.mark.asyncio
async def test_the_closest_log_and_reminder_win_over_a_shared_word_like_pill(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 9, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    pal = await HouseholdCalendar(factory, clock=clock).add_member(
        business_id, name="Mary Jane", time_zone="America/Los_Angeles"
    )
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.add(
        business_id, title="Murphy's flea pill", due_at=datetime(2026, 12, 5, 9, tzinfo=LA),
        repeat=MONTHLY, member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    await reminders.add(
        business_id, title="Murphy's heartworm pill", due_at=datetime(2026, 12, 20, 9, tzinfo=LA),
        repeat=MONTHLY, member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    await reminders.log(business_id, "gave heartworm pill", member_id=ids["Murphy"])
    for _ in range(12):
        clock.advance(timedelta(hours=1))
        await reminders.log(business_id, "gave flea pill", member_id=ids["Murphy"])
    await reminders.log(business_id, "walked the dog", member_id=pal)

    [heartworm] = await reminders.logs(business_id, search="Murphy's heartworm pill")
    assert heartworm.text == "gave heartworm pill"
    assert [e.text for e in await reminders.logs(business_id, search="Mary Jane")] == [
        "walked the dog"
    ]
    assert await reminders.logs(business_id, search="Mary Jane's heartworm") == []

    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tools = MomBotReadTools(factory, now=clock)
    [entry] = await tools.run(business, "logs", {"search": "heartworm"})
    assert entry["reminder"]["what"] == "Murphy's heartworm pill"


@pytest.mark.asyncio
async def test_a_newer_misspelled_log_still_counts_and_a_junior_is_not_his_father(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 9, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    calendar = HouseholdCalendar(factory, clock=clock)
    sam = await calendar.add_member(business_id, name="Sam", time_zone="America/Los_Angeles")
    junior = await calendar.add_member(business_id, name="Sam Jr", time_zone="America/Los_Angeles")
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.log(business_id, "gave Pawtrex Trio", member_id=ids["Murphy"])
    await reminders.log(business_id, "allergy syrup", member_id=sam)
    clock.advance(timedelta(days=30))
    await reminders.log(business_id, "gave pawtrix trio", member_id=ids["Murphy"])
    await reminders.log(business_id, "allergy syrup", member_id=junior)

    newest, older = await reminders.logs(business_id, search="Pawtrex")
    assert (newest.text, older.text) == ("gave pawtrix trio", "gave Pawtrex Trio")
    [mine] = await reminders.logs(business_id, search="Sam's allergy syrup")
    assert mine.member == "Sam"
    [his] = await reminders.logs(business_id, search="Sam Jr allergy syrup")
    assert his.member == "Sam Jr"
    both = await reminders.logs(business_id, search="Sam and Sam Jr allergy syrup")
    assert [e.member for e in both] == ["Sam Jr", "Sam"]

    await reminders.log(business_id, "vitamin D3", member_id=sam)
    clock.advance(timedelta(hours=1))
    await reminders.log(business_id, "vitamin K2", member_id=sam)
    [d3] = await reminders.logs(business_id, search="Sam's vitamin D3")
    assert d3.text == "vitamin D3"


@pytest.mark.asyncio
async def test_next_dose_names_every_saved_reminder_for_it(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 16, 21, 15, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.log(business_id, "gave Pawtrex Trio", member_id=ids["Murphy"])
    await reminders.add(
        business_id, title="Murphy's Pawtrex", due_at=datetime(2027, 1, 1, 9, tzinfo=LA),
        member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")
    tools = MomBotReadTools(factory, now=clock)
    [entry] = await tools.run(business, "logs", {"search": "Murphy's pawtrix"})
    assert entry["reminder"] == {
        "what": "Murphy's Pawtrex",
        "next": "Fri Jan 1, 9:00 AM",
        "repeats": "once",
    }

    await reminders.add(
        business_id, title="Give Murphy his Pawtrex dose", repeat=MONTHLY,
        due_at=datetime(2027, 1, 16, 9, tzinfo=LA), member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    [entry] = await tools.run(business, "logs", {"search": "Murphy's pawtrix"})
    saved = [entry["reminder"], *entry["reminder"]["other_reminders"]]
    assert sorted((r["next"], r["repeats"]) for r in saved) == [
        ("Fri Jan 1, 9:00 AM", "once"),
        ("Sat Jan 16, 9:00 AM", "every month"),
    ]
