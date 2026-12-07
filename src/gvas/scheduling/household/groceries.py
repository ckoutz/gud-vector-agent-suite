"""The household's one shared grocery list.

Lines are added by text or on the counter screen and checked off there like
chores. A checked line stays (crossed out) for a day, or until someone taps
"Clear checked", so a wrong tap can be undone.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdGroceryItemRecord

MAX_OPEN = 100
CHECKED_FOR = timedelta(days=1)


class GroceryError(ValueError):
    pass


@dataclass(frozen=True)
class Grocery:
    id: UUID
    text: str
    done_at: datetime | None


def _of(row: HouseholdGroceryItemRecord) -> Grocery:
    return Grocery(row.id, row.text, row.done_at)


def _clean(text: str) -> str:
    return " ".join(text.split())[:80]


class HouseholdGroceries:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def items(self, business_id: UUID) -> list[Grocery]:
        """Open lines first (oldest first), then today's checked ones."""
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdGroceryItemRecord)
                .where(
                    HouseholdGroceryItemRecord.business_id == business_id,
                    HouseholdGroceryItemRecord.cleared_at.is_(None),
                    (HouseholdGroceryItemRecord.done_at.is_(None))
                    | (HouseholdGroceryItemRecord.done_at > self._clock() - CHECKED_FOR),
                )
                .order_by(
                    HouseholdGroceryItemRecord.done_at.is_not(None),
                    HouseholdGroceryItemRecord.created_at,
                    HouseholdGroceryItemRecord.id,
                )
            )
            return [_of(r) for r in rows]

    async def add(self, business_id: UUID, texts: Sequence[str], *, by: str) -> list[Grocery]:
        """Adds each line not already open on the list (any capitals)."""
        wanted = [t for t in (_clean(t) for t in texts) if t]
        if not wanted:
            raise GroceryError("Say what to add.")
        now = self._clock()
        async with self._sessions() as session, session.begin():
            open_rows = list(
                await session.scalars(
                    select(HouseholdGroceryItemRecord)
                    .where(
                        HouseholdGroceryItemRecord.business_id == business_id,
                        HouseholdGroceryItemRecord.cleared_at.is_(None),
                        HouseholdGroceryItemRecord.done_at.is_(None),
                    )
                    .with_for_update()
                )
            )
            have = {r.text.lower() for r in open_rows}
            added: list[HouseholdGroceryItemRecord] = []
            for text in wanted:
                if text.lower() in have:
                    continue
                have.add(text.lower())
                row = HouseholdGroceryItemRecord(
                    id=uuid4(), business_id=business_id, text=text, added_by=by[:80],
                    created_at=now + timedelta(microseconds=len(added)),  # keeps their order
                )  # fmt: skip
                session.add(row)
                added.append(row)
            if len(open_rows) + len(added) > MAX_OPEN:
                raise GroceryError(f"The list is full ({MAX_OPEN}); clear some first.")
        return [_of(r) for r in added]

    async def tick(self, business_id: UUID, item_id: UUID, *, done: bool) -> Grocery | None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdGroceryItemRecord, item_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.cleared_at is not None:
                return None
            if done and row.done_at is None:
                row.done_at = self._clock()
            elif not done and row.done_at is not None:
                # Re-added since it was checked: keep the one open copy.
                twin = await session.scalar(
                    select(HouseholdGroceryItemRecord).where(
                        HouseholdGroceryItemRecord.business_id == business_id,
                        HouseholdGroceryItemRecord.cleared_at.is_(None),
                        HouseholdGroceryItemRecord.done_at.is_(None),
                        func.lower(HouseholdGroceryItemRecord.text) == row.text.lower(),
                    )
                )
                if twin is not None:
                    row.cleared_at = self._clock()
                    return _of(twin)
                row.done_at = None
            return _of(row)

    async def remove(self, business_id: UUID, item_ids: Sequence[UUID]) -> list[str]:
        """Takes lines off the list (an undo); the texts of those taken off."""

        async with self._sessions() as session, session.begin():
            rows = await session.scalars(
                select(HouseholdGroceryItemRecord).where(
                    HouseholdGroceryItemRecord.business_id == business_id,
                    HouseholdGroceryItemRecord.id.in_(list(item_ids)),
                    HouseholdGroceryItemRecord.cleared_at.is_(None),
                )
            )
            gone = []
            for row in rows:
                row.cleared_at = self._clock()
                gone.append(row.text)
        return gone

    async def clear_checked(self, business_id: UUID) -> int:
        async with self._sessions() as session, session.begin():
            rows = await session.scalars(
                select(HouseholdGroceryItemRecord)
                .where(
                    HouseholdGroceryItemRecord.business_id == business_id,
                    HouseholdGroceryItemRecord.cleared_at.is_(None),
                    HouseholdGroceryItemRecord.done_at.is_not(None),
                )
                .with_for_update()
            )
            count = 0
            for row in rows:
                row.cleared_at = self._clock()
                count += 1
            return count
