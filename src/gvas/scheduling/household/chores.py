"""Chores on the counter screen's stickies. Mom Bot adds them by text; the
screen's display link may only cross one off or back on. A crossed-off chore
stays (shown crossed off) until the next local midnight, then leaves."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdChoreRecord, HouseholdMemberRecord
from gvas.scheduling.household.reminders import HouseholdReminders


@dataclass(frozen=True, slots=True)
class Chore:
    id: UUID
    #: None only when the person was removed from the household.
    member_id: UUID | None
    text: str
    done_at: datetime | None


class HouseholdChores:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def add(self, business_id: UUID, text: str, *, member_id: UUID) -> UUID:
        text = " ".join(text.split())
        if not text or len(text) > 120:
            raise ValueError("A chore needs a short description (up to 120 characters).")
        chore_id = uuid4()
        async with self._sessions() as session, session.begin():
            if (
                await session.scalar(
                    select(HouseholdMemberRecord.resource_id).where(
                        HouseholdMemberRecord.resource_id == member_id,
                        HouseholdMemberRecord.business_id == business_id,
                    )
                )
                is None
            ):
                raise ValueError("That person isn't in this household.")
            session.add(
                HouseholdChoreRecord(
                    id=chore_id, business_id=business_id, member_id=member_id, text=text,
                    created_at=self._clock(),
                )
            )  # fmt: skip
        return chore_id

    async def board(self, business_id: UUID, zone: ZoneInfo) -> list[Chore]:
        """Open chores, plus ones crossed off since local midnight."""

        midnight = self._midnight(zone)
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdChoreRecord)
                .where(
                    HouseholdChoreRecord.business_id == business_id,
                    HouseholdChoreRecord.removed_at.is_(None),
                    or_(
                        HouseholdChoreRecord.done_at.is_(None),
                        HouseholdChoreRecord.done_at >= midnight,
                    ),
                )
                .order_by(HouseholdChoreRecord.created_at, HouseholdChoreRecord.id)
            )
            return [Chore(r.id, r.member_id, r.text, r.done_at) for r in rows]

    async def mark(self, business_id: UUID, chore_id: UUID, *, done: bool, by: str) -> Chore | None:
        """Cross a chore off (or back on). None when it isn't on this
        household's board any more."""

        midnight = self._midnight(await HouseholdReminders(self._sessions).zone(business_id))
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRecord, chore_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                return None
            if row.done_at is not None and row.done_at < midnight:
                return None  # already off the board; a stale screen can't revive it
            if done and row.done_at is None:
                row.done_at, row.done_by = self._clock(), by[:80]
            elif not done:
                row.done_at = row.done_by = None
            return Chore(row.id, row.member_id, row.text, row.done_at)

    def _midnight(self, zone: ZoneInfo) -> datetime:
        return datetime.combine(self._clock().astimezone(zone).date(), time(), zone)

    async def remove(self, business_id: UUID, chore_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRecord, chore_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                return False
            row.removed_at = self._clock()
            return True
