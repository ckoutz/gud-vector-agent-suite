"""Oma's read-only connector for outside assistants (Claude first).

Each assistant signs in on its own: the household's owner gets a one-time
connect code (``gvas-household-setup connector-code``), types it on the
sign-in page the assistant opens, and the assistant gets its own key. That
key reads only what the household's checklist allows (chores, shopping; all
off by default), as short text, and every read is logged. Nothing here
writes to the household's lists."""

import base64
import hashlib
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.messages import hash_action_token, new_action_token
from gvas.scheduling.core.records import SchedulingResourceRecord
from gvas.scheduling.household.records import (
    HouseholdChoreRecord,
    HouseholdConnectorClientRecord,
    HouseholdConnectorLinkRecord,
    HouseholdConnectorReadRecord,
    HouseholdConnectorSettingsRecord,
    HouseholdGroceryItemRecord,
)

logger = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=30)
GRANT_TTL = timedelta(minutes=10)
MAX_LINES = 40
CHORES, SHOPPING = "chores", "shopping"
TOPICS = (CHORES, SHOPPING)
_CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
#: Any dash or space between the digits (a no-break hyphen as well as "-").
_PHONE = re.compile(r"[+\uff0b]?\d[\d\s().\-\u2010-\u2015\u2212\ufe63\uff0d]{5,}\d")


def _code_hash(code: str) -> str | None:
    folded = "".join(code.split()).replace("-", "").upper()
    if len(folded) != 8 or any(c not in _CODE_LETTERS for c in folded):
        return None
    return hash_action_token("connector:" + folded)


def _short(text: str) -> str:
    # A phone number has 7 or more digits; "100-150 g" or "2-3 lbs" stays.
    return _PHONE.sub(
        lambda m: "[number]" if sum(c.isdigit() for c in m[0]) >= 7 else m[0],
        " ".join(text.split()),
    )[:80]


@dataclass(frozen=True, slots=True)
class ConnectorLink:
    id: UUID
    label: str
    created_at: datetime
    connected: bool
    revoked_at: datetime | None
    last_seen_at: datetime | None


@dataclass(frozen=True, slots=True)
class Checklist:
    chores: bool = False
    shopping: bool = False

    def allows(self, topic: str) -> bool:
        return bool(getattr(self, topic, False))


@dataclass(frozen=True, slots=True)
class Reader:
    """Who is reading: the household and that assistant's own sign-in."""

    business_id: UUID
    link_id: UUID
    label: str


