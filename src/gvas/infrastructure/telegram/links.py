import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.telegram.records import PilotTelegramLinkRecord
from gvas.scheduling.core.messages import hash_action_token
from gvas.scheduling.household.records import HouseholdMemberRecord, HouseholdTextConsentRecord
from gvas.scheduling.household.reminders import TELEGRAM_ADDRESS_PREFIX

TELEGRAM_CONVERSATION_PREFIX = "telegram:"
INVITE_DAYS = 7
# A linked Telegram is kept as the person's texting address (TELEGRAM_ADDRESS_PREFIX),
# so Oma's reminders and morning summary reach it like a phone.
CONSENT_SOURCE = "telegram start"


@dataclass(frozen=True)
class TelegramMember:
    business_id: UUID
    member_id: UUID


def telegram_conversation(user_id: int) -> str:
    return f"{TELEGRAM_CONVERSATION_PREFIX}{user_id}"


def telegram_address(user_id: int) -> str:
    return f"{TELEGRAM_ADDRESS_PREFIX}{user_id}"


def telegram_user(address: str) -> int | None:
    prefix, _, user = address.partition(":")
    if f"{prefix}:" != TELEGRAM_ADDRESS_PREFIX or not user.isdigit():
        return None
    return int(user)


class TelegramLinks:
    """Who each Telegram user is: one family member, linked once by a code."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def invite(self, business_id: UUID, member_id: UUID) -> str:
        """A one-time Start code for one member, good for a week."""

        code = secrets.token_urlsafe(18)
        now = self._clock()
        async with self._sessions() as session, session.begin():
            member = await session.scalar(
                select(HouseholdMemberRecord.resource_id).where(
                    HouseholdMemberRecord.resource_id == member_id,
                    HouseholdMemberRecord.business_id == business_id,
                    HouseholdMemberRecord.is_group.is_(False),
                )
            )
            if member is None:
                raise ValueError("no such person in this family")
            session.add(
                PilotTelegramLinkRecord(
                    id=uuid4(),
                    business_id=business_id,
                    member_id=member_id,
                    code_hash=hash_action_token(code),
                    expires_at=now + timedelta(days=INVITE_DAYS),
                    created_at=now,
                )
            )
        return code

    async def link(self, code: str, user_id: int, chat_id: int) -> TelegramMember | None:
        """Uses a code once; None when it is unknown, used, expired, or this
        Telegram is already someone's."""

        now = self._clock()
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(PilotTelegramLinkRecord)
                .where(PilotTelegramLinkRecord.code_hash == hash_action_token(code))
                .with_for_update()
            )
            if row is None or row.telegram_user_id is not None or row.expires_at <= now:
                return None
            taken = await session.scalar(
                select(PilotTelegramLinkRecord.id).where(
                    PilotTelegramLinkRecord.telegram_user_id == user_id
                )
            )
            if taken is not None:
                return None
            row.telegram_user_id, row.chat_id, row.linked_at = user_id, chat_id, now
            await _consent(session, row, now)
            return TelegramMember(row.business_id, row.member_id)

    async def member(self, user_id: int) -> TelegramMember | None:
        """The linked person, unless they sent /stop."""

        async with self._sessions() as session:
            row = await session.scalar(
                select(PilotTelegramLinkRecord).where(
                    PilotTelegramLinkRecord.telegram_user_id == user_id,
                    PilotTelegramLinkRecord.stopped_at.is_(None),
                )
            )
        return None if row is None else TelegramMember(row.business_id, row.member_id)

    async def stopped(self, user_id: int) -> bool:
        async with self._sessions() as session:
            at = await session.scalar(
                select(PilotTelegramLinkRecord.stopped_at).where(
                    PilotTelegramLinkRecord.telegram_user_id == user_id
                )
            )
        return at is not None

    async def stop(self, user_id: int) -> bool:
        return await self._set_stopped(user_id, self._clock())

    async def restart(self, user_id: int) -> bool:
        return await self._set_stopped(user_id, None)

    async def _set_stopped(self, user_id: int, at: datetime | None) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(PilotTelegramLinkRecord).where(
                    PilotTelegramLinkRecord.telegram_user_id == user_id
                )
            )
            if row is None:
                return False
            row.stopped_at = at
            if at is None:
                await _consent(session, row, self._clock())
            else:
                await _revoke(session, row, at)
            return True

    async def sender(self, business_id: UUID, conversation_id: str) -> UUID | None:
        """The family member a Telegram conversation is with, for Oma."""

        prefix, _, user = conversation_id.partition(":")
        if f"{prefix}:" != TELEGRAM_CONVERSATION_PREFIX or not user.isdigit():
            return None
        found = await self.member(int(user))
        return found.member_id if found and found.business_id == business_id else None


async def _revoke(session: AsyncSession, row: PilotTelegramLinkRecord, at: datetime) -> None:
    await session.execute(
        update(HouseholdTextConsentRecord)
        .where(
            HouseholdTextConsentRecord.business_id == row.business_id,
            HouseholdTextConsentRecord.member_id == row.member_id,
            HouseholdTextConsentRecord.revoked_at.is_(None),
        )
        .values(revoked_at=at)
    )


async def _consent(session: AsyncSession, row: PilotTelegramLinkRecord, at: datetime) -> None:
    """The person's own /start is their yes to Oma's messages; it replaces
    any earlier answer, as a texted yes does."""

    assert row.telegram_user_id is not None
    await _revoke(session, row, at)
    session.add(
        HouseholdTextConsentRecord(
            id=uuid4(),
            business_id=row.business_id,
            member_id=row.member_id,
            phone=telegram_address(row.telegram_user_id),
            source=CONSENT_SOURCE,
            consented_at=at,
        )
    )
