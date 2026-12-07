from datetime import date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.morning import NUDGES_PER_DAY, HouseholdMorning
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import Clock
from test_household_reminders import CAM_PHONE, LA, Texter, _household


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 8, hour, minute, tzinfo=LA)


@pytest.mark.asyncio
async def test_the_morning_summary_goes_to_cam_once_and_stays_on_the_screen_until_noon(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _household(factory, Clock(_at(6)))
    await HouseholdReminders(factory).consent(
        business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron"
    )
    await HouseholdChores(factory).add(
        business_id, "Take the bins out", member_id=ids["Cam"], due_on=date(2026, 12, 8)
    )
    texter = Texter()
    assert await HouseholdMorning(factory, clock=lambda: _at(6, 30)).send_due(texter) == 0
    morning = HouseholdMorning(factory, clock=lambda: _at(7, 5))
    assert await morning.send_due(texter) == 1
    assert await morning.send_due(texter) == 0
    [(_, phone, text, _key)] = texter.sent
    assert phone == CAM_PHONE
    assert text.startswith("Good morning! Tuesday, December 8.")
    assert "To-dos due: Take the bins out." in text
    assert await morning.screen_summary(business_id) == text
    assert (
        await HouseholdMorning(factory, clock=lambda: _at(12)).screen_summary(business_id) is None
    )
    chores = HouseholdMorning(factory, clock=lambda: _at(17, 2))
    assert await chores.send_due(texter) == 1
    assert texter.sent[-1][2] == "Still to do today: Take the bins out."
    assert await HouseholdMorning(factory, clock=lambda: _at(21, 30)).send_due(texter) == 0


@pytest.mark.asyncio
async def test_no_more_than_six_nudges_a_day(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, _ids = await _household(factory, Clock(_at(6)))
    morning = HouseholdMorning(factory, clock=lambda: _at(10))
    claimed = [
        await morning.claim(business_id, f"test:{n}", date(2026, 12, 8), counts=True)
        for n in range(NUDGES_PER_DAY + 2)
    ]
    assert claimed == [True] * NUDGES_PER_DAY + [False, False]
    assert await morning.claim(business_id, "marker", date(2026, 12, 8), counts=False)


@pytest.mark.asyncio
async def test_with_morning_texts_off_only_the_screen_card_comes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _household(factory, Clock(_at(6)))
    reminders = HouseholdReminders(factory)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    assert await reminders.morning_texts(business_id) is True
    await reminders.set_morning_texts(business_id, on=False)
    texter = Texter()
    morning = HouseholdMorning(factory, clock=lambda: _at(7, 5))
    assert await morning.send_due(texter) == 0
    assert texter.sent == []
    assert (await morning.screen_summary(business_id) or "").startswith("Good morning!")
    await reminders.set_morning_texts(business_id, on=True)
    assert await HouseholdMorning(factory, clock=lambda: _at(17, 2)).send_due(texter) == 0
