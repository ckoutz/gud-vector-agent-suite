"""The nightly check of Oma's calendar copy against a made-up Google calendar."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.config import HouseholdScreenSettings
from gvas.domain.owner_email import OwnerEmailRequest
from gvas.infrastructure.calendar_drift_email import EmailDriftReport
from gvas.scheduling.core.sync import ExternalEvent
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.drift import Drift, NightlyCalendarDrift, calendar_drift
from scheduling_fixtures import Clock
from test_household_calendar import FakeEvents, Unused, household


def made_up(start: date) -> dict[str, list[ExternalEvent]]:
    day = start + timedelta(days=10)
    at = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=18)
    return {
        "cam": [
            ExternalEvent("w1", "Working", True, starts_on=day, ends_on=day + timedelta(days=3)),
            ExternalEvent("l1", "Lunch with Sam", False, starts_at=at,
                          ends_at=at + timedelta(hours=1), location="Cafe Rio"),
        ],
        "family": [
            # One repeating event, as Google lists it: one item per repeat.
            *(ExternalEvent(f"soccer_{n}", "Soccer", False, starts_at=at + timedelta(weeks=n),
                            ends_at=at + timedelta(weeks=n, hours=1), description="Field 3")
              for n in range(4)),
            ExternalEvent("b1", "Avery's birthday", True, starts_on=day + timedelta(days=40),
                          ends_on=day + timedelta(days=41)),
        ],
    }  # fmt: skip


async def synced(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> tuple[UUID, FakeEvents]:
    business_id, _ = await household(factory, clock)
    google = FakeEvents()
    google.by_calendar = made_up(clock().date())
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    return business_id, google


@pytest.mark.asyncio
async def test_a_fresh_copy_matches_and_each_kind_of_drift_is_counted(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory, clock = postgres_session_factory, Clock()
    business_id, google = await synced(factory, clock)
    assert await calendar_drift(factory, google, clock=clock) == {business_id: Drift(calendars=4)}

    cam, family = google.by_calendar["cam"], google.by_calendar["family"]
    cam.append(replace(cam[0], external_id="w2", title="Shift"))  # added on Google
    cam[1] = replace(cam[1], location="Cafe Rio, Suite 2")  # place edited
    family[2] = replace(family[2], title="Soccer (moved)")  # one repeat retitled
    del family[3]  # one repeat deleted
    when = family[-1].starts_on
    assert when is not None
    family[-1] = replace(family[-1], starts_on=when + timedelta(days=1),
                         ends_on=when + timedelta(days=2))  # moved a day  # fmt: skip
    found = (await calendar_drift(factory, google, clock=clock))[business_id]
    assert found == Drift(calendars=4, missing=2, extra=2, changed=2)
    assert str(found) == ("4 calendars, 6 mismatches (2 missing, 2 extra, 2 changed), 0 unreadable")

    # The next copy catches up; nothing is left over.
    clock.advance(timedelta(minutes=5))
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    assert await calendar_drift(factory, google, clock=clock) == {business_id: Drift(calendars=4)}

    google.revoked.add("emily")
    assert (await calendar_drift(factory, google, clock=clock, household=business_id))[
        business_id
    ] == Drift(calendars=4, unreadable=1)
    assert await calendar_drift(factory, google, clock=clock, household=UUID(int=1)) == {}
    # Once the sync marks it for reconnecting, it's still counted as unreadable.
    clock.advance(timedelta(minutes=5))
    await run_sync_round(factory, Unused(), Unused(), clock=clock, events=google)  # type: ignore[arg-type]
    google.revoked.clear()
    assert await calendar_drift(factory, google, clock=clock) == {
        business_id: Drift(calendars=4, unreadable=1)
    }


class Reports:
    def __init__(self) -> None:
        self.sent: list[tuple[date, dict[UUID, Drift]]] = []

    async def report(self, day: date, drift: dict[UUID, Drift]) -> None:
        self.sent.append((day, drift))


@pytest.mark.asyncio
async def test_the_count_runs_once_a_night_and_only_reads_google(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    clock = Clock(datetime(2027, 1, 5, 10, tzinfo=UTC))  # 2 AM in Los Angeles
    business_id, google = await synced(factory, clock)
    reports = Reports()
    nightly = NightlyCalendarDrift(factory, google, reports, clock=clock)
    assert await nightly.run_due() is None
    clock.advance(timedelta(hours=1))
    assert await nightly.run_due() == {business_id: Drift(calendars=4)}
    assert reports.sent == [(date(2027, 1, 5), {business_id: Drift(calendars=4)})]
    clock.advance(timedelta(hours=12))
    assert await nightly.run_due() is None
    clock.advance(timedelta(hours=12))
    assert await nightly.run_due() is not None
    assert len(reports.sent) == 2


class Mail:
    def __init__(self) -> None:
        self.sent: list[OwnerEmailRequest] = []

    async def send(self, request: OwnerEmailRequest) -> None:
        self.sent.append(request)


@pytest.mark.asyncio
async def test_the_e_mail_has_counts_only() -> None:
    mail = Mail()
    household_id = UUID(int=7)
    await EmailDriftReport(mail, "owner@example.com").report(  # type: ignore[arg-type]
        date(2027, 1, 5), {household_id: Drift(calendars=4, missing=1, changed=2)}
    )
    (sent,) = mail.sent
    assert sent.to == "owner@example.com"
    assert sent.subject == "Oma calendar check Jan 5: 3 mismatches"
    assert sent.idempotency_key == "calendar-drift:2027-01-05"
    assert sent.text == (
        "Oma's calendar copy vs Google, Tue Jan 5:\n"
        f"- household {household_id}: 4 calendars, 3 mismatches"
        " (1 missing, 0 extra, 2 changed), 0 unreadable\n"
        "\nCounts only. 0 mismatches means the copy matches Google."
    )


def test_the_nightly_check_and_the_word_index_are_off_by_default() -> None:
    screen = HouseholdScreenSettings(_env_file=None)
    assert not screen.calendar_drift and not screen.calendar_index
    assert screen.calendar_drift_to == ""
