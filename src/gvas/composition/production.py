"""Production wiring: concrete providers, the mounted ingress, and settings.

``build_application`` stays provider-neutral so tests can inject fakes; this
module is the only place that decides which providers the deployment uses. It
also refuses to start when a required setting is absent, because a half
configured process would accept Slack events and then fail every command in the
worker instead of failing the deploy.

Completeness review stays deterministic (marker reviewer), but a review may
only complete once the OpenAI contradiction pass has cleared it. Evidence
attribution stays deterministic (marker attributor); the OpenAI annotator only
adds verbatim supporting excerpts to items the markers satisfied and is skipped
on any failure. Report generation remains deterministic. Swapping a model in or
out is a change to this module and the ports it fills, not to the application.
"""

import logging
import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gvas.application.channel_policy import ChannelWorkflowPolicy
from gvas.application.checklist_evidence import MarkerChecklistEvidenceAttributor
from gvas.application.completeness_review import MarkerCompletenessReviewer
from gvas.application.contradiction_guard import GuardedCompletenessReviewer
from gvas.application.deterministic_report import DeterministicReportGenerator
from gvas.application.docx_report import DocxReportRenderer
from gvas.application.guarded_checklist_evidence import GuardedChecklistEvidenceAttributor
from gvas.application.public_quotes import DEFAULT_DEPLOYMENT
from gvas.application.quotes import SiteAwareQuoteDelivery
from gvas.composition import Application, ApplicationPorts, build_application
from gvas.composition.household_tools import plain_text, without_name
from gvas.composition.pilot import PILOT_CATEGORIES, PILOT_READER_PROMPT, PausedLinks
from gvas.composition.report_publication import ReportArtifactAccess
from gvas.config import (
    BackupSettings,
    CostCeilingSettings,
    DatabaseUrlError,
    DemoSettings,
    FlightAwareSettings,
    GoogleCalendarSettings,
    HouseholdConnectorSettings,
    HouseholdPushSettings,
    HouseholdScreenSettings,
    IntakeSettings,
    ObjectStorageSettings,
    OpenAISettings,
    PilotSettings,
    PublicApiSettings,
    ResendSettings,
    Settings,
    WorkerSettings,
    require_managed_postgres_url,
)
from gvas.domain.identifiers import BusinessId
from gvas.domain.ports import (
    AttachmentAccessPort,
    CustomerQuoteDeliveryPort,
    CustomerTextDeliveryPort,
    OwnerReplyPort,
    QuoteDraftingPort,
)
from gvas.domain.usage import UsageCeilingGuard, UsageCeilings
from gvas.infrastructure.adsb import first_answer, readsb
from gvas.infrastructure.aeroapi import AeroApi
from gvas.infrastructure.backups import Backups, R2BackupStore
from gvas.infrastructure.calendar import IcsCalendarFeed
from gvas.infrastructure.calendar_credentials import CalendarTokenCipher, StoredRefreshTokens
from gvas.infrastructure.calendly.api import CalendlyAppointmentLookup
from gvas.infrastructure.calendly.availability import CalendlyAvailability
from gvas.infrastructure.calendly.calendar import CalendlyBookedEvents
from gvas.infrastructure.calendly.composition import build_calendly_webhook_router
from gvas.infrastructure.calendly.config import (
    CalendlyInstallationError,
    CalendlySettings,
    parse_calendly_installations,
)
from gvas.infrastructure.db import create_engine, create_session_factory
from gvas.infrastructure.delivery_ledger import SqlChannelDeliveryLedger
from gvas.infrastructure.demo import (
    DemoAvailability,
    DemoBookedEvents,
    LoggedCustomerEmail,
    LoggedCustomerText,
    LoggedOwnerEmail,
    LoggedOwnerReply,
    LoggedPortalLoginEmail,
    LoggedReportEmail,
    LoggedVisitEmail,
    NoAttachments,
)
from gvas.infrastructure.google_calendar import GoogleAccessTokens
from gvas.infrastructure.google_connect import GoogleCalendarConnect
from gvas.infrastructure.house_pros import OpenAIProFinder
from gvas.infrastructure.household_dinner import OpenAIDinnerIdeas
from gvas.infrastructure.household_google import HouseholdEventWriter, HouseholdGoogleConnect
from gvas.infrastructure.household_pictures import (
    OpenAIPictureReader,
    PillowPictureCleaner,
    R2PictureStore,
)
from gvas.infrastructure.object_storage import R2ObjectStorage
from gvas.infrastructure.open_meteo import open_meteo, open_meteo_zip
from gvas.infrastructure.openai_checklist_evidence import OpenAIChecklistEvidenceAnnotator
from gvas.infrastructure.openai_contradiction_guard import OpenAIContradictionGuard
from gvas.infrastructure.openai_intake_agent import OpenAIIntakeAgent
from gvas.infrastructure.openai_owner_assistant import OpenAIOwnerAssistant
from gvas.infrastructure.openai_quote_drafting import OpenAIFreeTextQuoteDrafter
from gvas.infrastructure.openai_transcription import OpenAITranscriber
from gvas.infrastructure.openai_voice import OpenAIVoice
from gvas.infrastructure.opensky import opensky
from gvas.infrastructure.owner_assistant_alerts import EmailOwnerAssistantAlerts
from gvas.infrastructure.owner_reply_routing import ChannelOwnerReplyRouter
from gvas.infrastructure.places import OpenAIPlaceFinder
from gvas.infrastructure.portal import PortalQuoteDelivery, PortalSettings, SqlPortalHandoffLedger
from gvas.infrastructure.quote_drafting import (
    DeterministicQuoteDrafter,
    ModelAssistedQuoteDrafter,
)
from gvas.infrastructure.reporting_unit_of_work import SqlReportUnitOfWorkFactory
from gvas.infrastructure.repositories import SqlBusinessRepository
from gvas.infrastructure.resend import (
    ResendOwnerEmailAdapter,
    ResendPortalLoginEmailAdapter,
    ResendQuoteDeliveryAdapter,
    ResendReportEmailAdapter,
    ResendVisitEmailAdapter,
)
from gvas.infrastructure.scheduler_switch import (
    SchedulerBookedEvents,
    SchedulerRouter,
    build_engine_availability,
)
from gvas.infrastructure.slack.api import (
    SlackFileAttachmentAccess,
    SlackWebApiChatPoster,
    SlackWebApiFileUploader,
)
from gvas.infrastructure.slack.composition import (
    build_slack_event_router,
    build_slack_owner_reply_adapter,
)
from gvas.infrastructure.slack.config import SlackSettings
from gvas.infrastructure.slack.installations import (
    SLACK_SOURCE_NAMESPACE,
    SlackInstallationError,
    parse_slack_installations,
)
from gvas.infrastructure.stripe import (
    StripeCheckout,
    StripeSettings,
    StripeWebhookVerifier,
)
from gvas.infrastructure.telegram.api import LockedTelegram, TelegramBotApi
from gvas.infrastructure.telegram.config import TelegramSettings
from gvas.infrastructure.telegram.delivery import TelegramOwnerReplyAdapter
from gvas.infrastructure.telegram.ingress import TELEGRAM_SOURCE_NAMESPACE, TelegramIngress
from gvas.infrastructure.telegram.links import TelegramLinks
from gvas.infrastructure.telnyx.api import TelnyxMessagingApiSender
from gvas.infrastructure.telnyx.composition import (
    build_telnyx_owner_reply_adapter,
    build_telnyx_webhook_router,
    sms_quotes_only_policy,
)
from gvas.infrastructure.telnyx.config import TelnyxSettings
from gvas.infrastructure.telnyx.customer_text import TelnyxCustomerTextAdapter
from gvas.infrastructure.telnyx.household_text import TelnyxHouseholdTexter
from gvas.infrastructure.telnyx.installations import (
    TELNYX_SOURCE_NAMESPACE,
    TelnyxInstallationError,
    parse_telnyx_installations,
)
from gvas.infrastructure.usage_ledger import SqlUsageLedger
from gvas.infrastructure.visit_links import VisitLinkService
from gvas.infrastructure.web_push import WebPusher
from gvas.interfaces.http.app import create_app
from gvas.interfaces.http.connector import create_household_connector_router
from gvas.interfaces.http.google_calendar import create_google_notify_router
from gvas.interfaces.http.household import (
    create_household_approval_router,
    create_household_display_router,
    create_household_google_router,
)
from gvas.interfaces.http.owner import create_owner_router
from gvas.interfaces.http.pilot_setup import create_pilot_setup_router
from gvas.interfaces.http.portal import create_portal_router
from gvas.interfaces.http.public import PerIpRateLimiter, create_public_router
from gvas.interfaces.http.telegram import create_telegram_router
from gvas.interfaces.http.visits import create_visit_router
from gvas.interfaces.logging_setup import configure_logging
from gvas.pilot.calendar import PilotEventWriter
from gvas.pilot.families import PilotFamilies
from gvas.pilot.payments import PilotPayments
from gvas.scheduling.core.engine import SchedulingEngine
from gvas.scheduling.field_service.booking import FieldServiceScheduling
from gvas.scheduling.household.approvals import HouseholdApprovals
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.connector import HouseholdConnector
from gvas.scheduling.household.day_stickers import HouseholdDayStickers
from gvas.scheduling.household.dinner import HouseholdDinner, flying_today
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.display_events import HouseholdDisplayEvents
from gvas.scheduling.household.flight_route import HouseholdFlightRoutes
from gvas.scheduling.household.flights import KEEP as FLIGHT_KEEP
from gvas.scheduling.household.flights import LOOKUP_CREDITS, HouseholdFlights
from gvas.scheduling.household.groceries import HouseholdGroceries
from gvas.scheduling.household.house import HouseholdHouse
from gvas.scheduling.household.house_pros import HouseholdHousePros
from gvas.scheduling.household.joins import HouseholdJoins
from gvas.scheduling.household.morning import HouseholdMorning
from gvas.scheduling.household.pictures import HouseholdPictures
from gvas.scheduling.household.reminders import EVERYONE, HouseholdReminders
from gvas.scheduling.household.routines import HouseholdChoreRules
from gvas.scheduling.household.screen import HouseholdScreen
from gvas.scheduling.household.timers import HouseholdTimers
from gvas.scheduling.household.voice import HouseholdVoice
from gvas.scheduling.household.weather import HouseholdWeather
from gvas.scheduling.household.words import HouseholdWords

