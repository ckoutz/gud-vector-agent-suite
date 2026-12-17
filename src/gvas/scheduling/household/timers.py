"""Kitchen timers for the counter screen: several named ones at once.

The server keeps each end time, so a reload or a second screen shows the
same countdown. A timer stays on the screen ringing until someone stops it,
and drops off by itself 30 minutes after it ends.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdTimerRecord

MAX_SECONDS = 12 * 3600
MAX_RUNNING = 8
#: How long a finished timer keeps ringing on the screen if nobody stops it.
RING_FOR = timedelta(minutes=30)


class TimerError(ValueError):
    pass


@dataclass(frozen=True)
class Timer:
    id: UUID
    label: str
    seconds: int
    ends_at: datetime


class HouseholdTimers:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def running(self, business_id: UUID) -> list[Timer]:
        """Counting down or ringing, soonest first."""
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdTimerRecord)
                .where(
                    HouseholdTimerRecord.business_id == business_id,
                    HouseholdTimerRecord.stopped_at.is_(None),
                    HouseholdTimerRecord.ends_at > self._clock() - RING_FOR,
                )
                .order_by(HouseholdTimerRecord.ends_at)
            )
            return [Timer(r.id, r.label, r.seconds, r.ends_at) for r in rows]

    async def start(self, business_id: UUID, label: str, seconds: int, *, by: str) -> Timer:
        label = " ".join(label.split())[:40] or "Timer"
        if not 1 <= seconds <= MAX_SECONDS:
            raise TimerError("A timer can run from 1 second to 12 hours.")
        if len(await self.running(business_id)) >= MAX_RUNNING:
            raise TimerError(f"{MAX_RUNNING} timers are already going; stop one first.")
        now = self._clock().astimezone(UTC)
        row = HouseholdTimerRecord(
            id=uuid4(), business_id=business_id, label=label, seconds=seconds,
            ends_at=now + timedelta(seconds=seconds), started_by=by[:80], created_at=now,
        )  # fmt: skip
        async with self._sessions() as session, session.begin():
            session.add(row)
        return Timer(row.id, row.label, row.seconds, row.ends_at)

    async def stop(self, business_id: UUID, timer_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdTimerRecord, timer_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.stopped_at is not None:
                return False
            row.stopped_at = self._clock()
            return True

    def left(self, timer: Timer) -> int:
        """Seconds still to count down; 0 once it is ringing."""
        return max(0, round((timer.ends_at - self._clock()).total_seconds()))

    async def find(self, business_id: UUID, label: str | None) -> list[Timer]:
        """Running timers whose name contains the words, or all with no words."""
        timers = await self.running(business_id)
        words = " ".join((label or "").lower().split())
        return [t for t in timers if words in t.label.lower()] if words else timers
