from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.domain.enums import DeliveryStatus
from gvas.domain.messages import (
    ConversationRef,
    DeliveryReceipt,
    OutboundOwnerMessage,
    TextPart,
)
from gvas.infrastructure.delivery_ledger import SqlChannelDeliveryLedger
from gvas.infrastructure.models import Conversation, OwnerChannelEndpoint
from gvas.infrastructure.telegram.api import TelegramDeliveryError, TelegramSender
from gvas.infrastructure.telegram.ingress import TELEGRAM_SOURCE_NAMESPACE
from gvas.infrastructure.telegram.links import TelegramLinks


class TelegramOwnerReplyAdapter:
    """Oma's replies, to the chat the message came from; ``bot`` is the
    launch-locked sender, so nothing reaches anyone not yet allowed."""

    def __init__(
        self,
        bot: TelegramSender,
        sessions: async_sessionmaker[AsyncSession],
        ledger: SqlChannelDeliveryLedger,
        links: TelegramLinks,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._bot = bot
        self._sessions = sessions
        self._ledger = ledger
        self._links = links
        self._clock = clock

    async def send(
        self, conversation_ref: ConversationRef, message: OutboundOwnerMessage
    ) -> DeliveryReceipt:
        key = (
            f"{conversation_ref.business_id}:"
            f"{conversation_ref.external_conversation_id}:{message.correlation_id}"
        )
        recorded = await self._ledger.find(key)
        if recorded is not None:
            return recorded
        chat_id = await self._chat(conversation_ref)
        if chat_id is None:
            raise TelegramDeliveryError("no telegram chat for this conversation")
        if await self._links.stopped(chat_id):
            # A reply queued before /stop is settled without being sent, so
            # the worker neither retries it nor dead-letters it.
            receipt = DeliveryReceipt(
                status=DeliveryStatus.DELIVERED, occurred_at=self._clock(), detail="stopped"
            )
            await self._ledger.record(key, receipt)
            return receipt
        text = "\n".join(part.text for part in message.parts if isinstance(part, TextPart))
        if not text:
            raise TelegramDeliveryError("reply has no text")
        sent = await self._bot.send(chat_id, text)
        if sent is None:
            raise TelegramDeliveryError("telegram did not take the message")
        receipt = DeliveryReceipt(
            status=DeliveryStatus.ACCEPTED,
            provider_message_id=str(sent),
            occurred_at=self._clock(),
        )
        await self._ledger.record(key, receipt)
        return receipt

    async def _chat(self, conversation_ref: ConversationRef) -> int | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(Conversation)
                .join(OwnerChannelEndpoint, OwnerChannelEndpoint.id == Conversation.endpoint_id)
                .where(
                    Conversation.business_id == conversation_ref.business_id,
                    Conversation.external_conversation_id
                    == conversation_ref.external_conversation_id,
                    OwnerChannelEndpoint.source_namespace == TELEGRAM_SOURCE_NAMESPACE,
                )
            )
            chat = None if row is None else dict(row.routing).get("chat_id")
        return chat if isinstance(chat, int) else None
