"""The pilot's Telegram bot: private chats only, locked to the allowed users
until launch, people linked to their own family by a one-time code, /stop per
person; and the pilot service refuses Güd Vector's own channels."""

import json
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.application.ingestion import IngestOwnerMessageService
from gvas.composition.household_tools import HouseholdAwareAnswering
from gvas.composition.production import (
    ProductionConfigurationError,
    build_production_runtime,
    load_production_settings,
)
from gvas.domain.enums import DeliveryStatus
from gvas.domain.identifiers import BusinessId
from gvas.domain.messages import ConversationRef, OutboundOwnerMessage, TextPart
from gvas.infrastructure.delivery_ledger import SqlChannelDeliveryLedger
from gvas.infrastructure.models import InboundMessage
from gvas.infrastructure.telegram.api import LockedTelegram, TelegramDeliveryError
from gvas.infrastructure.telegram.config import TelegramLock
from gvas.infrastructure.telegram.delivery import TelegramOwnerReplyAdapter
from gvas.infrastructure.telegram.household_text import TelegramHouseholdTexter
from gvas.infrastructure.telegram.ingress import (
    BAD_CODE_REPLY,
    NOT_LINKED_REPLY,
    STOP_REPLY,
    WELCOME_REPLY,
    TelegramIngress,
    TelegramIngressResult,
    TelegramSecretError,
)
from gvas.infrastructure.telegram.links import (
    TelegramLinks,
    telegram_address,
    telegram_conversation,
)
from gvas.infrastructure.unit_of_work import SqlUnitOfWorkFactory
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.reminders import HouseholdReminders
from scheduling_fixtures import seed_business

CAM, FRIEND, STRANGER = 1001, 2002, 3003
SECRET = "pilot-webhook-secret"  # noqa: S105
MANAGED_DATABASE_URL = "postgresql+asyncpg://user:pw@pilot-db.railway.internal:5432/railway"


class Bot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send(self, chat_id: int, text: str) -> int | None:
        self.sent.append((chat_id, text))
        return len(self.sent)


def update(user: int, text: str, *, message_id: int = 1, chat_type: str = "private") -> bytes:
    return json.dumps(
        {
            "update_id": message_id,
            "message": {
                "message_id": message_id,
                "date": 1796900000,
                "from": {"id": user, "is_bot": False, "first_name": "x"},
                "chat": {"id": user, "type": chat_type},
                "text": text,
            },
        }
    ).encode()


async def setup(
    factory: async_sessionmaker[AsyncSession], *, allowed: frozenset[int]
) -> tuple[TelegramIngress, TelegramLinks, Bot, UUID, UUID]:
    family = await seed_business(factory, "telegram-family")
    member = await HouseholdCalendar(factory).add_member(
        family, name="Alex", time_zone="America/Los_Angeles"
    )
    links, bot = TelegramLinks(factory), Bot()
    ingress = TelegramIngress(
        IngestOwnerMessageService(SqlUnitOfWorkFactory(factory)),
        links,
        LockedTelegram(bot, TelegramLock(allowed)),
        secret=SECRET,
        lock=TelegramLock(allowed),
    )
    return ingress, links, bot, family, member


def test_before_launch_only_the_allowed_users_are_let_through() -> None:
    lock = TelegramLock(frozenset({CAM}))
    assert lock.allows(CAM) and not lock.allows(FRIEND)
    assert TelegramLock(frozenset({CAM}), launched=True).allows(FRIEND)


@pytest.mark.asyncio
async def test_the_bot_sends_nothing_to_anyone_not_allowed_before_launch() -> None:
    bot = Bot()
    locked = LockedTelegram(bot, TelegramLock(frozenset({CAM})))
    assert await locked.send(FRIEND, "hi") is None
    assert await locked.send(CAM, "hi") == 1
    assert bot.sent == [(CAM, "hi")]


