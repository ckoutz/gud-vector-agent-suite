"""Outbox worker entrypoint.

Every provider call happens here rather than in the web request, so this
service must run continuously and separately from the web service. The loop
polls one batch at a time; SIGTERM and SIGINT stop it after the batch in flight
finishes, which leaves claimed rows to expire by lease rather than mid-command.

    gvas-worker
"""

import argparse
import asyncio
import logging
import signal
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.dispatcher import OutboxWorker, WorkerBatchReport
from gvas.composition.production import (
    ProductionRuntime,
    build_production_runtime,
    household_backups,
    household_pictures,
    pilot_telegram,
    worker_identity,
)
from gvas.config import HouseholdScreenSettings
from gvas.infrastructure.backups import Backups
from gvas.infrastructure.calendar_credentials import CalendarTokenCipher, StoredRefreshTokens
from gvas.infrastructure.calendar_drift_email import EmailDriftReport
from gvas.infrastructure.db import create_session_factory
from gvas.infrastructure.delivery_ledger import SqlChannelDeliveryLedger
from gvas.infrastructure.google_calendar import (
    GoogleAccessTokens,
    GoogleBusyCalendar,
    GoogleChangeWatch,
    GoogleEventsCalendar,
    GoogleVisitWriter,
)
from gvas.infrastructure.household_dinner import OpenAIDinnerIdeas
from gvas.infrastructure.open_meteo import open_meteo
from gvas.infrastructure.resend import ResendOwnerEmailAdapter
from gvas.infrastructure.telegram.household_text import TelegramHouseholdTexter
from gvas.infrastructure.telegram.links import TelegramLinks
from gvas.infrastructure.telnyx.api import TelnyxMessagingApiSender
from gvas.infrastructure.telnyx.household_text import TelnyxHouseholdTexter
from gvas.infrastructure.telnyx.installations import parse_telnyx_installations
from gvas.infrastructure.visit_messages import VisitMessenger
from gvas.interfaces.logging_setup import configure_logging
from gvas.pilot.removal import PilotRemoval
from gvas.scheduling.core.engine import SchedulingEngine
from gvas.scheduling.core.sync_job import run_sync_round
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.dinner import HouseholdDinner, flying_today
from gvas.scheduling.household.drift import NightlyCalendarDrift
from gvas.scheduling.household.joins import HouseholdJoins
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.pictures import HouseholdPictures
from gvas.scheduling.household.reminders import HouseholdReminders, ReminderTexter
from gvas.scheduling.household.routines import HouseholdChoreRules
from gvas.scheduling.household.timers import HouseholdTimers
from gvas.scheduling.household.weather import HouseholdWeather

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def build_worker(runtime: ProductionRuntime) -> OutboxWorker:
    settings = runtime.settings.worker
    application = runtime.application
    return OutboxWorker(
        application.outbox,
        application.dispatcher,
        now=_utcnow,
        worker_id=worker_identity(settings.id_prefix),
        batch_size=settings.batch_size,
        lease_ttl=timedelta(seconds=settings.lease_seconds),
        retry_in=timedelta(seconds=settings.retry_seconds),
        failure_notices=application.failure_notice_service,
    )


async def _sweep_sandboxes(runtime: ProductionRuntime) -> None:
    if runtime.sandboxes is None:
        return
    try:
        await runtime.sandboxes.sweep()
    except Exception:
        logger.exception("demo sandbox sweep failed; retrying next round")


SCHEDULE_SWEEP_SECONDS = 60
#: How often the worker looks for timers that just ended and texts them.
TIMER_CHECK_SECONDS = 5


async def _sweep_schedules(scheduling: SchedulingEngine, messenger: VisitMessenger) -> None:
    """Lapse old holds, expire approvals nobody gave in time and queue the
    visit messages now due."""

    try:
        result = await scheduling.sweep()
        await messenger.run_due()
    except Exception:
        logger.exception("scheduling sweep failed; retrying next round")
        return
    if result.approvals_expired or result.approval_reminders_due:
        logger.info(
            "scheduling sweep: %d approvals expired, %d reminders due",
            len(result.approvals_expired),
            len(result.approval_reminders_due),
        )


CalendarSync = tuple[
    GoogleBusyCalendar, GoogleVisitWriter, GoogleChangeWatch | None, GoogleEventsCalendar
]


def build_calendar_sync(
    runtime: ProductionRuntime, sessions: async_sessionmaker[AsyncSession]
) -> CalendarSync | None:
    """Google read and write, or None until the OAuth client and token key
    are set. A malformed token key fails here, at startup."""

    google = runtime.settings.google
    if not google.is_configured:
        return None
    tokens = GoogleAccessTokens(
        runtime.http_client,
        client_id=google.oauth_client_id,
        client_secret=google.oauth_client_secret,
        refresh_token=StoredRefreshTokens(sessions, CalendarTokenCipher(google.token_key)),
    )
    watcher = (
        GoogleChangeWatch(
            runtime.http_client,
            tokens,
            address=google.notify_url,
            secret=google.oauth_client_secret,
        )
        if google.notify_url
        else None
    )
    return (
        GoogleBusyCalendar(runtime.http_client, tokens),
        GoogleVisitWriter(runtime.http_client, tokens),
        watcher,
        GoogleEventsCalendar(runtime.http_client, tokens),
    )


