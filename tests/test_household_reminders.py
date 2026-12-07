from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.reminders import (
    DAILY,
    MONTHLY,
    ONCE,
    HouseholdReminders,
    ReminderError,
    in_quiet_hours,
    next_due,
    quiet_send_time,
    repeat_words,
)
from scheduling_fixtures import Clock, seed_business

LA = ZoneInfo("America/Los_Angeles")
CAM_PHONE = "+19255550100"


def test_quiet_hours_are_nine_pm_to_seven_am() -> None:
    assert not in_quiet_hours(datetime(2026, 12, 4, 20, 59, tzinfo=LA), LA)
    assert in_quiet_hours(datetime(2026, 12, 4, 21, tzinfo=LA), LA)
    assert in_quiet_hours(datetime(2026, 12, 5, 6, 59, tzinfo=LA), LA)
    assert not in_quiet_hours(datetime(2026, 12, 5, 7, tzinfo=LA), LA)
    late = quiet_send_time(datetime(2026, 12, 4, 22, 30, tzinfo=LA), LA)
    early = quiet_send_time(datetime(2026, 12, 5, 5, tzinfo=LA), LA)
    assert late == early == datetime(2026, 12, 5, 7, tzinfo=LA)
    noon = datetime(2026, 12, 5, 12, tzinfo=LA)
    assert quiet_send_time(noon, LA) == noon


def test_next_due_keeps_local_time_and_month_day() -> None:
    jan31 = datetime(2027, 1, 31, 9, tzinfo=LA)
    feb = next_due(jan31, repeat=MONTHLY, every=1, anchor_day=31, zone=LA)
    assert feb == datetime(2027, 2, 28, 9, tzinfo=LA)
    assert next_due(feb, repeat=MONTHLY, every=1, anchor_day=31, zone=LA) == datetime(
        2027, 3, 31, 9, tzinfo=LA
    )
    # Across the March clock change, 9 AM stays 9 AM.
    march = datetime(2027, 3, 13, 9, tzinfo=LA)
    assert next_due(march, repeat=DAILY, every=1, anchor_day=None, zone=LA) == datetime(
        2027, 3, 14, 9, tzinfo=LA
    )
    assert next_due(march, repeat=ONCE, every=1, anchor_day=None, zone=LA) is None
    assert repeat_words(MONTHLY, 1) == "every month"
    assert repeat_words(DAILY, 2) == "every 2 days"


class Texter:
    def __init__(self) -> None:
        self.sent: list[tuple[UUID, str, str, str]] = []

    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        self.sent.append((business_id, phone, text, key))


async def _household(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> tuple[UUID, dict[str, UUID]]:
    business_id = await seed_business(factory, "household")
    calendar = HouseholdCalendar(factory, clock=clock)
    ids = {
        name: await calendar.add_member(business_id, name=name, time_zone="America/Los_Angeles")
        for name in ("Cam", "Emily", "Murphy")
    }
    return business_id, ids


@pytest.mark.asyncio
async def test_reminder_texts_consenting_members_once_and_moves_on(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    due = datetime(2026, 12, 1, 9, tzinfo=LA)
    simparica = await reminders.add(
        business_id, title="Murphy's Simparica", due_at=due, repeat=MONTHLY,
        member_id=ids["Murphy"], zone=LA,
    )  # fmt: skip
    texter = Texter()

    assert await reminders.send_due(texter) == 0
    clock.advance(timedelta(hours=1))
    assert await reminders.send_due(texter) == 1
    assert await reminders.send_due(texter) == 0
    [(_, phone, text, _key)] = texter.sent
    assert phone == CAM_PHONE  # Emily never agreed, so she gets nothing.
    assert text.startswith("Reminder: Murphy's Simparica (Murphy)")
    [reminder] = await reminders.reminders(business_id)
    assert reminder.id == simparica
    assert reminder.due_at == datetime(2027, 1, 1, 9, tzinfo=LA)

    await reminders.log(business_id, "Gave Murphy his Simparica", reminder_id=simparica)
    [entry] = await reminders.logs(business_id, search="simparica")
    assert entry.member == "Murphy"
    assert (await reminders.get(business_id, simparica)).last_done_at == clock()  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_quiet_hours_hold_a_reminder_until_seven(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 20, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    await reminders.add(
        business_id, title="Trash night", due_at=datetime(2026, 12, 1, 22, tzinfo=LA), zone=LA
    )
    texter = Texter()
    clock.now = datetime(2026, 12, 1, 22, 30, tzinfo=LA)
    assert await reminders.send_due(texter) == 0
    clock.now = datetime(2026, 12, 2, 7, 0, tzinfo=LA)
    assert await reminders.send_due(texter) == 1
    assert await reminders.reminders(business_id) == []  # a one-off ends once sent


@pytest.mark.asyncio
async def test_no_texts_without_consent_and_revoked_consent_stops_them(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    await reminders.revoke_consent(business_id, ids["Cam"])
    await reminders.add(
        business_id, title="Vet", due_at=datetime(2026, 12, 1, 9, tzinfo=LA), zone=LA
    )
    clock.advance(timedelta(hours=2))
    texter = Texter()
    assert await reminders.send_due(texter) == 0
    assert texter.sent == []


@pytest.mark.asyncio
async def test_bad_reminders_are_refused(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    with pytest.raises(ReminderError):
        await reminders.add(business_id, title="Past", due_at=clock() - timedelta(hours=1), zone=LA)
    with pytest.raises(ReminderError):
        await reminders.add(business_id, title=" ", due_at=clock() + timedelta(hours=1), zone=LA)
    with pytest.raises(ReminderError):
        await reminders.member_id(business_id, "Rex")
    assert await reminders.member_id(business_id, "murphy") is not None
    with pytest.raises(ReminderError):
        await reminders.log(business_id, "Tomorrow", logged_at=clock() + timedelta(days=1))
    assert clock().tzinfo is not None and UTC


class FlakyTexter(Texter):
    def __init__(self) -> None:
        super().__init__()
        self.fail = True

    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        if self.fail:
            raise RuntimeError("telnyx said no")
        await super().send(business_id, phone, text, key=key)


@pytest.mark.asyncio
async def test_a_failed_send_is_retried_and_each_phone_has_its_own_key(
    postgres_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gvas.scheduling.household.reminders as module

    monkeypatch.setattr(module, "TEXTS_ONLY", frozenset({"cam", "emily"}))
    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 1, 8, tzinfo=LA))
    business_id, ids = await _household(factory, clock)
    reminders = HouseholdReminders(factory, clock=clock)
    await reminders.consent(business_id, ids["Cam"], CAM_PHONE, source="setup by Cameron")
    await reminders.consent(business_id, ids["Emily"], "+19255550101", source="test only")
    vet = await reminders.add(
        business_id, title="Vet", due_at=datetime(2026, 12, 1, 9, tzinfo=LA), zone=LA
    )
    clock.advance(timedelta(hours=2))
    texter = FlakyTexter()
    with pytest.raises(RuntimeError):
        await reminders.send_due(texter)
    assert [r.id for r in await reminders.reminders(business_id)] == [vet]
    texter.fail = False
    assert await reminders.send_due(texter) == 1
    keys = {key for *_, key in texter.sent}
    assert len(texter.sent) == len(keys) == 2
    # A sent one-off is still found, so "done" can be logged against it.
    assert await reminders.reminders(business_id) == []
    assert await reminders.get(business_id, vet) is not None
    await reminders.log(business_id, "Went to the vet", reminder_id=vet)