@pytest.mark.asyncio
async def test_a_wrong_secret_group_chats_and_strangers_get_nothing(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    ingress, _, bot, _, _ = await setup(postgres_session_factory, allowed=frozenset({CAM}))
    with pytest.raises(TelegramSecretError):
        await ingress.handle(body=update(CAM, "hi"), secret="wrong")  # noqa: S106
    with pytest.raises(TelegramSecretError):
        await ingress.handle(body=update(CAM, "hi"), secret=None)
    group = await ingress.handle(body=update(CAM, "hi", chat_type="group"), secret=SECRET)
    stranger = await ingress.handle(body=update(STRANGER, "/start abc"), secret=SECRET)
    assert group.result is stranger.result is TelegramIngressResult.IGNORED
    assert bot.sent == []
    unlinked = await ingress.handle(body=update(CAM, "what's tomorrow?"), secret=SECRET)
    assert unlinked.result is TelegramIngressResult.ANSWERED
    assert bot.sent == [(CAM, NOT_LINKED_REPLY)]


@pytest.mark.asyncio
async def test_a_code_links_one_person_once_and_their_texts_go_to_their_family(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    ingress, links, bot, family, member = await setup(factory, allowed=frozenset({CAM, FRIEND}))
    code = await links.invite(family, member)
    await ingress.handle(body=update(CAM, f"/start {code}"), secret=SECRET)
    await ingress.handle(body=update(FRIEND, f"/start {code}", message_id=2), secret=SECRET)
    assert bot.sent == [(CAM, WELCOME_REPLY), (FRIEND, BAD_CODE_REPLY)]
    said = await ingress.handle(body=update(CAM, "add milk", message_id=3), secret=SECRET)
    again = await ingress.handle(body=update(CAM, "add milk", message_id=3), secret=SECRET)
    assert said.result is TelegramIngressResult.ACCEPTED
    assert again.result is TelegramIngressResult.DUPLICATE
    async with factory() as session:
        rows = (await session.scalars(select(InboundMessage))).all()
    assert [row.business_id for row in rows] == [family]
    conversation = telegram_conversation(CAM)
    assert await links.sender(family, conversation) == member
    assert await links.sender(await seed_business(factory, "other"), conversation) is None
    assert await links.sender(family, f"+1555:{CAM}") is None


@pytest.mark.asyncio
async def test_stop_works_per_person_until_start(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    ingress, links, bot, family, member = await setup(
        postgres_session_factory, allowed=frozenset({CAM})
    )
    await ingress.handle(
        body=update(CAM, f"/start {await links.invite(family, member)}"), secret=SECRET
    )
    await ingress.handle(body=update(CAM, "/stop", message_id=2), secret=SECRET)
    quiet = await ingress.handle(body=update(CAM, "add milk", message_id=3), secret=SECRET)
    assert quiet.result is TelegramIngressResult.IGNORED
    assert bot.sent[-1] == (CAM, STOP_REPLY)
    assert await links.member(CAM) is None
    await ingress.handle(body=update(CAM, "/start", message_id=4), secret=SECRET)
    assert await links.member(CAM) is not None


@pytest.mark.asyncio
async def test_replies_go_to_the_chat_the_text_came_from_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    ingress, links, _, family, member = await setup(factory, allowed=frozenset({CAM}))
    await ingress.handle(
        body=update(CAM, f"/start {await links.invite(family, member)}"), secret=SECRET
    )
    await ingress.handle(body=update(CAM, "what's tomorrow?", message_id=2), secret=SECRET)
    bot = Bot()
    adapter = TelegramOwnerReplyAdapter(
        LockedTelegram(bot, TelegramLock(frozenset({CAM}))),
        factory,
        SqlChannelDeliveryLedger(factory),
        links,
    )
    ref = ConversationRef(
        business_id=BusinessId(family), external_conversation_id=telegram_conversation(CAM)
    )
    reply = OutboundOwnerMessage(
        business_id=BusinessId(family),
        conversation_ref=ref,
        parts=(TextPart(text="Soccer at 9."),),
        correlation_id="reply-1",
    )
    first = await adapter.send(ref, reply)
    second = await adapter.send(ref, reply)
    assert bot.sent == [(CAM, "Soccer at 9.")]
    assert first.provider_message_id == second.provider_message_id == "1"
    await links.stop(CAM)
    later = reply.model_copy(update={"correlation_id": "reply-2"})
    held = await adapter.send(ref, later)
    assert held.status is DeliveryStatus.DELIVERED and held.detail == "stopped"
    assert bot.sent == [(CAM, "Soccer at 9.")]


@pytest.mark.asyncio
async def test_the_households_oma_has_no_telegram_senders(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    answering = HouseholdAwareAnswering(Unused(), Unused(), postgres_session_factory)
    assert answering._senders is None


class Unused:
    async def answer(self, *args: Any, **kwargs: Any) -> str:
        raise AssertionError("not used")


PILOT_ENVIRONMENT = {
    "GVAS_PILOT_ENABLED": "1",
    "GVAS_DATABASE_URL": MANAGED_DATABASE_URL,
    "GVAS_OPENAI_API_KEY": "sk-not-a-real-key",
    "GVAS_RESEND_API_KEY": "re_not_a_real_key",
    "GVAS_RESEND_FROM_ADDRESS": "oma@example.com",
    "GVAS_TELEGRAM_BOT_TOKEN": "123:not-a-real-token",
    "GVAS_TELEGRAM_WEBHOOK_SECRET": SECRET,
    "GVAS_TELEGRAM_BOT_USERNAME": "oma_pilot_bot",
    "GVAS_TELEGRAM_ALLOWED_USER_IDS": str(CAM),
}


@pytest.fixture
def pilot_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in PILOT_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


@pytest.mark.usefixtures("pilot_environment")
def test_the_pilot_starts_with_its_bot_and_no_slack_or_texts() -> None:
    settings = load_production_settings()
    assert settings.pilot.enabled and settings.telegram.lock.allowed == {CAM}
    runtime = build_production_runtime(settings)
    paths = {getattr(route, "path", "") for route in runtime.app.routes}
    assert "/telegram/webhook" in paths
    assert not any(path.startswith(("/slack", "/telnyx", "/calendly")) for path in paths)


@pytest.mark.usefixtures("pilot_environment")
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GVAS_SLACK_BOT_TOKEN", "xoxb-real"),
        ("GVAS_TELNYX_API_KEY", "KEY-real"),
        ("GVAS_GOOGLE_OAUTH_CLIENT_ID", "id.apps.googleusercontent.com"),
        ("GVAS_STRIPE_SECRET_KEY", "sk_live_real"),
    ],
)
def test_the_pilot_refuses_gud_vectors_channels_and_live_stripe(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    if name == "GVAS_STRIPE_SECRET_KEY":
        monkeypatch.setenv("GVAS_STRIPE_WEBHOOK_SECRET", "whsec_x")
    with pytest.raises(ProductionConfigurationError, match=name):
        load_production_settings()


@pytest.mark.usefixtures("pilot_environment")
def test_the_pilot_is_never_also_a_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GVAS_DEMO_MODE", "1")
    with pytest.raises(ProductionConfigurationError, match="separate services"):
        load_production_settings()


@pytest.mark.usefixtures("pilot_environment")
def test_the_pilot_needs_the_users_its_bot_is_locked_to(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GVAS_TELEGRAM_ALLOWED_USER_IDS", "")
    with pytest.raises(ProductionConfigurationError, match="GVAS_TELEGRAM_ALLOWED_USER_IDS"):
        load_production_settings()
    monkeypatch.setenv("GVAS_TELEGRAM_ALLOWED_USER_IDS", "cameron")
    with pytest.raises(ProductionConfigurationError, match="numeric"):
        load_production_settings()


@pytest.mark.asyncio
async def test_a_linked_telegram_gets_reminders_until_stop(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    ingress, links, _, family, member = await setup(factory, allowed=frozenset({CAM}))
    reminders = HouseholdReminders(factory)
    assert await reminders.recipients(family) == []
    await ingress.handle(body=update(CAM, f"/start {await links.invite(family, member)}"),
                         secret=SECRET)  # fmt: skip
    assert [r.phone for r in await reminders.recipients(family)] == [telegram_address(CAM)]
    await ingress.handle(body=update(CAM, "/stop", message_id=2), secret=SECRET)
    assert await reminders.recipients(family) == []
    await ingress.handle(body=update(CAM, "/start", message_id=3), secret=SECRET)
    assert [r.phone for r in await reminders.recipients(family)] == [telegram_address(CAM)]


@pytest.mark.asyncio
async def test_reminders_go_once_to_a_linked_telegram_of_that_family_only(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    ingress, links, _, family, member = await setup(factory, allowed=frozenset({CAM, FRIEND}))
    await ingress.handle(body=update(CAM, f"/start {await links.invite(family, member)}"),
                         secret=SECRET)  # fmt: skip
    bot = Bot()
    texter = TelegramHouseholdTexter(
        LockedTelegram(bot, TelegramLock(frozenset({CAM}))),
        links,
        SqlChannelDeliveryLedger(factory),
    )
    await texter.send(family, telegram_address(CAM), "Reminder: trash", key="r1")
    await texter.send(family, telegram_address(CAM), "Reminder: trash", key="r1")
    other = await seed_business(factory, "other-family")
    await texter.send(other, telegram_address(CAM), "Reminder: other", key="r2")
    await texter.send(family, telegram_address(FRIEND), "Reminder: unlinked", key="r3")
    assert bot.sent == [(CAM, "Reminder: trash")]
    with pytest.raises(TelegramDeliveryError):
        await texter.send(family, "+15555550100", "Reminder: sms", key="r4")


class Refusing(Bot):
    async def send(self, chat_id: int, text: str) -> int | None:
        return None


@pytest.mark.asyncio
async def test_a_refused_reminder_is_tried_again(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    ingress, links, _, family, member = await setup(factory, allowed=frozenset({CAM}))
    await ingress.handle(body=update(CAM, f"/start {await links.invite(family, member)}"),
                         secret=SECRET)  # fmt: skip
    ledger = SqlChannelDeliveryLedger(factory)
    lock = TelegramLock(frozenset({CAM}))
    refused = TelegramHouseholdTexter(LockedTelegram(Refusing(), lock), links, ledger)
    with pytest.raises(TelegramDeliveryError):
        await refused.send(family, telegram_address(CAM), "Reminder: trash", key="r1")
    bot = Bot()
    await TelegramHouseholdTexter(LockedTelegram(bot, lock), links, ledger).send(
        family, telegram_address(CAM), "Reminder: trash", key="r1"
    )
    assert bot.sent == [(CAM, "Reminder: trash")]


@pytest.mark.asyncio
async def test_before_launch_a_linked_friend_gets_no_reminder(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    ingress, links, _, family, member = await setup(factory, allowed=frozenset({FRIEND}))
    await ingress.handle(body=update(FRIEND, f"/start {await links.invite(family, member)}"),
                         secret=SECRET)  # fmt: skip
    bot = Bot()
    texter = TelegramHouseholdTexter(
        LockedTelegram(bot, TelegramLock(frozenset({CAM}))),
        links,
        SqlChannelDeliveryLedger(factory),
    )
    await texter.send(family, telegram_address(FRIEND), "Good morning", key="m1")
    assert bot.sent == []


@pytest.mark.usefixtures("pilot_environment")
def test_the_pilot_worker_sends_household_messages_over_telegram() -> None:
    from gvas.interfaces.worker import build_household_texter

    runtime = build_production_runtime(load_production_settings())
    texter = build_household_texter(runtime, async_sessionmaker())
    assert isinstance(texter, TelegramHouseholdTexter)


def test_the_households_texting_stays_cam_only() -> None:
    from gvas.scheduling.household.reminders import may_text

    assert may_text("Cam", "+15555550100")
    assert not may_text("Emily", "+15555550101")
    assert not may_text("Emily")
    assert may_text("Alex", telegram_address(CAM))


@pytest.mark.usefixtures("pilot_environment")
def test_the_pilot_mounts_its_setup_pages_api() -> None:
    runtime = build_production_runtime(load_production_settings())
    paths = {getattr(route, "path", "") for route in runtime.app.routes}
    assert {"/v1/pilot/join", "/v1/pilot/setup"} <= paths


@pytest.mark.usefixtures("pilot_environment")
@pytest.mark.parametrize(
    ("link", "secret", "live", "refused"),
    [
        ("https://buy.stripe.com/test_abc", "whsec_x", "", False),
        ("https://buy.stripe.com/abc", "whsec_x", "", True),
        ("https://buy.stripe.com/abc", "whsec_x", "true", False),
        ("https://buy.stripe.com/test_abc", "whsec_x", "true", True),
        ("https://buy.stripe.com/test_abc", "", "", True),
        ("https://example.com/test_pay", "whsec_x", "", True),
    ],
)
def test_the_pilot_takes_only_a_test_payment_link_before_launch(
    monkeypatch: pytest.MonkeyPatch, link: str, secret: str, live: str, refused: bool
) -> None:
    monkeypatch.setenv("GVAS_PILOT_PAYMENT_LINK", link)
    monkeypatch.setenv("GVAS_PILOT_STRIPE_WEBHOOK_SECRET", secret)
    if live:
        monkeypatch.setenv("GVAS_PILOT_PAYMENTS_LIVE", live)
    if refused:
        with pytest.raises(ProductionConfigurationError):
            build_production_runtime(load_production_settings())
    else:
        paths = {
            getattr(r, "path", "")
            for r in build_production_runtime(load_production_settings()).app.routes
        }
        assert "/v1/pilot/stripe/webhook" in paths
