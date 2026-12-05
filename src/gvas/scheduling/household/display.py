"""Read-only keys for counter screens. A key opens one household's display
view and nothing else; only its hash is stored, and revoking it is final."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.messages import hash_action_token, new_action_token
from gvas.scheduling.household.records import HouseholdDisplayLinkRecord


@dataclass(frozen=True, slots=True)
class DisplayLink:
    id: UUID
    label: str
    created_at: datetime
    revoked_at: datetime | None
    last_seen_at: datetime | None


@dataclass(frozen=True, slots=True)
class IssuedLink:
    id: UUID
    #: Shown once; never stored.
    token: str


class HouseholdDisplayLinks:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = session_factory
        self._clock = clock

    async def issue(self, business_id: UUID, label: str) -> IssuedLink:
        token = new_action_token()
        link_id = uuid4()
        async with self._sessions() as session, session.begin():
            session.add(
                HouseholdDisplayLinkRecord(
                    id=link_id, business_id=business_id, token_hash=hash_action_token(token),
                    label=label.strip()[:80] or "Counter", created_at=self._clock(),
                )
            )  # fmt: skip
        return IssuedLink(link_id, token)

    async def revoke(self, business_id: UUID, link_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            link = await session.get(HouseholdDisplayLinkRecord, link_id, with_for_update=True)
            if link is None or link.business_id != business_id:
                return False
            if link.revoked_at is None:
                link.revoked_at = self._clock()
            return True

    async def links(self, business_id: UUID) -> list[DisplayLink]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdDisplayLinkRecord)
                .where(HouseholdDisplayLinkRecord.business_id == business_id)
                .order_by(HouseholdDisplayLinkRecord.created_at)
            )
            return [
                DisplayLink(row.id, row.label, row.created_at, row.revoked_at, row.last_seen_at)
                for row in rows
            ]

    async def household(self, token: str) -> UUID | None:
        """The household a live key opens, or None."""

        opened = await self.opened(token)
        return opened[0] if opened else None

    async def opened(self, token: str) -> tuple[UUID, str] | None:
        """The household and label of a live key, or None."""

        if not token or len(token) > 128:
            return None
        async with self._sessions() as session, session.begin():
            link = await session.scalar(
                select(HouseholdDisplayLinkRecord).where(
                    HouseholdDisplayLinkRecord.token_hash == hash_action_token(token)
                )
            )
            if link is None or link.revoked_at is not None:
                return None
            link.last_seen_at = self._clock()
            return link.business_id, link.label