async def _sync_calendars(
    sessions: async_sessionmaker[AsyncSession], calendar_sync: CalendarSync
) -> None:
    try:
        provider, writer, watcher, events = calendar_sync
        result = await run_sync_round(sessions, provider, writer, watcher=watcher, events=events)
    except Exception:
        logger.exception("outside calendar sync failed; retrying next round")
        return
    if result.reconnect or result.failed:
        logger.warning(
            "outside calendar sync: %d need reconnect, %d failed", result.reconnect, result.failed
        )


def build_household_texter(
    runtime: ProductionRuntime, sessions: async_sessionmaker[AsyncSession]
) -> ReminderTexter | None:
    """Mom Bot's reminder texts, or None until a household number is set.
    The pilot sends them over its launch-locked Telegram bot instead."""

    if runtime.settings.pilot.enabled:
        return TelegramHouseholdTexter(
            pilot_telegram(runtime.settings, runtime.http_client),
            TelegramLinks(sessions),
            SqlChannelDeliveryLedger(sessions),
        )
    telnyx = runtime.settings.telnyx
    if not (telnyx.is_configured and telnyx.household_installations):
        return None
    return TelnyxHouseholdTexter(
        TelnyxMessagingApiSender(telnyx, runtime.http_client),
        parse_telnyx_installations(telnyx.household_installations),
        SqlChannelDeliveryLedger(sessions),
        messaging_profile_id=telnyx.messaging_profile_id or None,
        # A phone that joined and said YES keeps getting texts until its YES is revoked.
        joined=HouseholdJoins(sessions).phones,
    )


def build_calendar_drift(
    runtime: ProductionRuntime,
    sessions: async_sessionmaker[AsyncSession],
    calendar_sync: "CalendarSync | None",
) -> NightlyCalendarDrift | None:
    """The nightly copy-vs-Google count, only when switched on."""

    screen = HouseholdScreenSettings()
    if not screen.calendar_drift or calendar_sync is None:
        return None
    to = screen.calendar_drift_to.strip()
    report = (
        EmailDriftReport(ResendOwnerEmailAdapter(runtime.settings.resend, runtime.http_client), to)
        if to
        else None
    )
    return NightlyCalendarDrift(sessions, calendar_sync[3], report)


async def _check_drift(drift: NightlyCalendarDrift) -> None:
    try:
        await drift.run_due()
    except Exception:
        logger.exception("calendar drift check failed; trying again next round")


async def _send_reminders(reminders: HouseholdReminders, texter: ReminderTexter) -> None:
    try:
        sent = await reminders.send_due(texter)
    except Exception:
        logger.exception("household reminders failed; retrying next round")
        return
    if sent:
        logger.info("household reminders: %d sent", sent)


async def _send_timer_texts(
    timers: HouseholdTimers, reminders: HouseholdReminders, texter: ReminderTexter
) -> None:
    async def phones(household: UUID) -> dict[UUID, str]:
        return {r.member_id: r.phone for r in await reminders.recipients(household) if r.member_id}

    try:
        sent = await timers.send_texts(texter, phones)
    except Exception:
        logger.exception("household timer texts failed; checking again next round")
        return
    if sent:
        logger.info("household timer texts: %d sent", sent)


async def _send_morning(morning: HouseholdMorning, texter: ReminderTexter | None) -> None:
    try:
        sent = await morning.send_due(texter)
    except Exception:
        logger.exception("household morning texts failed; retrying next round")
        return
    if sent:
        logger.info("household morning texts: %d sent", sent)


async def _send_dinner(dinner: HouseholdDinner, texter: ReminderTexter | None) -> None:
    try:
        await dinner.send_due(texter)
    except Exception:
        logger.exception("household dinner failed; retrying next round")


async def _send_todo_notices(todos: HouseholdChores, texter: ReminderTexter) -> None:
    try:
        await todos.send_notices(texter)
    except Exception:
        logger.exception("household to-do notices failed; retrying next round")


async def _decide_chores(rules: HouseholdChoreRules) -> None:
    try:
        await rules.decide_all()
    except Exception:
        logger.exception("household chores failed; retrying next round")


async def _sweep_pictures(pictures: HouseholdPictures) -> None:
    try:
        purged = await pictures.sweep()
    except Exception:
        logger.exception("household pictures sweep failed; retrying next round")
        return
    if purged:
        logger.info("household pictures: %d deleted for good", purged)


