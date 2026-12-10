from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.household_pictures import InMemoryPictureStore, PillowPictureCleaner
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.morning import NUDGES_PER_DAY, HouseholdMorning
from gvas.scheduling.household.pictures import ASK, HouseholdPictures, PictureEvent, PictureReading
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


@pytest.mark.asyncio
async def test_an_unanswered_invitation_is_asked_about_once_more_the_next_morning(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from test_household_pictures import Reader, _jpeg

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 7, 20, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    await reminders.consent(business_id, ids["Emily"], "+15105550142", source="setup by Cameron")
    reader = Reader()
    pictures = HouseholdPictures(
        factory, InMemoryPictureStore(), reader, PillowPictureCleaner(), clock=clock
    )
    reader.next.append(
        PictureReading("invite", "Maya's party", event=PictureEvent(date(2026, 12, 19), time(14)))
    )
    [invite] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [invite], "")

    texter = Texter()
    for hour in (7, 8):
        await HouseholdMorning(factory, clock=Clock(_at(hour, 5))).send_due(texter)
    asks = [(phone, text) for _, phone, text, _ in texter.sent if text.startswith("Still")]
    assert asks == [
        (
            CAM_PHONE,
            f"Still holding Maya's party, Sat Dec 19, 2 PM. {ASK} If not, I'll leave it off both.",
        )
    ]
    # Then Oma stops: no third ask, and it stays off the board.
    later = Texter()
    await HouseholdMorning(factory, clock=lambda: datetime(2026, 12, 9, 7, 5, tzinfo=LA)).send_due(
        later
    )
    assert not any(text.startswith("Still") for _, _, text, _ in later.sent)
    assert await pictures.cards(business_id) == []
    clock.advance(timedelta(hours=12))
    assert await pictures.choose(business_id, "both") is not None