if TYPE_CHECKING:
    from gvas.interfaces.demo_sandboxes import DemoSandboxes

logger = logging.getLogger(__name__)

R2_SETTING_NAMES = (
    "GVAS_R2_ACCOUNT_ID",
    "GVAS_R2_BUCKET",
    "GVAS_R2_ACCESS_KEY_ID",
    "GVAS_R2_SECRET_ACCESS_KEY",
)


class ProductionConfigurationError(RuntimeError):
    """Raised at startup when required settings are missing or malformed.

    The message names the environment variables only; values never appear.
    """


@dataclass(frozen=True)
class ProductionSettings:
    app: Settings
    slack: SlackSettings
    openai: OpenAISettings
    resend: ResendSettings
    worker: WorkerSettings
    storage: ObjectStorageSettings = field(default_factory=ObjectStorageSettings)
    backup: BackupSettings = field(default_factory=BackupSettings)
    telnyx: TelnyxSettings = field(default_factory=TelnyxSettings)
    calendly: CalendlySettings = field(default_factory=CalendlySettings)
    portal: PortalSettings = field(default_factory=PortalSettings)
    stripe: StripeSettings = field(default_factory=StripeSettings)
    public_api: PublicApiSettings = field(default_factory=PublicApiSettings)
    cost_ceilings: CostCeilingSettings = field(default_factory=CostCeilingSettings)
    intake: IntakeSettings = field(default_factory=IntakeSettings)
    demo: DemoSettings = field(default_factory=DemoSettings)
    google: GoogleCalendarSettings = field(default_factory=GoogleCalendarSettings)
    household_push: HouseholdPushSettings = field(default_factory=HouseholdPushSettings)
    pilot: PilotSettings = field(default_factory=PilotSettings)
    telegram: TelegramSettings = field(default_factory=TelegramSettings)

    def usage_ceilings(self) -> UsageCeilings:
        return UsageCeilings(
            transcription_seconds=self.cost_ceilings.transcription_seconds,
            review_tokens=self.cost_ceilings.review_tokens,
        )


