import hmac
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from gvas.application.ingestion import IngestionStatus, IngestOwnerMessageService
from gvas.domain.enums import SenderRole
from gvas.domain.identifiers import BusinessId, JsonValue, MessageKey
from gvas.domain.messages import (
    ChannelEndpointRef,
    ConversationRef,
    InboundOwnerMessage,
    NormalizedOwnerMessage,
    SenderRef,
    TextPart,
)
from gvas.infrastructure.telegram.api import TelegramSender
from gvas.infrastructure.telegram.config import TelegramLock
from gvas.infrastructure.telegram.links import TelegramLinks, telegram_conversation

logger = logging.getLogger(__name__)

TELEGRAM_SOURCE_NAMESPACE = "telegram"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"  # noqa: S105 (a header name)

WELCOME_REPLY = (
    "Hi! You're set up with Oma for your family. Try “add milk”, “remind me to call "
    "the vet Friday” or “what's tomorrow?”. Send /stop any time to stop, /help for help."
)
BAD_CODE_REPLY = "That link didn't work: it may be used or out of date. Ask Cameron for a new one."
NOT_LINKED_REPLY = "Hi! I'm Oma, a family assistant. You need an invite link to use me."
STOP_REPLY = "Stopped. I won't read or send anything until you send /start."
RESTART_REPLY = "Welcome back! I'm reading your messages again."
HELP_REPLY = (
    "I'm Oma, your family's assistant. Ask about the calendar, add events, "
    "shopping or to-dos. /stop stops me; /start turns me back on. Questions: Cameron."
)
TEXT_ONLY_REPLY = "For now I can only read typed messages."


class TelegramSecretError(ValueError):
    pass


class TelegramPayloadError(ValueError):
    pass


class TelegramIngressResult(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"
    ANSWERED = "answered"


@dataclass(frozen=True)
class TelegramIngressOutcome:
    result: TelegramIngressResult
    detail: str | None = None


class TelegramIngress:
    """Verifies the webhook secret and hands linked people's texts to Oma.

    Group chats and, before launch, anyone not allowed are dropped without a
    reply. /start, /stop and /help are answered here; an unlinked person gets
    one fixed line and never any family's data.
    """

    def __init__(
        self,
        ingest_service: IngestOwnerMessageService,
        links: TelegramLinks,
        bot: TelegramSender,
        *,
        secret: str,
        lock: TelegramLock,
    ) -> None:
        if not secret:
            raise ValueError("a telegram webhook secret is required")
        self._ingest_service = ingest_service
        self._links = links
        self._bot = bot
        self._secret = secret
        self._lock = lock

    def verify(self, secret: str | None) -> None:
        if not hmac.compare_digest((secret or "").encode(), self._secret.encode()):
            raise TelegramSecretError("telegram secret token does not match")

    async def handle(self, *, body: bytes, secret: str | None) -> TelegramIngressOutcome:
        self.verify(secret)
        update = _decode(body)
        message = update.get("message")
        if not isinstance(message, Mapping):
            return TelegramIngressOutcome(TelegramIngressResult.IGNORED, "not a new message")
        chat, sender = message.get("chat"), message.get("from")
        if not isinstance(chat, Mapping) or not isinstance(sender, Mapping):
            return TelegramIngressOutcome(TelegramIngressResult.IGNORED, "no chat or sender")
        if chat.get("type") != "private":
            return TelegramIngressOutcome(TelegramIngressResult.IGNORED, "not a private chat")
        user_id, chat_id = sender.get("id"), chat.get("id")
        if not isinstance(user_id, int) or chat_id != user_id:
            return TelegramIngressOutcome(TelegramIngressResult.IGNORED, "unexpected ids")
        if not self._lock.allows(user_id):
            return TelegramIngressOutcome(TelegramIngressResult.IGNORED, "not an allowed user")
        text = message.get("text")
        text = text.strip() if isinstance(text, str) else ""
        command, _, rest = text.partition(" ")
        command = command.split("@")[0].lower() if command.startswith("/") else ""
        if command == "/start":
            return await self._start(user_id, rest.strip())
        if command == "/stop":
            await self._links.stop(user_id)
            return await self._answer(user_id, STOP_REPLY)
        if command == "/help":
            return await self._answer(user_id, HELP_REPLY)
        member = await self._links.member(user_id)
        if member is None:
            if await self._links.stopped(user_id):
                return TelegramIngressOutcome(TelegramIngressResult.IGNORED, "stopped")
            return await self._answer(user_id, NOT_LINKED_REPLY)
        if not text:
            return await self._answer(user_id, TEXT_ONLY_REPLY)
        business = BusinessId(member.business_id)
        sent_at = message.get("date")
        received = (
            datetime.fromtimestamp(sent_at, UTC) if isinstance(sent_at, int) else datetime.now(UTC)
        )
        routing: dict[str, JsonValue] = {
            "chat_id": chat_id,
            "user_id": user_id,
            "update_id": update.get("update_id")
            if isinstance(update.get("update_id"), int)
            else None,
        }
        conversation = ConversationRef(
            business_id=business, external_conversation_id=telegram_conversation(user_id)
        )
        inbound = InboundOwnerMessage(
            message=NormalizedOwnerMessage(
                message_key=MessageKey(f"telegram:{chat_id}:{message.get('message_id')}"),
                business_id=business,
                conversation_ref=conversation,
                sender=SenderRef(external_id=str(user_id), role=SenderRole.OWNER),
                received_at=received,
                parts=(TextPart(text=text),),
            ),
            endpoint=ChannelEndpointRef(
                business_id=business,
                source_namespace=TELEGRAM_SOURCE_NAMESPACE,
                external_endpoint_id="bot",
            ),
            routing=routing,
        )
        outcome = await self._ingest_service.ingest(inbound)
        if outcome.status is IngestionStatus.DUPLICATE:
            return TelegramIngressOutcome(TelegramIngressResult.DUPLICATE)
        return TelegramIngressOutcome(TelegramIngressResult.ACCEPTED)

    async def _start(self, user_id: int, code: str) -> TelegramIngressOutcome:
        if code:
            linked = await self._links.link(code, user_id, user_id)
            return await self._answer(user_id, WELCOME_REPLY if linked else BAD_CODE_REPLY)
        if await self._links.restart(user_id):
            return await self._answer(user_id, RESTART_REPLY)
        return await self._answer(user_id, NOT_LINKED_REPLY)

    async def _answer(self, chat_id: int, text: str) -> TelegramIngressOutcome:
        await self._bot.send(chat_id, text)
        return TelegramIngressOutcome(TelegramIngressResult.ANSWERED)


def _decode(body: bytes) -> Mapping[str, Any]:
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise TelegramPayloadError("request body is not valid JSON") from error
    if not isinstance(payload, dict):
        raise TelegramPayloadError("request body is not a JSON object")
    return payload