async def _forget_pilot_texts(removal: PilotRemoval) -> None:
    try:
        forgotten = await removal.forget_old_messages()
    except Exception:
        logger.exception("pilot 90-day text sweep failed; retrying next round")
        return
    if forgotten.texts or forgotten.replies or forgotten.commands:
        logger.info(
            "pilot texts older than 90 days deleted: %d texts, %d replies, %d confirmations",
            forgotten.texts, forgotten.replies, forgotten.commands,
        )  # fmt: skip


async def _back_up(backups: Backups) -> None:
    try:
        await backups.run_due()
    except Exception:
        logger.exception("daily backup failed; retrying next round")


async def run_worker(runtime: ProductionRuntime, stopping: asyncio.Event) -> int:
    worker = build_worker(runtime)
    schedule_sessions = create_session_factory(runtime.engine)
    scheduling = SchedulingEngine(schedule_sessions)
    messenger = VisitMessenger(
        schedule_sessions,
        organizer_email=runtime.settings.resend.reply_to_address
        or runtime.settings.resend.from_address,
        link_base_url=runtime.settings.intake.decision_link_base_url,
    )
    calendar_sync = build_calendar_sync(runtime, schedule_sessions)
    calendar_drift = build_calendar_drift(runtime, schedule_sessions, calendar_sync)
    household_texter = build_household_texter(runtime, schedule_sessions)
    reminders = HouseholdReminders(schedule_sessions)
    timers = HouseholdTimers(schedule_sessions) if HouseholdScreenSettings().timer_texts else None
    next_timer_check = time.monotonic()
    chore_rules = HouseholdChoreRules(schedule_sessions)
    pictures = household_pictures(runtime.settings, runtime.http_client, schedule_sessions)
    todos = HouseholdChores(schedule_sessions)
    dinner = HouseholdDinner(
        schedule_sessions,
        OpenAIDinnerIdeas(runtime.settings.openai, runtime.http_client),
        flying=flying_today(schedule_sessions),
    )
    morning = HouseholdMorning(
        schedule_sessions, HouseholdWeather(schedule_sessions, open_meteo(runtime.http_client))
    )
    backups = household_backups(runtime)
    # Only the pilot service forgets old texts; the household keeps every one.
    pilot_removal = PilotRemoval(schedule_sessions) if runtime.settings.pilot.enabled else None
    poll_seconds = runtime.settings.worker.poll_seconds
    sweep_every = runtime.settings.demo.sandbox_sweep_minutes * 60
    next_sweep = time.monotonic()
    next_schedule_sweep = time.monotonic()
    batches = 0
    while not stopping.is_set():
        if time.monotonic() >= next_sweep:
            await _sweep_sandboxes(runtime)
            next_sweep = time.monotonic() + sweep_every
        if timers is not None and household_texter is not None:
            if time.monotonic() >= next_timer_check:
                await _send_timer_texts(timers, reminders, household_texter)
                next_timer_check = time.monotonic() + TIMER_CHECK_SECONDS
        if time.monotonic() >= next_schedule_sweep:
            await _sweep_schedules(scheduling, messenger)
            if calendar_sync is not None:
                await _sync_calendars(schedule_sessions, calendar_sync)
            if household_texter is not None:
                await _send_reminders(reminders, household_texter)
                await _send_todo_notices(todos, household_texter)
            await _send_morning(morning, household_texter)
            await _send_dinner(dinner, household_texter)
            await _decide_chores(chore_rules)
            if pictures is not None:
                await _sweep_pictures(pictures)
            if pilot_removal is not None:
                await _forget_pilot_texts(pilot_removal)
            if backups is not None:
                await _back_up(backups)
            if calendar_drift is not None:
                await _check_drift(calendar_drift)
            next_schedule_sweep = time.monotonic() + SCHEDULE_SWEEP_SECONDS
        report: WorkerBatchReport = await worker.run_once()
        batches += 1
        if report.claimed == 0:
            try:
                await asyncio.wait_for(stopping.wait(), timeout=poll_seconds)
            except TimeoutError:
                continue
    return batches


async def _main() -> int:
    runtime = build_production_runtime()
    configure_logging(runtime.settings.app.log_level)
    logger.info(
        "worker started poll=%ss batch=%d lease=%ss retry=%ss",
        runtime.settings.worker.poll_seconds,
        runtime.settings.worker.batch_size,
        runtime.settings.worker.lease_seconds,
        runtime.settings.worker.retry_seconds,
    )
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for received in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(received, stopping.set)
    try:
        batches = await run_worker(runtime, stopping)
    finally:
        await runtime.aclose()
    logger.info("worker stopped after %d batches", batches)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the GVAS outbox worker")
    parser.parse_args(argv)
    return asyncio.run(_main())


if __name__ == "__main__":
    raise SystemExit(main())