def load_production_settings() -> ProductionSettings:
    settings = ProductionSettings(
        app=Settings(),
        slack=SlackSettings(),
        openai=OpenAISettings(),
        resend=ResendSettings(),
        worker=WorkerSettings(),
        storage=ObjectStorageSettings(),
        backup=BackupSettings(),
        telnyx=TelnyxSettings(),
        calendly=CalendlySettings(),
        portal=PortalSettings(),
        stripe=StripeSettings(),
        public_api=PublicApiSettings(),
        cost_ceilings=CostCeilingSettings(),
        intake=IntakeSettings(),
        demo=DemoSettings(),
        google=GoogleCalendarSettings(),
        household_push=HouseholdPushSettings(),
        pilot=PilotSettings(),
        telegram=TelegramSettings(),
    )
    if settings.demo.mode and settings.pilot.enabled:
        raise ProductionConfigurationError(
            "GVAS_DEMO_MODE and GVAS_PILOT_ENABLED are separate services"
        )
    if settings.demo.mode:
        _require_demo_isolation(settings)
        return settings
    if settings.pilot.enabled:
        _require_pilot_isolation(settings)
        return settings
    missing = [
        name
        for name, present in (
            # The localhost default exists for development; a deployed process
            # that inherited it would quietly run against nothing.
            (
                "GVAS_DATABASE_URL or DATABASE_URL",
                "database_url" in settings.app.model_fields_set and bool(settings.app.database_url),
            ),
            ("GVAS_SLACK_SIGNING_SECRET", bool(settings.slack.signing_secret)),
            ("GVAS_SLACK_BOT_TOKEN", bool(settings.slack.bot_token)),
            ("GVAS_SLACK_INSTALLATIONS", bool(settings.slack.installations)),
            ("GVAS_OPENAI_API_KEY", settings.openai.is_configured),
            ("GVAS_RESEND_API_KEY", bool(settings.resend.api_key)),
            ("GVAS_RESEND_FROM_ADDRESS", bool(settings.resend.from_address)),
        )
        if not present
    ]
    if missing:
        raise ProductionConfigurationError(f"missing required settings: {', '.join(missing)}")
    _require_managed_database(settings.app.database_url)
    _require_single_owner(settings.slack.installations)
    _require_complete_object_storage(settings.storage)
    _require_complete_telnyx_channel(settings.telnyx)
    _require_separate_household_numbers(settings.telnyx)
    _require_same_business(settings.slack.installations, settings.telnyx)
    _require_complete_calendly_lookup(settings.calendly)
    _require_complete_portal_handoff(settings.portal)
    _require_complete_stripe_checkout(settings.stripe)
    return settings


# Stripe test-mode secret and restricted keys; anything else could be live.
STRIPE_TEST_KEY_PREFIXES = ("sk_test_", "rk_test_")


def _require_demo_isolation(settings: ProductionSettings) -> None:
    """A demo runs a fictional business with nothing sent, so it must not
    hold a single credential that could reach a real person or account.

    It needs only its own database and the model key behind Gus. E-mail,
    texts, Slack, Calendly, the external portal and object storage must be
    unset (the demo logs or generates them instead), and Stripe, if set at
    all, must be a test-mode key. Names are reported, never values.
    """

    missing = [
        name
        for name, present in (
            (
                "GVAS_DATABASE_URL or DATABASE_URL",
                "database_url" in settings.app.model_fields_set and bool(settings.app.database_url),
            ),
            ("GVAS_OPENAI_API_KEY", settings.openai.is_configured),
        )
        if not present
    ]
    if missing:
        raise ProductionConfigurationError(f"missing required settings: {', '.join(missing)}")
    _require_managed_database(settings.app.database_url)
    storage = settings.storage
    held = [
        name
        for name, present in (
            ("GVAS_SLACK_SIGNING_SECRET", bool(settings.slack.signing_secret)),
            ("GVAS_SLACK_BOT_TOKEN", bool(settings.slack.bot_token)),
            ("GVAS_SLACK_INSTALLATIONS", bool(settings.slack.installations)),
            ("GVAS_RESEND_API_KEY", bool(settings.resend.api_key)),
            *settings.telnyx.required_settings.items(),
            ("GVAS_TELNYX_MESSAGING_PROFILE_ID", bool(settings.telnyx.messaging_profile_id)),
            *settings.calendly.required_settings.items(),
            ("GVAS_CALENDLY_WEBHOOK_SIGNING_KEY", bool(settings.calendly.webhook_signing_key)),
            *settings.portal.required_settings.items(),
            *zip(
                R2_SETTING_NAMES,
                (
                    bool(storage.account_id),
                    bool(storage.bucket),
                    bool(storage.access_key_id),
                    bool(storage.secret_access_key),
                ),
                strict=True,
            ),
        )
        if present
    ]
    if held:
        raise ProductionConfigurationError(
            f"demo mode sends nothing, so these must be unset: {', '.join(held)}"
        )
    _require_complete_stripe_checkout(settings.stripe)
    secret_key = settings.stripe.secret_key
    if secret_key and not secret_key.startswith(STRIPE_TEST_KEY_PREFIXES):
        raise ProductionConfigurationError(
            "demo mode only accepts a Stripe test-mode key in GVAS_STRIPE_SECRET_KEY"
        )
    if settings.stripe.is_configured and settings.stripe.deployment == DEFAULT_DEPLOYMENT:
        # The demo shares production's Stripe test account; untagged or
        # production-tagged events are production's, so the demo needs its own name.
        raise ProductionConfigurationError(
            "demo mode with Stripe needs its own GVAS_STRIPE_DEPLOYMENT (e.g. demo)"
        )


