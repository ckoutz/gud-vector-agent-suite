import logging
from typing import Protocol

import httpx

from gvas.infrastructure.telegram.config import TelegramLock, TelegramSettings

logger = logging.getLogger(__name__)


class TelegramDeliveryError(RuntimeError):
    pass


class TelegramSender(Protocol):
    async def send(self, chat_id: int, text: str) -> int | None:
        """The sent message's id, or None when Telegram refused it."""
        ...


class TelegramBotApi:
    """``sendMessage`` on the Bot API. The token is in the URL, so neither
    the URL nor httpx's errors are ever logged or chained."""

    def __init__(self, settings: TelegramSettings, client: httpx.AsyncClient) -> None:
        if not settings.bot_token:
            raise TelegramDeliveryError("telegram bot token is not configured")
        self._settings = settings
        self._client = client

    async def send(self, chat_id: int, text: str) -> int | None:
        url = f"{self._settings.api_base_url}/bot{self._settings.bot_token}/sendMessage"
        try:
            response = await self._client.post(
                url,
                json={"chat_id": chat_id, "text": text},
                timeout=self._settings.api_timeout_seconds,
            )
        except httpx.HTTPError:
            raise TelegramDeliveryError("telegram was unreachable") from None
        if response.status_code >= 400:
            logger.warning("telegram refused a message: http %s", response.status_code)
            return None
        try:
            message_id = response.json()["result"]["message_id"]
        except (ValueError, KeyError, TypeError):
            return None
        return message_id if isinstance(message_id, int) else None


class LockedTelegram:
    """Every Telegram send goes through here: before launch, only to the
    allowed users (private chats, so the chat id is the user id)."""

    def __init__(self, sender: TelegramSender, lock: TelegramLock) -> None:
        self._sender = sender
        self._lock = lock

    def allows(self, chat_id: int) -> bool:
        return self._lock.allows(chat_id)

    async def send(self, chat_id: int, text: str) -> int | None:
        if not self._lock.allows(chat_id):
            logger.warning("telegram send held: not launched and not an allowed user")
            return None
        return await self._sender.send(chat_id, text)
