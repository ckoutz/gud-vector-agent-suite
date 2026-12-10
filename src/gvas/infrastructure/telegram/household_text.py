"""Oma's reminders, morning summary and nudges over the pilot's Telegram bot.

A message only goes to a Telegram linked to that same family and not
stopped; ``bot`` is the launch-locked sender, so before launch nothing
reaches anyone not on the allowed list."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from gvas.domain.enums import DeliveryStatus
from gvas.domain.messages import DeliveryReceipt
from gvas.infrastructure.delivery_ledger import SqlChannelDeliveryLedger
from gvas.infrastructure.telegram.api import LockedTelegram, TelegramDeliveryError
from gvas.infrastructure.telegram.links import TelegramLinks, telegram_user

logger = logging.getLogger(__name__)


class TelegramHouseholdTexter:
    """Implements the household ``ReminderTexter`` over the pilot's bot."""

    def __init__(
        self,
        bot: LockedTelegram,
        links: TelegramLinks,
        ledger: SqlChannelDeliveryLedger,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._bot = bot
        self._links = links
        self._ledger = ledger
        self._clock = clock

    async def send(self, business_id: UUID, phone: str, text: str, *, key: str) -> None:
        user = telegram_user(phone)
        if user is None:
            raise TelegramDeliveryError("the pilot only messages linked Telegram accounts")
        if await self._ledger.find(key) is not None:
            return
        member = await self._links.member(user)
        if member is None or member.business_id != business_id:
            detail = "not linked to this family"
        elif not self._bot.allows(user):
            detail = "held until launch"
        elif await self._bot.send(user, text) is None:
            # Refused (e.g. rate-limited): the round is retried later.
            raise TelegramDeliveryError("telegram refused the message")
        else:
            detail = "sent"
        if detail != "sent":
            logger.info("pilot telegram message not sent: %s", detail)
        await self._ledger.record(
            key,
            DeliveryReceipt(
                status=DeliveryStatus.DELIVERED, occurred_at=self._clock(), detail=detail
            ),
        )