def _require_pilot_isolation(settings: ProductionSettings) -> None:
    """The friends' pilot is its own service and database, reached only by
    its Telegram bot. It must hold none of Güd Vector's channels (Slack,
    texts, Calendly, the portal, Google) and only a Stripe test key, and
    before launch the bot needs the users it is locked to. Names only."""

    telegram = settings.telegram
    missing = [
        name
        for name, present in (
            (
                "GVAS_DATABASE_URL or DATABASE_URL",
                "database_url" in settings.app.model_fields_set and bool(settings.app.database_url),
            ),
            ("GVAS_OPENAI_API_KEY", settings.openai.is_configured),
            # E-mail is how Cameron hears a family is near its month's texts.
            ("GVAS_RESEND_API_KEY", bool(settings.resend.api_key)),
            ("GVAS_RESEND_FROM_ADDRESS", bool(settings.resend.from_address)),
            ("GVAS_TELEGRAM_BOT_TOKEN", bool(telegram.bot_token)),
            ("GVAS_TELEGRAM_WEBHOOK_SECRET", bool(telegram.webhook_secret)),
            ("GVAS_TELEGRAM_BOT_USERNAME", bool(telegram.bot_username)),
            (
                "GVAS_TELEGRAM_ALLOWED_USER_IDS",
                telegram.launched or bool(telegram.allowed_user_ids.strip()),
            ),
        )
        if not present
    ]
    if missing:
        raise ProductionConfigurationError(f"missing required settings: {', '.join(missing)}")
    try:
        telegram.lock  # noqa: B018
    except ValueError as error:
        raise ProductionConfigurationError(
            "GVAS_TELEGRAM_ALLOWED_USER_IDS must be numeric Telegram user ids"
        ) from error
    _require_managed_database(settings.app.database_url)
    held = [
        name
        for name, present in (
            ("GVAS_DEMO_MODE", settings.demo.mode),
            ("GVAS_SLACK_SIGNING_SECRET", bool(settings.slack.signing_secret)),
            ("GVAS_SLACK_BOT_TOKEN", bool(settings.slack.bot_token)),
            ("GVAS_SLACK_INSTALLATIONS", bool(settings.slack.installations)),
            *settings.telnyx.required_settings.items(),
            ("GVAS_TELNYX_MESSAGING_PROFILE_ID", bool(settings.telnyx.messaging_profile_id)),
            *settings.calendly.required_settings.items(),
            ("GVAS_CALENDLY_WEBHOOK_SIGNING_KEY", bool(settings.calendly.webhook_signing_key)),
            *settings.portal.required_settings.items(),
            ("GVAS_GOOGLE_OAUTH_CLIENT_ID", bool(settings.google.oauth_client_id)),
            ("GVAS_GOOGLE_OAUTH_CLIENT_SECRET", bool(settings.google.oauth_client_secret)),
        )
        if present
    ]
    if held:
        raise ProductionConfigurationError(
            f"the pilot holds none of Güd Vector's channels, so these must be unset: "
            f"{', '.join(held)}"
        )
    _require_complete_stripe_checkout(settings.stripe)
    secret_key = settings.stripe.secret_key
    if secret_key and not secret_key.startswith(STRIPE_TEST_KEY_PREFIXES):
        raise ProductionConfigurationError(
            "the pilot only accepts a Stripe test-mode key in GVAS_STRIPE_SECRET_KEY"
        )
    pilot = settings.pilot
    if bool(pilot.payment_link) != bool(pilot.stripe_webhook_secret):
        raise ProductionConfigurationError(
            "set GVAS_PILOT_PAYMENT_LINK and GVAS_PILOT_STRIPE_WEBHOOK_SECRET together"
        )
    if pilot.payment_link and not pilot.payment_link.startswith("https://buy.stripe.com/"):
        raise ProductionConfigurationError("GVAS_PILOT_PAYMENT_LINK must be a Stripe Payment Link")
    # Test-mode Payment Links read buy.stripe.com/test_...; no real charges before launch.
    if pilot.payment_link and not pilot.payments_live and "/test_" not in pilot.payment_link:
        raise ProductionConfigurationError(
            "before launch GVAS_PILOT_PAYMENT_LINK must be a test-mode link "
            "(GVAS_PILOT_PAYMENTS_LIVE stays off)"
        )
    if pilot.payment_link and pilot.payments_live and "/test_" in pilot.payment_link:
        raise ProductionConfigurationError(
            "GVAS_PILOT_PAYMENTS_LIVE needs a live GVAS_PILOT_PAYMENT_LINK, not a test one"
        )


def _require_complete_object_storage(storage: ObjectStorageSettings) -> None:
    """Object storage is optional, but half of it is a misconfiguration.

    With no ``GVAS_R2_*`` set the DOCX is delivered to the channel only; with
    all of them set it is also kept in the bucket. Some-but-not-all means the
    operator intended durability and would silently not get it.
    """

    present = (
        bool(storage.account_id),
        bool(storage.bucket),
        bool(storage.access_key_id),
        bool(storage.secret_access_key),
    )
    if any(present) and not all(present):
        missing = [name for name, ok in zip(R2_SETTING_NAMES, present, strict=True) if not ok]
        raise ProductionConfigurationError(
            f"object storage is partially configured; missing: {', '.join(missing)}"
        )


def _require_complete_calendly_lookup(settings: CalendlySettings) -> None:
    """Calendly is optional as a set: with neither variable set a quote must
    carry ``customer:``; with only one set the deployment must not start."""

    if settings.is_partially_configured:
        missing = [name for name, present in settings.required_settings.items() if not present]
        raise ProductionConfigurationError(
            f"calendly lookup is partially configured; missing: {', '.join(missing)}"
        )
    if not settings.is_configured:
        if settings.webhook_signing_key:
            raise ProductionConfigurationError(
                "GVAS_CALENDLY_WEBHOOK_SIGNING_KEY requires "
                "GVAS_CALENDLY_TOKEN and GVAS_CALENDLY_INSTALLATIONS"
            )
        return
    try:
        parse_calendly_installations(settings.installations)
    except CalendlyInstallationError as error:
        raise ProductionConfigurationError(f"GVAS_CALENDLY_INSTALLATIONS: {error}") from error


def _require_complete_portal_handoff(settings: PortalSettings) -> None:
    """The portal is optional as a set: with neither variable set approved
    quotes are emailed; with only one set the deployment must not start."""

    if settings.is_partially_configured:
        missing = [name for name, present in settings.required_settings.items() if not present]
        raise ProductionConfigurationError(
            f"portal handoff is partially configured; missing: {', '.join(missing)}"
        )


def _require_complete_stripe_checkout(settings: StripeSettings) -> None:
    """Card checkout is optional as a set: with neither variable set the quote
    accept route answers 503; with only one set the deployment must not start."""

    if settings.is_partially_configured:
        missing = [name for name, present in settings.required_settings.items() if not present]
        raise ProductionConfigurationError(
            f"card checkout is partially configured; missing: {', '.join(missing)}"
        )


def _require_complete_telnyx_channel(settings: TelnyxSettings) -> None:
    """Telnyx is optional as a set: all of it or none of it.

    A deployment that set the webhook key but not the API key would ingest
    texts and then fail every reply in the worker, so it must not start.
    """

    if settings.is_partially_configured:
        missing = [name for name, present in settings.required_settings.items() if not present]
        raise ProductionConfigurationError(
            f"telnyx channel is partially configured; missing: {', '.join(missing)}"
        )
    if not settings.is_configured:
        return
    try:
        installations = parse_telnyx_installations(settings.installations)
    except TelnyxInstallationError as error:
        raise ProductionConfigurationError(f"GVAS_TELNYX_INSTALLATIONS: {error}") from error
    # The pilot is one business and one owner. A second number (the toll-free
    # fallback) may answer that owner; customer texts use the first number.
    businesses = {installation.business_id for installation in installations}
    owners = {owner for installation in installations for owner in installation.owner_numbers}
    numbers = [installation.telnyx_number for installation in installations]
    if len(businesses) != 1 or len(owners) != 1 or len(set(numbers)) != len(numbers):
        raise ProductionConfigurationError(
            "GVAS_TELNYX_INSTALLATIONS must configure one business with exactly one "
            "owner number, on distinct numbers"
        )


def _require_separate_household_numbers(settings: TelnyxSettings) -> None:
    """Mom Bot's numbers answer only households: none may be a business's number
    or answer a business, so Gus texts never reach Mom Bot or the reverse."""

    if not settings.household_installations:
        return
    if not settings.is_configured:
        raise ProductionConfigurationError(
            "GVAS_TELNYX_HOUSEHOLD_INSTALLATIONS needs the Telnyx channel configured"
        )
    try:
        households = parse_telnyx_installations(settings.household_installations)
    except TelnyxInstallationError as error:
        raise ProductionConfigurationError(
            f"GVAS_TELNYX_HOUSEHOLD_INSTALLATIONS: {error}"
        ) from error
    business = parse_telnyx_installations(settings.installations)
    numbers = [installation.telnyx_number for installation in households]
    taken = {installation.telnyx_number for installation in business}
    owners = {installation.business_id for installation in business}
    if (
        len(set(numbers)) != len(numbers)
        or taken & set(numbers)
        or owners & {installation.business_id for installation in households}
    ):
        raise ProductionConfigurationError(
            "GVAS_TELNYX_HOUSEHOLD_INSTALLATIONS must use its own numbers and households"
        )


