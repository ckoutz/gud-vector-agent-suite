"""A household member joins Oma from their own phone. A texter who already
texts Oma asks to "add Emily" and gets a one-time code; Emily texts that code
to Oma's number, and from then on her phone speaks for her. Oma never texts
her first: the first text she gets is the answer to her code, and reminders
and the morning text start only after she replies YES.

Off unless the deployment turns it on; until a code is texted back, a phone
that isn't on file still gets nothing."""

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.messages import hash_action_token
from gvas.scheduling.household.records import (
    HouseholdJoinRecord,
    HouseholdMemberRecord,
    HouseholdTextConsentRecord,
)
from gvas.scheduling.household.reminders import JOINED_SOURCE, HouseholdReminders, ReminderError

JOIN_TTL = timedelta(minutes=30)
_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_ADD = re.compile(r"add\s+([a-z][a-z'\-]*)(?:\s+to\s+oma)?[.!]?", re.IGNORECASE)


def _hash(text: str) -> str | None:
    folded = "".join(text.split()).replace("-", "").upper()
    if len(folded) != 8 or any(c not in _LETTERS for c in folded):
        return None
    return hash_action_token("join:" + folded)


def add_request(text: str) -> str | None:
    """The name in "add Emily" (or "add Emily to Oma"); None for anything else."""

    said = _ADD.fullmatch(text.strip())
    return said.group(1) if said else None


@dataclass(frozen=True)
class Welcome:
    reply: str
    tell_phone: str
    told: str
    key: str