class HouseholdConnector:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    # The owner's side (the setup command).

    async def issue_code(self, business_id: UUID, label: str) -> tuple[UUID, str]:
        code = "".join(secrets.choice(_CODE_LETTERS) for _ in range(8))
        link_id = uuid4()
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdConnectorLinkRecord(
                    id=link_id, business_id=business_id, label=label.strip()[:80] or "Claude",
                    created_at=self._clock(), code_hash=_code_hash(code),
                )
            )  # fmt: skip
        return link_id, f"{code[:4]}-{code[4:]}"

    async def links(self, business_id: UUID) -> list[ConnectorLink]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdConnectorLinkRecord)
                .where(HouseholdConnectorLinkRecord.business_id == business_id)
                .order_by(HouseholdConnectorLinkRecord.created_at)
            )
            return [
                ConnectorLink(
                    r.id, r.label, r.created_at, r.token_hash is not None, r.revoked_at,
                    r.last_seen_at,
                )
                for r in rows
            ]  # fmt: skip

    async def revoke(self, business_id: UUID, link_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            link = await session.get(HouseholdConnectorLinkRecord, link_id, with_for_update=True)
            if link is None or link.business_id != business_id:
                return False
            if link.revoked_at is None:
                link.revoked_at = self._clock()
            return True

    async def checklist(self, business_id: UUID) -> Checklist:
        async with self._sessions() as session:
            row = await session.get(HouseholdConnectorSettingsRecord, business_id)
            return Checklist() if row is None else Checklist(row.chores, row.shopping)

    async def allow(self, business_id: UUID, topic: str, on: bool) -> Checklist:
        if topic not in TOPICS:
            raise ValueError(f"Only {' and '.join(TOPICS)} can be turned on.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdConnectorSettingsRecord, business_id)
            if row is None:
                row = HouseholdConnectorSettingsRecord(
                    business_id=business_id, chores=False, shopping=False
                )
                session.add(row)
            setattr(row, topic, on)
            return Checklist(row.chores, row.shopping)

    # The assistant's side (OAuth sign-in).

    async def register(self, name: str, redirect_uris: list[str]) -> str:
        client_id = new_action_token()[:40]
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdConnectorClientRecord(
                    id=client_id, name=name.strip()[:80] or "Assistant",
                    redirect_uris=redirect_uris, created_at=self._clock(),
                )
            )  # fmt: skip
        return client_id

    async def redirect_uris(self, client_id: str) -> list[str] | None:
        async with self._sessions() as session:
            row = await session.get(HouseholdConnectorClientRecord, client_id[:64])
            return None if row is None else list(row.redirect_uris)

    async def grant(
        self, code: str, *, client_id: str, redirect_uri: str, challenge: str
    ) -> str | None:
        """Swap a fresh, unused connect code for a short-lived sign-in code."""

        hashed = _code_hash(code)
        if hashed is None:
            return None
        now = self._clock()
        async with self._sessions() as session, session.begin():
            link = await session.scalar(
                select(HouseholdConnectorLinkRecord)
                .where(HouseholdConnectorLinkRecord.code_hash == hashed)
                .with_for_update()
            )
            if link is None or link.revoked_at is not None or now - link.created_at > CODE_TTL:
                return None
            grant = new_action_token()
            link.code_hash = None
            link.client_id, link.redirect_uri, link.challenge = client_id, redirect_uri, challenge
            link.grant_hash, link.granted_at = hash_action_token(grant), now
            return grant

    async def exchange(
        self, grant: str, *, client_id: str, redirect_uri: str, verifier: str
    ) -> str | None:
        """The assistant's key for a sign-in code, once, with its PKCE verifier."""

        now = self._clock()
        async with self._sessions() as session, session.begin():
            link = await session.scalar(
                select(HouseholdConnectorLinkRecord)
                .where(HouseholdConnectorLinkRecord.grant_hash == hash_action_token(grant))
                .with_for_update()
            )
            if link is None:
                return None
            link.grant_hash = None  # one try only
            if (
                link.revoked_at is not None
                or link.granted_at is None
                or now - link.granted_at > GRANT_TTL
                or link.client_id != client_id
                or link.redirect_uri != redirect_uri
                or link.challenge is None
                or not secrets.compare_digest(_s256(verifier), link.challenge)
            ):
                return None
            token = new_action_token()
            link.token_hash, link.last_seen_at = hash_action_token(token), now
            return token

    async def reader(self, token: str) -> Reader | None:
        if not 32 <= len(token) <= 128:
            return None
        async with self._sessions() as session, session.begin():
            link = await session.scalar(
                select(HouseholdConnectorLinkRecord).where(
                    HouseholdConnectorLinkRecord.token_hash == hash_action_token(token)
                )
            )
            if link is None or link.revoked_at is not None:
                return None
            link.last_seen_at = self._clock()
            return Reader(link.business_id, link.id, link.label)

    # The reads.

    async def read(self, reader: Reader, topic: str) -> str | None:
        """Short text for ``topic``, or None when the checklist has it off."""

        if not (await self.checklist(reader.business_id)).allows(topic):
            await self.log(reader, topic, "off", 0)
            return None
        lines = await (self._chores if topic == CHORES else self._shopping)(reader.business_id)
        await self.log(reader, topic, "ok", len(lines))
        shown = lines[:MAX_LINES]
        more = len(lines) - len(shown)
        if not shown:
            return (
                "Nothing on the chores list." if topic == CHORES else "The shopping list is empty."
            )
        return "\n".join([*shown, *([f"(and {more} more)"] if more else [])])

    async def log(self, reader: Reader, tool: str, outcome: str, lines: int) -> None:
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdConnectorReadRecord(
                    id=uuid4(), business_id=reader.business_id, link_id=reader.link_id,
                    tool=tool[:40], outcome=outcome, lines=lines, at=self._clock(),
                )
            )  # fmt: skip
        logger.info(
            "connector read %s by %s (%s): %s, %d lines",
            tool, reader.link_id, reader.business_id, outcome, lines,
        )  # fmt: skip

    async def _chores(self, business_id: UUID) -> list[str]:
        # Shared, open to-dos only: never anyone's private ones.
        async with self._sessions() as session:
            rows = await session.execute(
                select(
                    HouseholdChoreRecord.text,
                    HouseholdChoreRecord.due_on,
                    SchedulingResourceRecord.name,
                )
                .outerjoin(
                    SchedulingResourceRecord,
                    SchedulingResourceRecord.id == HouseholdChoreRecord.member_id,
                )
                .where(
                    HouseholdChoreRecord.business_id == business_id,
                    HouseholdChoreRecord.removed_at.is_(None),
                    HouseholdChoreRecord.done_at.is_(None),
                    HouseholdChoreRecord.private_to.is_(None),
                )
                .order_by(HouseholdChoreRecord.created_at, HouseholdChoreRecord.id)
            )
            return [
                f"- {_short(name or 'Family')}: {_short(text)}"
                + (f" (due {due:%a %b %-d})" if due else "")
                for text, due, name in rows
            ]

    async def _shopping(self, business_id: UUID) -> list[str]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdGroceryItemRecord.text)
                .where(
                    HouseholdGroceryItemRecord.business_id == business_id,
                    HouseholdGroceryItemRecord.cleared_at.is_(None),
                    HouseholdGroceryItemRecord.done_at.is_(None),
                )
                .order_by(HouseholdGroceryItemRecord.created_at, HouseholdGroceryItemRecord.id)
            )
            return [f"- {_short(text)}" for text in rows]


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