def _require_same_business(slack_installations: str, telnyx: TelnyxSettings) -> None:
    """Texts and Slack must reach the same business.

    Otherwise an owner texting the Telnyx number would read and change a
    different business than the one their Slack workspace runs.
    """

    if not telnyx.is_configured:
        return
    slack_businesses = {
        installation.business_id for installation in parse_slack_installations(slack_installations)
    }
    telnyx_businesses = {
        installation.business_id
        for installation in parse_telnyx_installations(telnyx.installations)
    }
    if slack_businesses != telnyx_businesses:
        raise ProductionConfigurationError(
            "GVAS_TELNYX_INSTALLATIONS must name the same business as GVAS_SLACK_INSTALLATIONS"
        )


def _require_managed_database(url: str) -> None:
    try:
        require_managed_postgres_url(url)
    except DatabaseUrlError as error:
        raise ProductionConfigurationError(f"GVAS_DATABASE_URL or DATABASE_URL: {error}") from error


def _require_single_owner(value: str) -> None:
    """The accepted pilot boundary: one ProTech workspace, one owner user.

    The parser stays general so later tenants need no new code, but a
    deployment that authorized a second workspace or a second owner would go
    past what this pilot was approved for, so it must not start.
    """

    try:
        installations = parse_slack_installations(value)
    except SlackInstallationError as error:
        raise ProductionConfigurationError(f"GVAS_SLACK_INSTALLATIONS: {error}") from error
    if len(installations) != 1 or len(installations[0].owner_user_ids) != 1:
        raise ProductionConfigurationError(
            "GVAS_SLACK_INSTALLATIONS must configure exactly one installation "
            "with exactly one owner user"
        )


def worker_identity(prefix: str) -> str:
    """Each replica claims outbox rows under its own name.

    Replicas that shared one identity would steal each other's leases, so the
    hostname the platform assigns is appended.
    """

    return f"{prefix}-{os.uname().nodename}-{os.getpid()}"


@dataclass(frozen=True)
class ProductionRuntime:
    settings: ProductionSettings
    application: Application
    app: FastAPI
    http_client: httpx.AsyncClient
    engine: AsyncEngine
    sandboxes: "DemoSandboxes | None" = None

    async def aclose(self) -> None:
        await self.http_client.aclose()
        await self.engine.dispose()


def _quote_drafting(
    settings: ProductionSettings, client: httpx.AsyncClient, usage_ledger: SqlUsageLedger
) -> QuoteDraftingPort:
    quote_drafting: QuoteDraftingPort = DeterministicQuoteDrafter()
    if settings.openai.is_configured:
        return ModelAssistedQuoteDrafter(
            quote_drafting,
            OpenAIFreeTextQuoteDrafter(settings.openai, client, usage_ledger=usage_ledger),
            ceilings=UsageCeilingGuard(usage_ledger, settings.usage_ceilings()),
        )
    logger.warning("openai not configured; quotes accept the structured format only")
    return quote_drafting


def pilot_telegram(settings: ProductionSettings, client: httpx.AsyncClient) -> LockedTelegram:
    """The pilot bot; every send is held to the allowed users until launch."""

    return LockedTelegram(TelegramBotApi(settings.telegram, client), settings.telegram.lock)