class HouseholdJoins:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._reminders = HouseholdReminders(sessions)

    async def issue(self, business_id: UUID, name: str, by_phone: str) -> str | None:
        """The reply to "add <name>": a one-time code for a person who can't
        text Oma yet. None when ``name`` isn't such a person, so the text goes
        to Oma as usual."""

        try:
            member = await self._reminders.member_id(business_id, name)
        except ReminderError:
            return None
        if member is None:
            return None
        names = await self._reminders.names(business_id)
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdMemberRecord, member)
            if row is None or row.business_id != business_id or row.is_group or not row.does_chores:
                return None
            if await self._on_file(session, business_id, member):
                return f"{names[member]} already texts Oma."
            code = "".join(secrets.choice(_LETTERS) for _ in range(8))
            session.add(
                HouseholdJoinRecord(
                    id=uuid4(), business_id=business_id, member_id=member,
                    code_hash=_hash(code), by_phone=by_phone, created_at=self._clock(),
                )
            )  # fmt: skip
        return (
            f"Code for {names[member]}: {code[:4]}-{code[4:]}. They text it to this number "
            f"from their own phone within 30 minutes; it works once. I'll tell you when "
            f"they've joined."
        )

    async def _on_file(self, session: AsyncSession, business_id: UUID, member: UUID) -> bool:
        consent = await session.scalar(
            select(HouseholdTextConsentRecord.id).where(
                HouseholdTextConsentRecord.business_id == business_id,
                HouseholdTextConsentRecord.member_id == member,
                HouseholdTextConsentRecord.revoked_at.is_(None),
            )
        )
        joined = await session.scalar(
            select(HouseholdJoinRecord.id).where(
                HouseholdJoinRecord.business_id == business_id,
                HouseholdJoinRecord.member_id == member,
                HouseholdJoinRecord.joined_at.is_not(None),
                HouseholdJoinRecord.revoked_at.is_(None),
            )
        )
        return consent is not None or joined is not None

    async def redeem(self, business_id: UUID, phone: str, text: str) -> bool:
        """Links ``phone`` to the member when ``text`` is a fresh, unused code."""

        hashed = _hash(text)
        if hashed is None:
            return False
        now = self._clock()
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(HouseholdJoinRecord)
                .where(
                    HouseholdJoinRecord.business_id == business_id,
                    HouseholdJoinRecord.code_hash == hashed,
                )
                .with_for_update()
            )
            if row is not None:
                # One phone per member even when two codes are texted at once.
                await session.get(HouseholdMemberRecord, row.member_id, with_for_update=True)
            if (
                row is None
                or row.joined_at is not None
                or row.revoked_at is not None
                or now - row.created_at > JOIN_TTL
                or phone == row.by_phone
                or await self._on_file(session, business_id, row.member_id)
                or await self._phone_taken(session, business_id, phone)
            ):
                return False
            row.phone, row.joined_at = phone, now
            return True

    async def _phone_taken(self, session: AsyncSession, business_id: UUID, phone: str) -> bool:
        consent = await session.scalar(
            select(HouseholdTextConsentRecord.id).where(
                HouseholdTextConsentRecord.business_id == business_id,
                HouseholdTextConsentRecord.phone == phone,
                HouseholdTextConsentRecord.revoked_at.is_(None),
            )
        )
        return consent is not None or await self._live(session, business_id, phone) is not None

    async def _live(
        self, session: AsyncSession, business_id: UUID, phone: str
    ) -> HouseholdJoinRecord | None:
        row: HouseholdJoinRecord | None = await session.scalar(
            select(HouseholdJoinRecord).where(
                HouseholdJoinRecord.business_id == business_id,
                HouseholdJoinRecord.phone == phone,
                HouseholdJoinRecord.joined_at.is_not(None),
                HouseholdJoinRecord.revoked_at.is_(None),
            )
        )
        return row

    async def phones(self, business_id: UUID) -> frozenset[str]:
        """The phones that joined and may text Oma."""

        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdJoinRecord.phone).where(
                    HouseholdJoinRecord.business_id == business_id,
                    HouseholdJoinRecord.joined_at.is_not(None),
                    HouseholdJoinRecord.revoked_at.is_(None),
                )
            )
            return frozenset(phone for phone in rows if phone)

    async def member(self, business_id: UUID, phone: str) -> UUID | None:
        async with self._sessions() as session:
            row = await self._live(session, business_id, phone)
        return row.member_id if row else None

    async def welcome(self, business_id: UUID, phone: str) -> Welcome | None:
        """Oma's first answer to a phone that just joined, once."""

        names = await self._reminders.names(business_id)
        async with self._sessions() as session, session.begin():
            row = await self._live(session, business_id, phone)
            if row is None or row.welcomed_at is not None:
                return None
            row.welcomed_at = self._clock()
            name = names.get(row.member_id, "there")
            return Welcome(
                intro(name), row.by_phone, f"{name} joined Oma.", f"household-join:{row.id}"
            )

    async def asked_at(self, business_id: UUID, phone: str) -> datetime | None:
        """When the welcome asked this phone for YES, while it is unanswered."""

        async with self._sessions() as session:
            row = await self._live(session, business_id, phone)
        return row.welcomed_at if row and row.said_yes_at is None else None

    async def yes(self, business_id: UUID, phone: str) -> str | None:
        """Her YES to texts from Oma, after the welcome asked for it."""

        now = self._clock()
        async with self._sessions() as session, session.begin():
            row = await self._live(session, business_id, phone)
            if row is None or row.welcomed_at is None or row.said_yes_at is not None:
                return None
            row.said_yes_at = now
            await session.execute(
                update(HouseholdTextConsentRecord)
                .where(
                    HouseholdTextConsentRecord.business_id == business_id,
                    HouseholdTextConsentRecord.member_id == row.member_id,
                    HouseholdTextConsentRecord.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            session.add(
                HouseholdTextConsentRecord(
                    id=uuid4(), business_id=business_id, member_id=row.member_id,
                    phone=phone, source=JOINED_SOURCE, consented_at=now,
                )
            )  # fmt: skip
        return "Done: I'll text you reminders and the morning summary at this number."


def is_code_reply(reply: str) -> bool:
    """Oma's reply carrying a join code, kept out of the model's history."""

    return reply.startswith("Code for ") and "it works once" in reply


def intro(name: str) -> str:
    return (
        f"Hi {name}, I'm Oma, the household's assistant. Text me to add things to the "
        f"family calendar, chores, to-dos and the shopping list, set reminders, or ask "
        f"what's coming up. I can't see your personal calendar. Your texts are sent to an "
        f"AI service (OpenAI) to answer them, and kept like the household's other texts. "
        f"Want reminders and a morning text from me? Reply YES. Until then I only answer "
        f"when you text."
    )
