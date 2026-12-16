from datetime import date, datetime
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.house import (
    PICKS,
    QUESTIONS,
    HouseholdHouse,
    add_months,
    in_season,
)
from gvas.scheduling.household.house_jobs import CAVEAT, FIX, GROUPS
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.reminders import HouseholdReminders
from house_list_fake import BY_KEY, FAKE, keep_fake_list
from test_household_reminders import CAM_PHONE, LA, Texter, _household

EMILY_PHONE = "+19255550101"


def _at(day: int, hour: int = 10, minute: int = 5) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=LA)


def test_the_list_is_well_formed() -> None:
    assert len(BY_KEY) == len(FAKE.items)
    for item in FAKE.items:
        assert item.group in GROUPS and item.reason and item.source
        assert item.low <= item.every <= item.high or item.kind == FIX
        assert all(1 <= m <= 12 for m in item.season)
        if item.kind == FIX:
            assert item.ask
    assert not BY_KEY["chimney"].on
    assert BY_KEY["alarm_test"].typical == "Every month"
    assert BY_KEY["termite"].typical == "Every 1 to 3 years"
    assert "confirm" in BY_KEY["heater_replace"].question
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)
    assert in_season(date(2026, 7, 9), (10, 11)) == date(2026, 10, 1)
    assert in_season(date(2026, 10, 9), (10, 11)) == date(2026, 10, 9)


async def _ready(
    factory: async_sessionmaker[AsyncSession], day: int
) -> tuple[UUID, dict[str, UUID]]:
    business_id, ids = await _household(factory, lambda: _at(day, 6))  # type: ignore[arg-type]
    await keep_fake_list(factory, business_id)
    reminders = HouseholdReminders(factory)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    await reminders.consent(business_id, ids["Emily"], EMILY_PHONE, source="test")
    return business_id, ids


def _morning(
    factory: async_sessionmaker[AsyncSession], at: datetime, away: frozenset[date] = frozenset()
) -> tuple[HouseholdMorning, list[UUID]]:
    morning = HouseholdMorning(factory, clock=lambda: at)
    cam: list[UUID] = []

    async def working(business_id: UUID, start: date, end: date):  # type: ignore[no-untyped-def]
        return {d: set(cam) for d in away if start <= d < end}, False

    morning._house._working = working
    return morning, cam