def build_demo_ports(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> ApplicationPorts:
    """The same workflows with nothing sent: see ``gvas.infrastructure.demo``.

    Only the model behind Gus and, when a test key is set, Stripe test mode
    are real. Startup (``_require_demo_isolation``) has already refused every
    other provider credential.
    """

    logger.warning("demo mode: e-mail, texts and Slack are logged, not sent")
    usage_ledger = SqlUsageLedger(session_factory)
    attachments = NoAttachments()
    customer_email = LoggedCustomerEmail(settings.resend.portal_url)
    owner_channel = LoggedOwnerReply()
    engine_calendar = build_engine_availability(session_factory)
    demo_calendar = DemoAvailability(settings.demo, session_factory)
    availability = SchedulerRouter(session_factory, engine_calendar, demo_calendar, demo_calendar)
    payment_checkout = (
        StripeCheckout(settings.stripe, client) if settings.stripe.is_configured else None
    )
    return ApplicationPorts(
        owner_replies=ChannelOwnerReplyRouter(
            session_factory,
            {SLACK_SOURCE_NAMESPACE: owner_channel, TELNYX_SOURCE_NAMESPACE: owner_channel},
        ),
        quote_drafting=_quote_drafting(settings, client, usage_ledger),
        availability=availability,
        booked_events=SchedulerBookedEvents(
            session_factory, engine_calendar, DemoBookedEvents(session_factory, settings.demo)
        ),
        schedule_blocks=availability,
        visit_editor=availability,
        intake_agent=OpenAIIntakeAgent(settings.openai, client, usage_ledger=usage_ledger),
        owner_assistant=OpenAIOwnerAssistant(settings.openai, client, usage_ledger=usage_ledger),
        customer_email=customer_email,
        visit_email=LoggedVisitEmail(),
        owner_email=LoggedOwnerEmail(),
        quote_delivery=SiteAwareQuoteDelivery(customer_email),
        customer_text=LoggedCustomerText(),
        payment_checkout=payment_checkout,
        billing_accounts=payment_checkout,
        portal_login_email=LoggedPortalLoginEmail(),
        report_email=LoggedReportEmail(),
        transcription=OpenAITranscriber(
            settings.openai, client, attachments, usage_ledger=usage_ledger
        ),
        completeness_review=GuardedCompletenessReviewer(
            MarkerCompletenessReviewer(),
            OpenAIContradictionGuard(settings.openai, client, usage_ledger=usage_ledger),
        ),
        checklist_evidence=GuardedChecklistEvidenceAttributor(
            MarkerChecklistEvidenceAttributor(),
            OpenAIChecklistEvidenceAnnotator(settings.openai, client),
        ),
        report_generation=DeterministicReportGenerator(),
        source_attachments=attachments,
        usage_ledger=usage_ledger,
    )


def _calendar_connect(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> GoogleCalendarConnect | None:
    if not (settings.google.is_configured and settings.google.redirect_uri):
        return None
    engine = SchedulingEngine(session_factory)
    return GoogleCalendarConnect(
        settings.google, client, session_factory, FieldServiceScheduling(engine, session_factory)
    )


def _household_notify(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> TelnyxHouseholdTexter | None:
    """Tells the texter who asked for a join code that the member joined."""

    telnyx = settings.telnyx
    if not (telnyx.household_self_join and telnyx.is_configured and telnyx.household_installations):
        return None
    return TelnyxHouseholdTexter(
        TelnyxMessagingApiSender(telnyx, client),
        parse_telnyx_installations(telnyx.household_installations),
        SqlChannelDeliveryLedger(session_factory),
        messaging_profile_id=telnyx.messaging_profile_id or None,
        joined=HouseholdJoins(session_factory).phones,
    )


def _household_events(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> HouseholdEventWriter | PilotEventWriter | None:
    if settings.pilot.enabled:
        # Pilot families keep events in Oma's own calendar; the pilot has no Google.
        return PilotEventWriter(session_factory)
    google = settings.google
    if not google.is_configured:
        return None
    tokens = GoogleAccessTokens(
        client,
        client_id=google.oauth_client_id,
        client_secret=google.oauth_client_secret,
        refresh_token=StoredRefreshTokens(session_factory, CalendarTokenCipher(google.token_key)),
    )
    return HouseholdEventWriter(client, session_factory, tokens)


def _editable(settings: ProductionSettings) -> frozenset[str]:
    """Whose own calendars the screen and Oma may change: every pilot family
    member's (Oma's own calendar), else the household's setting."""

    return frozenset({EVERYONE}) if settings.pilot.enabled else HouseholdScreenSettings().editable


def household_approvals(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> HouseholdApprovals:
    """Approvals on members' own phones; pushes only once a VAPID key is set
    (until then a texted YES and the number is the only way to answer)."""

    push = settings.household_push
    return HouseholdApprovals(
        session_factory,
        pusher=WebPusher(client, push.vapid_private_key, push.subject)
        if push.is_configured
        else None,
    )


def household_pictures(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> HouseholdPictures | None:
    """Cork board pictures need private storage and the picture reader."""

    if not (settings.storage.is_configured and settings.openai.is_configured):
        return None
    if settings.pilot.enabled:
        return HouseholdPictures(
            session_factory,
            R2PictureStore(settings.storage),
            OpenAIPictureReader(settings.openai, client, prompt=PILOT_READER_PROMPT),
            PillowPictureCleaner(),
            categories=PILOT_CATEGORIES,
        )
    return HouseholdPictures(
        session_factory,
        R2PictureStore(settings.storage),
        OpenAIPictureReader(settings.openai, client),
        PillowPictureCleaner(),
        words=HouseholdWords(session_factory).of,
    )


def household_backups(runtime: "ProductionRuntime") -> Backups | None:
    """The daily copy needs the private picture storage it reads and writes to."""

    settings = runtime.settings
    if not (settings.storage.is_configured and settings.backup.enabled):
        return None
    return Backups(
        runtime.engine,
        R2BackupStore(settings.storage, settings.backup.into(settings.storage)),
        zone=ZoneInfo(settings.backup.time_zone),
        hour=settings.backup.hour,
        keep_days=settings.backup.keep_days,
    )


def build_production_ports(
    settings: ProductionSettings,
    client: httpx.AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> ApplicationPorts:
    if settings.demo.mode:
        return build_demo_ports(settings, client, session_factory)
    usage_ledger = SqlUsageLedger(session_factory)
    object_storage = R2ObjectStorage(settings.storage) if settings.storage.is_configured else None
    if object_storage is None:
        logger.warning("object storage not configured; published reports live in Slack only")
    ledger = SqlChannelDeliveryLedger(session_factory)
    attachments: AttachmentAccessPort
    owner_replies: dict[str, OwnerReplyPort]
    if settings.pilot.enabled:
        # The pilot's only channel is its launch-locked Telegram bot.
        attachments = NoAttachments()
        owner_replies = {
            TELEGRAM_SOURCE_NAMESPACE: TelegramOwnerReplyAdapter(
                pilot_telegram(settings, client),
                session_factory,
                ledger,
                TelegramLinks(session_factory),
            )
        }
    else:
        poster = SlackWebApiChatPoster(settings.slack, client)
        attachments = SlackFileAttachmentAccess(settings.slack, client)
        report_artifacts = ReportArtifactAccess(
            DocxReportRenderer(), SqlReportUnitOfWorkFactory(session_factory)
        )
        owner_replies = {
            SLACK_SOURCE_NAMESPACE: build_slack_owner_reply_adapter(
                poster,
                session_factory,
                ledger,
                uploader=SlackWebApiFileUploader(settings.slack, client),
                attachments=report_artifacts,
            )
        }
    channel_policies: tuple[ChannelWorkflowPolicy, ...] = ()
    customer_text: CustomerTextDeliveryPort | None = None
    if settings.telnyx.is_configured:
        telnyx_sender = TelnyxMessagingApiSender(settings.telnyx, client)
        owner_replies[TELNYX_SOURCE_NAMESPACE] = build_telnyx_owner_reply_adapter(
            telnyx_sender,
            session_factory,
            ledger,
            messaging_profile_id=settings.telnyx.messaging_profile_id or None,
        )
        channel_policies = (
            sms_quotes_only_policy("Slack", owner_assistant=settings.openai.is_configured),
        )
        customer_text = TelnyxCustomerTextAdapter(
            telnyx_sender,
            parse_telnyx_installations(settings.telnyx.installations),
            ledger,
            messaging_profile_id=settings.telnyx.messaging_profile_id or None,
        )
    resend_quotes = ResendQuoteDeliveryAdapter(settings.resend, client)
    owner_email = ResendOwnerEmailAdapter(settings.resend, client)
    portal_quotes: CustomerQuoteDeliveryPort | None = None
    if settings.portal.is_configured:
        portal_quotes = PortalQuoteDelivery(
            settings.portal, client, SqlPortalHandoffLedger(session_factory)
        )
    # A hosted quote (business site_url set) always goes to the email adapter so
    # its own link is rendered; otherwise the external portal, when configured,
    # takes the handoff, else the generic email link is sent.
    quote_delivery: CustomerQuoteDeliveryPort = SiteAwareQuoteDelivery(resend_quotes, portal_quotes)
    if portal_quotes is not None and customer_text is None:
        logger.warning("portal configured without telnyx; quote links are emailed only")
    payment_checkout = (
        StripeCheckout(settings.stripe, client) if settings.stripe.is_configured else None
    )
    appointment_lookup = (
        CalendlyAppointmentLookup(settings.calendly, client)
        if settings.calendly.is_configured
        else None
    )
    # Every business is on Calendly unless its ``scheduler`` says engine.
    # Engine businesses work without Calendly keys.
    engine_calendar = build_engine_availability(session_factory)
    if settings.calendly.is_configured:
        calendly = CalendlyAvailability(settings.calendly, client)
        availability = SchedulerRouter(session_factory, engine_calendar, calendly, calendly)
        booked_events = SchedulerBookedEvents(
            session_factory, engine_calendar, CalendlyBookedEvents(settings.calendly, client)
        )
    else:
        availability = SchedulerRouter(session_factory, engine_calendar, None)
        booked_events = SchedulerBookedEvents(session_factory, engine_calendar, None)
    intake_agent = (
        OpenAIIntakeAgent(settings.openai, client, usage_ledger=usage_ledger)
        if settings.openai.is_configured
        else None
    )
    if intake_agent is None:
        logger.warning("openai not configured; the website booking chat is off")
    owner_assistant = (
        OpenAIOwnerAssistant(settings.openai, client, usage_ledger=usage_ledger)
        if settings.openai.is_configured
        else None
    )
    quote_drafting = _quote_drafting(settings, client, usage_ledger)
    return ApplicationPorts(
        owner_replies=ChannelOwnerReplyRouter(session_factory, owner_replies),
        quote_drafting=quote_drafting,
        appointment_lookup=appointment_lookup,
        availability=availability,
        booked_events=booked_events,
        schedule_blocks=availability,
        visit_editor=availability,
        calendar_connect=_calendar_connect(settings, client, session_factory),
        calendar_feed=IcsCalendarFeed(client),
        household_events=_household_events(settings, client, session_factory),
        household_display_events=(
            HouseholdDisplayEvents(
                session_factory, events_writer, writes_all=settings.pilot.enabled
            )
            if (events_writer := _household_events(settings, client, session_factory))
            else None
        ),
        household_editable=_editable(settings),
        household_pilot=(pilot := settings.pilot).enabled,
        household_paused=pilot.paused_ids if pilot.enabled else frozenset(),
        household_messages_per_month=pilot.messages_per_month if pilot.enabled else 0,
        household_senders=TelegramLinks(session_factory).sender if pilot.enabled else None,
        household_forecast=open_meteo(client),
        household_pros=(
            OpenAIProFinder(settings.openai, client) if settings.openai.is_configured else None
        ),
        household_places=(
            OpenAIPlaceFinder(settings.openai, client) if settings.openai.is_configured else None
        ),
        household_pictures=household_pictures(settings, client, session_factory),
        household_approvals=household_approvals(settings, client, session_factory),
        household_joins=(
            HouseholdJoins(session_factory) if settings.telnyx.household_self_join else None
        ),
        household_notify=_household_notify(settings, client, session_factory),
        household_dinner=HouseholdDinner(
            session_factory,
            OpenAIDinnerIdeas(settings.openai, client),
            flying=flying_today(session_factory),
        ),  # fmt: skip
        intake_agent=intake_agent,
        owner_assistant=owner_assistant,
        owner_assistant_alerts=EmailOwnerAssistantAlerts(
            owner_email, settings.resend.alert_to_address
        ),
        customer_email=resend_quotes,
        visit_email=ResendVisitEmailAdapter(settings.resend, client),
        owner_email=owner_email,
        quote_delivery=quote_delivery,
        customer_text=customer_text,
        payment_checkout=payment_checkout,
        billing_accounts=payment_checkout,
        portal_login_email=ResendPortalLoginEmailAdapter(settings.resend, client),
        report_email=ResendReportEmailAdapter(settings.resend, client),
        transcription=OpenAITranscriber(
            settings.openai, client, attachments, usage_ledger=usage_ledger
        ),
        completeness_review=GuardedCompletenessReviewer(
            MarkerCompletenessReviewer(),
            OpenAIContradictionGuard(settings.openai, client, usage_ledger=usage_ledger),
        ),
        checklist_evidence=GuardedChecklistEvidenceAttributor(
            MarkerChecklistEvidenceAttributor(),
            OpenAIChecklistEvidenceAnnotator(settings.openai, client),
        ),
        report_generation=DeterministicReportGenerator(),
        source_attachments=attachments,
        object_storage=object_storage,
        channel_policies=channel_policies,
        usage_ledger=usage_ledger,
    )


def build_production_runtime(settings: ProductionSettings | None = None) -> ProductionRuntime:
    resolved = settings or load_production_settings()
    engine = create_engine(resolved.app.database_url)
    session_factory = create_session_factory(engine)
    # Redirects are refused so a provider cannot move an authenticated request.
    client = httpx.AsyncClient(follow_redirects=False)
    sandboxes = None
    if resolved.demo.mode and resolved.demo.sandbox_template_slug:
        # Imported here: sandboxes reuse the demo seed, which imports this module.
        from gvas.interfaces.demo_sandboxes import DemoSandboxes

        sandboxes = DemoSandboxes(resolved.demo, session_factory)
    application = build_application(
        build_production_ports(resolved, client, session_factory),
        resolved.app,
        session_factory=session_factory,
        lease_ttl=timedelta(seconds=resolved.worker.lease_seconds),
        ceilings=resolved.usage_ceilings(),
        intake_settings=resolved.intake,
        payment_deployment=resolved.stripe.deployment,
        intake_message_budget=None if sandboxes is None else sandboxes.refusal,
        intake_visitor=None if sandboxes is None else sandboxes.visitor,
        payments_off=None if sandboxes is None else sandboxes.is_sandbox,
    )
    on_activity = None if sandboxes is None else sandboxes.touch
    # A demo or the pilot has no Slack workspace, so it mounts no Slack Request URL.
    routers = (
        []
        if resolved.demo.mode or resolved.pilot.enabled
        else [build_slack_event_router(application.ingest_service, resolved.slack)]
    )
    if resolved.pilot.enabled:
        routers.append(
            create_telegram_router(
                TelegramIngress(
                    application.ingest_service,
                    TelegramLinks(session_factory),
                    pilot_telegram(resolved, client),
                    secret=resolved.telegram.webhook_secret,
                    lock=resolved.telegram.lock,
                )
            )
        )
        routers.append(
            create_pilot_setup_router(
                PilotFamilies(session_factory),
                HouseholdCalendar(session_factory),
                HouseholdChoreRules(session_factory),
                HouseholdWeather(session_factory, None),
                TelegramLinks(session_factory),
                HouseholdDisplayLinks(session_factory),
                open_meteo_zip(client),
                telegram_bot=resolved.telegram.bot_username,
                payment_link=resolved.pilot.payment_link,
                billing_portal_link=resolved.pilot.billing_portal_link,
                payments=(
                    PilotPayments(
                        PilotFamilies(session_factory),
                        StripeWebhookVerifier(resolved.pilot.stripe_webhook_secret),
                        live=resolved.pilot.payments_live,
                    )
                    if resolved.pilot.stripe_webhook_secret
                    else None
                ),
            )
        )
    if resolved.telnyx.is_configured:
        routers.append(
            build_telnyx_webhook_router(
                application.ingest_service,
                resolved.telnyx,
                pictures=household_pictures(resolved, client, session_factory),
                media_client=client,
                joins=(
                    HouseholdJoins(session_factory) if resolved.telnyx.household_self_join else None
                ),
            )
        )
    if resolved.calendly.webhook_signing_key:
        routers.append(
            build_calendly_webhook_router(application.intake_booking_events, resolved.calendly)
        )

    async def cors_origins() -> frozenset[str]:
        async with session_factory() as session:
            site_urls = await SqlBusinessRepository(session).list_site_urls()
        return frozenset(site_urls) | resolved.public_api.extra_origins()

    routers.append(
        create_visit_router(VisitLinkService(session_factory, SchedulingEngine(session_factory)))
    )
    if resolved.google.is_configured and resolved.google.notify_url:
        routers.append(
            create_google_notify_router(session_factory, resolved.google.oauth_client_secret)
        )
    routers.append(
        create_household_display_router(
            (
                PausedLinks(session_factory, resolved.pilot.paused_ids)
                if resolved.pilot.enabled
                else HouseholdDisplayLinks(session_factory)
            ),
            HouseholdCalendar(session_factory),
            HouseholdChores(session_factory),
            weather=HouseholdWeather(session_factory, open_meteo(client)),
            routines=HouseholdChoreRules(session_factory),
            morning=HouseholdMorning(session_factory),
            dinner=HouseholdDinner(
                session_factory,
                OpenAIDinnerIdeas(resolved.openai, client),
                flying=flying_today(session_factory),
            ),  # fmt: skip
            display_events=(
                HouseholdDisplayEvents(session_factory, writer, writes_all=resolved.pilot.enabled)
                if (writer := _household_events(resolved, client, session_factory))
                else None
            ),
            pictures=household_pictures(resolved, client, session_factory),
            screen=HouseholdScreen(session_factory),
            reminders=HouseholdReminders(session_factory, writes_all=resolved.pilot.enabled),
            day_stickers=HouseholdDayStickers(session_factory),
            house=HouseholdHouse(session_factory),
            pros=HouseholdHousePros(
                session_factory,
                OpenAIProFinder(resolved.openai, client) if resolved.openai.is_configured else None,
            ),
            timers=HouseholdTimers(session_factory),
            timer_texts=HouseholdScreenSettings().timer_texts,
            groceries=HouseholdGroceries(session_factory),
            flights=HouseholdFlights(
                session_factory,
                first_answer(
                    readsb(
                        client,
                        "https://api.adsb.lol/v2/hex/{}",
                        "https://api.adsb.lol/v2/callsign/{}",
                    ),
                    readsb(
                        client,
                        "https://opendata.adsb.fi/api/v2/hex/{}",
                        "https://opendata.adsb.fi/api/v2/callsign/{}",
                    ),
                    opensky(client),
                ),
                # adsb.lol and adsb.fi have no credits: a lookup every 3 minutes all day.
                credits_a_day=480 * LOOKUP_CREDITS,
                search_every=FLIGHT_KEEP,
            ),
            flight_routes=HouseholdFlightRoutes(
                session_factory,
                AeroApi(client, key)
                if (key := FlightAwareSettings().aeroapi_key.strip())
                else None,
            ),
            voice=_voice(application, resolved.openai, client),
            editable_members=_editable(resolved),
            writes_all=resolved.pilot.enabled,
        )
    )
    push = resolved.household_push
    routers.append(
        create_household_approval_router(
            household_approvals(resolved, client, session_factory),
            push_key=(
                WebPusher(client, push.vapid_private_key, push.subject).public_key
                if push.is_configured
                else None
            ),
        )
    )
    connector = HouseholdConnectorSettings()
    if connector.enabled:
        routers.append(
            create_household_connector_router(
                HouseholdConnector(session_factory),
                public_url=connector.public_url,
                redirect_hosts=connector.hosts,
                reads_per_hour=connector.reads_per_hour,
            )
        )
    if resolved.google.is_configured and resolved.google.household_redirect_uri:
        routers.append(
            create_household_google_router(
                HouseholdGoogleConnect(resolved.google, client, session_factory)
            )
        )
    routers.append(
        create_public_router(
            application.public_quotes,
            webhook_verifier=(
                StripeWebhookVerifier(resolved.stripe.webhook_secret)
                if resolved.stripe.is_configured
                else None
            ),
            rate_limiter=PerIpRateLimiter(resolved.public_api.rate_limit_per_minute),
            intake=application.intake,
            decision_links=application.intake_decision_links,
            on_activity=on_activity,
        )
    )
    routers.append(
        create_portal_router(
            application.portal,
            rate_limiter=PerIpRateLimiter(resolved.public_api.rate_limit_per_minute),
            intake=application.intake,
            owner=application.owner,
        )
    )
    routers.append(
        create_owner_router(
            application.owner,
            rate_limiter=PerIpRateLimiter(resolved.public_api.rate_limit_per_minute),
            on_activity=on_activity,
        )
    )
    if sandboxes is not None:
        from gvas.interfaces.http.sandbox import create_sandbox_router

        routers.append(
            create_sandbox_router(
                sandboxes,
                per_ip_per_hour=resolved.demo.sandbox_per_ip_per_hour,
                rate_limiter=PerIpRateLimiter(resolved.public_api.rate_limit_per_minute),
                owner_assistant=application.owner_assistant,
                owner_texts_per_sandbox=resolved.demo.sandbox_messages_per_visitor,
            )
        )
    return ProductionRuntime(
        settings=resolved,
        application=application,
        app=create_app(resolved.app, tuple(routers), cors_origins=cors_origins),
        http_client=client,
        engine=engine,
        sandboxes=sandboxes,
    )


def create_production_app() -> FastAPI:
    """Uvicorn target for the web service; mounts the Slack Request URL and, when
    configured, the Telnyx messaging webhook."""

    runtime = build_production_runtime()
    configure_logging(runtime.settings.app.log_level)
    runtime.app.add_event_handler("shutdown", runtime.aclose)
    return runtime.app


def _voice(
    application: Application, openai: OpenAISettings, client: httpx.AsyncClient
) -> HouseholdVoice | None:
    """Tap to talk on the counter screen, answered by Oma in shared mode."""

    mom_bot = application.mom_bot
    if mom_bot is None or not openai.is_configured:
        return None

    async def answer(
        household: UUID, text: str, ref: str, history: tuple[tuple[str, str], ...]
    ) -> str:
        reply = await mom_bot.answer(
            BusinessId(household), without_name(text), history, conversation_ref=ref
        )
        return plain_text(reply)

    return HouseholdVoice(OpenAIVoice(openai, client), answer, stream=openai.household_voice_stream)
