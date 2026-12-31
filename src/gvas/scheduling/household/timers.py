"""Kitchen timers for the counter screen: several named ones at once.

The server keeps each end time, so a reload or a second screen shows the
same countdown. A timer stays on the screen ringing until someone stops it,
and drops off by itself 30 minutes after it ends.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.records import SchedulingResourceRecord
from gvas.scheduling.household.records import (
    HouseholdMemberRecord,
    HouseholdTimerRecord,
    HouseholdTimerTextRecord,
)
from gvas.scheduling.household.reminders import ReminderTexter

logger = logging.getLogger(__name__)

MAX_SECONDS = 12 * 3600
MAX_RUNNING = 8
#: How long a finished timer keeps ringing on the screen if nobody stops it.
RING_FOR = timedelta(minutes=30)
#: A timer text the worker gets to later than this after the end is skipped.
TEXT_LATE = timedelta(minutes=10)
#: Timer texts one person can get in 24 hours; after that only the screen rings.
TEXTS_PER_DAY = 20


def timer_done(label: str, seconds: int) -> str:
    """'Timer done: Pasta (20 min)', or 'Timer done (20 min)' with no name."""

    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    length = " ".join(
        [f"{hours} hr"] * bool(hours) + [f"{minutes} min"] * bool(minutes)
        + [f"{secs} sec"] * bool(secs)
    )  # fmt: skip
    return f"Timer done: {label} ({length})" if label != "Timer" else f"Timer done ({length})"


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

    async def start(
        self,
        business_id: UUID,
        label: str,
        seconds: int,
        *,
        by: str,
        text_to: Sequence[UUID] = (),
    ) -> Timer:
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
            await session.flush()
            for member in dict.fromkeys(text_to):
                session.add(HouseholdTimerTextRecord(timer_id=row.id, member_id=member))
        return Timer(row.id, row.label, row.seconds, row.ends_at)

    async def texts_to(self, timer_id: UUID) -> list[UUID]:
        """The people a timer will still text when it ends."""

        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdTimerTextRecord.member_id).where(
                    HouseholdTimerTextRecord.timer_id == timer_id,
                    HouseholdTimerTextRecord.outcome.is_(None),
                )
            )
            return list(rows)

    async def people(self, business_id: UUID) -> list[tuple[UUID, str]]:
        """Who a timer can be for: each person (not a pet or the family), in order."""

        async with self._sessions() as session:
            rows = await session.execute(
                select(SchedulingResourceRecord.id, SchedulingResourceRecord.name)
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(
                    HouseholdMemberRecord.business_id == business_id,
                    HouseholdMemberRecord.is_group.is_(False),
                    HouseholdMemberRecord.does_chores.is_(True),
                )
                .order_by(HouseholdMemberRecord.position)
            )
            return [(UUID(str(row.id)), row.name) for row in rows]

    async def send_texts(
        self,
        texter: ReminderTexter,
        phones: Callable[[UUID], Awaitable[Mapping[UUID, str]]],
    ) -> int:
        """Texts each person a timer was for, once, when it ends (quiet hours
        too: someone just asked for it). ``phones`` gives the household's
        members who may get texts right now. A text is marked before it is
        sent and never tried again."""

        now = self._clock()
        async with self._sessions() as session:
            due = (
                await session.execute(
                    select(
                        HouseholdTimerTextRecord.timer_id,
                        HouseholdTimerTextRecord.member_id,
                        HouseholdTimerRecord.business_id,
                        HouseholdTimerRecord.label,
                        HouseholdTimerRecord.seconds,
                        HouseholdTimerRecord.ends_at,
                    )
                    .join(
                        HouseholdTimerRecord,
                        HouseholdTimerRecord.id == HouseholdTimerTextRecord.timer_id,
                    )
                    .where(
                        HouseholdTimerTextRecord.outcome.is_(None),
                        HouseholdTimerRecord.ends_at <= now,
                        # Silencing it while it rings still texts; stopping it before it ends doesn't.
                        or_(
                            HouseholdTimerRecord.stopped_at.is_(None),
                            HouseholdTimerRecord.stopped_at >= HouseholdTimerRecord.ends_at,
                        ),
                    )
                    .order_by(HouseholdTimerRecord.ends_at)
                )
            ).all()
        allowed: dict[UUID, Mapping[UUID, str]] = {}
        sent = 0
        for row in due:
            phone = None
            if now - row.ends_at > TEXT_LATE:
                outcome = "late"
            else:
                if row.business_id not in allowed:
                    allowed[row.business_id] = await phones(row.business_id)
                phone = allowed[row.business_id].get(row.member_id)
                if phone is None:
                    outcome = "not allowed"
                elif await self._texted(row.member_id, now) >= TEXTS_PER_DAY:
                    outcome = "capped"
                else:
                    outcome = "sending"
            if not await self._mark(row.timer_id, row.member_id, outcome, now):
                continue
            if outcome != "sending" or phone is None:
                logger.info("household timer text not sent: %s", outcome)
                continue
            try:
                await texter.send(
                    row.business_id, phone, timer_done(row.label, row.seconds),
                    key=f"household.timer:{row.timer_id}:{row.member_id}",
                )  # fmt: skip
            except Exception:
                logger.exception("household timer text failed; it isn't tried again")
                outcome = "failed"
            else:
                outcome = "sent"
                sent += 1
            await self._mark(row.timer_id, row.member_id, outcome, now, claimed=True)
        return sent

    async def _texted(self, member_id: UUID, now: datetime) -> int:
        async with self._sessions() as session:
            return int(
                await session.scalar(
                    select(func.count()).where(
                        HouseholdTimerTextRecord.member_id == member_id,
                        HouseholdTimerTextRecord.at > now - timedelta(days=1),
                        HouseholdTimerTextRecord.outcome.in_(("sending", "sent", "failed")),
                    )
                )
                or 0
            )

    async def _mark(
        self, timer_id: UUID, member_id: UUID, outcome: str, now: datetime, *, claimed: bool = False
    ) -> bool:
        async with self._sessions() as session, session.begin():
            done = await session.execute(
                update(HouseholdTimerTextRecord)
                .where(
                    HouseholdTimerTextRecord.timer_id == timer_id,
                    HouseholdTimerTextRecord.member_id == member_id,
                    HouseholdTimerTextRecord.outcome == "sending"
                    if claimed
                    else HouseholdTimerTextRecord.outcome.is_(None),
                )
                .values(outcome=outcome, at=now)
                .returning(HouseholdTimerTextRecord.timer_id)
            )
            return done.first() is not None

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