@pytest.mark.asyncio
async def test_the_weekly_house_text_goes_to_cam_alone_on_the_house_day(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _ready(factory, 8)
    texter = Texter()
    # Tuesday and Friday aren't the house day (Saturday), so nothing yet.
    for day in (8, 11):
        morning, cam = _morning(factory, _at(day))
        cam.append(ids["Cam"])
        await morning.send_due(texter)
    assert not [t for t in texter.sent if "house" in t[3]]
    morning, cam = _morning(factory, _at(12, 9))
    cam.append(ids["Cam"])
    await morning.send_due(texter)
    assert not [t for t in texter.sent if "house" in t[3]]  # before 10 AM
    morning, cam = _morning(factory, _at(12))
    cam.append(ids["Cam"])
    await morning.send_due(texter)
    await morning.send_due(texter)
    [(_, phone, text, key)] = [t for t in texter.sent if "house" in t[3]]
    assert phone == CAM_PHONE and key.startswith("household.house:2026-12-12")
    assert CAVEAT in text and "House this week:" in text
    jobs = [line for line in text.splitlines() if line[:2] in {f"{n}." for n in range(1, 9)}]
    assert len(jobs) <= PICKS + QUESTIONS
    house = HouseholdHouse(factory, clock=lambda: _at(12))
    week = await house.this_week(business_id, date(2026, 12, 12))
    assert sum(1 for _, _, kind in week if kind == "job") == PICKS
    assert sum(1 for _, _, kind in week if kind == "question") == QUESTIONS
    # Safety first: the CO alarms the report found missing are asked about first.
    first_question = next(j for _, j, kind in week if kind == "question")
    assert first_question.key == "co_alarms_install"
    assert all(j.item.group == "safety" for _, j, kind in week if kind == "job")
    # Only once that week, and the morning card lists what's still open.
    summary = await HouseholdMorning(factory, clock=lambda: _at(13, 7)).summary(business_id)
    assert "House this week: " in summary


@pytest.mark.asyncio
async def test_a_work_trip_moves_the_house_text_to_the_first_day_home(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _ready(factory, 12)
    texter = Texter()
    away = frozenset({date(2026, 12, 12), date(2026, 12, 13)})
    for day in (12, 13, 14, 15):
        morning, cam = _morning(factory, _at(day), away)
        cam.append(ids["Cam"])
        await morning.send_due(texter)
    [(_, _, _, key)] = [t for t in texter.sent if "house" in t[3]]
    assert key.startswith("household.house:2026-12-12")
    assert (await HouseholdHouse(factory).settings(business_id)).sent == date(2026, 12, 14)
    # The next one waits for the following Saturday, a week on.
    for day in (16, 17, 18):
        morning, cam = _morning(factory, _at(day))
        cam.append(ids["Cam"])
        await morning.send_due(texter)
    assert len([t for t in texter.sent if "house" in t[3]]) == 1


@pytest.mark.asyncio
async def test_a_text_pushed_to_friday_skips_to_monday_not_saturday(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _ready(factory, 12)
    texter = Texter()
    away = frozenset(date(2026, 12, d) for d in range(12, 18))
    for day in range(12, 19):
        morning, cam = _morning(factory, _at(day), away)
        cam.append(ids["Cam"])
        await morning.send_due(texter)
    assert (await HouseholdHouse(factory).settings(business_id)).sent == date(2026, 12, 18)
    for day in (19, 20):
        morning, cam = _morning(factory, _at(day))
        cam.append(ids["Cam"])
        await morning.send_due(texter)
    assert len([t for t in texter.sent if "house" in t[3]]) == 1
    morning, cam = _morning(factory, _at(21))
    cam.append(ids["Cam"])
    await morning.send_due(texter)
    assert len([t for t in texter.sent if "house" in t[3]]) == 2


@pytest.mark.asyncio
async def test_no_house_text_when_turned_off_or_texts_are_off(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _ready(factory, 12)
    texter = Texter()
    house = HouseholdHouse(factory, clock=lambda: _at(12))
    await house.set_settings(business_id, on=False)
    morning, cam = _morning(factory, _at(12))
    cam.append(ids["Cam"])
    await morning.send_due(texter)
    await house.set_settings(business_id, on=True)
    await HouseholdReminders(factory).set_morning_texts(business_id, on=False)
    await morning.send_due(texter)
    assert not [t for t in texter.sent if "house" in t[3]]
    assert await house.screen_rows(business_id, date(2026, 12, 12)) == []


@pytest.mark.asyncio
async def test_answers_dates_fixes_snoozes_and_undo(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, _ids = await _ready(factory, 12)
    house = HouseholdHouse(factory, clock=lambda: _at(12, 15))
    said, before = await house.answer(
        business_id, "sewer_clear", "done", day=date(2026, 3, 1), who="Roto-Rooter"
    )
    assert "Roto-Rooter" in said and "March 2027" in said
    job = await house.job(business_id, "sewer_clear", date(2026, 12, 12))
    assert job.last_done == date(2026, 3, 1) and job.state == "ok"
    await house.restore(business_id, before)
    assert (await house.job(business_id, "sewer_clear", date(2026, 12, 12))).last_done is None

    said, _ = await house.answer(business_id, "sewer_replace", "done", who="Bay Sewer")
    assert "turned off" in said
    assert (await house.job(business_id, "sewer_replace", date(2026, 12, 12))).state == "fixed"
    assert not (await house.job(business_id, "sewer_clear", date(2026, 12, 12))).on

    await house.answer(business_id, "seismic_bracing", "not_done")
    bracing = await house.job(business_id, "seismic_bracing", date(2026, 12, 12))
    assert bracing.fixed is False and bracing.due_on == date(2027, 6, 12)

    await house.answer(business_id, "gutters", "snooze")
    gutters = await house.job(business_id, "gutters", date(2026, 12, 12))
    assert gutters.snoozed_until == date(2026, 12, 26) and gutters.state == "snoozed"

    await house.answer(business_id, "hvac_filter", "every", months=2)
    assert (await house.job(business_id, "hvac_filter", date(2026, 12, 12))).every == 2
    with pytest.raises(ValueError):
        await house.answer(business_id, "hvac_filter", "done", day=date(2026, 12, 20))
    await house.edit(business_id, "chimney", on=True)
    assert (await house.job(business_id, "chimney", date(2026, 12, 12))).on


@pytest.mark.asyncio
async def test_a_tick_on_the_screen_marks_it_done_and_a_second_puts_it_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, _ids = await _ready(factory, 12)
    # 11 PM in California is already the 13th in UTC; the tick is still the 12th.
    house = HouseholdHouse(factory, clock=lambda: _at(12, 23))
    await house.edit(business_id, "dryer_vent", last_done=date(2025, 6, 1))
    rows = await house.screen_rows(business_id, date(2026, 12, 12))
    assert [r.key for r in rows if not r.done][:1] == ["dryer_vent"]
    job = await house.tick(business_id, "dryer_vent", done=True)
    assert job.last_done == date(2026, 12, 12)
    job = await house.tick(business_id, "dryer_vent", done=False)
    assert job.last_done == date(2025, 6, 1)


@pytest.mark.asyncio
async def test_not_done_keeps_history_and_a_moved_day_sends_no_second_text(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    business_id, ids = await _ready(factory, 12)
    house = HouseholdHouse(factory, clock=lambda: _at(12, 15))
    await house.edit(business_id, "dryer_vent", last_done=date(2025, 6, 1))
    await house.answer(business_id, "dryer_vent", "not_done")
    assert (await house.job(business_id, "dryer_vent", date(2026, 12, 12))).last_done == date(
        2025, 6, 1
    )
    texter = Texter()
    morning, cam = _morning(factory, _at(12))
    cam.append(ids["Cam"])
    await morning.send_due(texter)
    await house.set_settings(business_id, day=6)
    for day in (13, 14, 18):
        morning, cam = _morning(factory, _at(day))
        cam.append(ids["Cam"])
        await morning.send_due(texter)
    assert len([t for t in texter.sent if "house" in t[3]]) == 1
    morning, cam = _morning(factory, _at(20))
    cam.append(ids["Cam"])
    await morning.send_due(texter)
    assert len([t for t in texter.sent if "house" in t[3]]) == 2
