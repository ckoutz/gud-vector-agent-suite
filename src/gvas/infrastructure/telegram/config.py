from dataclasses import dataclass

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class TelegramLock:
    """Before launch the bot reads from and writes to only these users."""

    allowed: frozenset[int]
    launched: bool = False

    def allows(self, user_id: int) -> bool:
        return self.launched or user_id in self.allowed


class TelegramSettings(BaseSettings):
    """The pilot's Telegram bot, under ``GVAS_TELEGRAM_*``."""

    model_config = SettingsConfigDict(env_prefix="GVAS_TELEGRAM_", env_file=".env", extra="ignore")

    bot_token: str = ""
    #: The bot's @name without the @, for each person's t.me Start link.
    bot_username: str = ""
    #: Telegram sends it back in ``X-Telegram-Bot-Api-Secret-Token``.
    webhook_secret: str = ""
    #: Comma-separated Telegram user ids; until launch, the only people the bot
    #: reads or answers (Cameron's during development).
    allowed_user_ids: str = ""
    launched: bool = False
    api_base_url: str = "https://api.telegram.org"
    api_timeout_seconds: float = Field(default=10.0, gt=0)

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.webhook_secret)

    @property
    def lock(self) -> TelegramLock:
        ids = frozenset(int(part) for part in self.allowed_user_ids.split(",") if part.strip())
        return TelegramLock(ids, self.launched)
