"""Chores on the counter screen's stickies. Mom Bot adds them by text; the
screen's display link may only cross one off or back on. A crossed-off chore
stays (shown crossed off) until the next local midnight, then leaves."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import (
    HouseholdChoreRecord,
    HouseholdMemberRecord,
    HouseholdTextConsentRecord,
)
from gvas.scheduling.household.reminders import (
    JOINED_SOURCE,
    HouseholdReminders,
    ReminderTexter,
    in_quiet_hours,
    may_text,
)

logger = logging.getLogger(__name__)

#: A person gets at most one text an hour about to-dos added on the screen.
NOTICE_EVERY = timedelta(hours=1)
MAX_TODO_LINES = 20


@dataclass(frozen=True, slots=True)
class Chore:
    id: UUID
    #: None only when the person was removed from the household.
    member_id: UUID | None
    text: str
    done_at: datetime | None
    #: Added on the counter screen (so the screen may also delete it).
    added_here: bool = False
    due_on: date | None = None
    #: The one person it is kept to; None when shared.
    private_to: UUID | None = None


class HouseholdChores:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def add(
        self,
        business_id: UUID,
        text: str,
        *,
        member_id: UUID,
        added_by: str | None = None,
        due_on: date | None = None,
        private_to: UUID | None = None,
    ) -> UUID:
        made = await self.add_lines(
            business_id, [text], member_id=member_id, added_by=added_by, due_on=due_on,
            private_to=private_to,
        )  # fmt: skip
        return made[0]

    async def add_lines(
        self,
        business_id: UUID,
        lines: list[str],
        *,
        member_id: UUID,
        added_by: str | None = None,
        due_on: date | None = None,
        private_to: UUID | None = None,
    ) -> list[UUID]:
        """One to-do per line, all saved or none."""

        texts = [" ".join(line.split()) for line in lines]
        if not texts or any(not text or len(text) > 120 for text in texts):
            raise ValueError("A chore needs a short description (up to 120 characters).")
        if len(texts) > MAX_TODO_LINES:
            raise ValueError(f"Add up to {MAX_TODO_LINES} to-dos at a time.")
        ids = [uuid4() for _ in texts]
        async with self._sessions() as session, session.begin():
            takes = await session.scalar(
                select(HouseholdMemberRecord.does_chores).where(
                    HouseholdMemberRecord.resource_id == member_id,
                    HouseholdMemberRecord.business_id == business_id,
                )
            )
            if takes is None:
                raise ValueError("That person isn't in this household.")
            if not takes:
                raise ValueError("To-dos go to a person or Family, not a pet.")
            now = self._clock()
            for n, (chore_id, text) in enumerate(zip(ids, texts, strict=True)):
                session.add(
                    HouseholdChoreRecord(
                        id=chore_id, business_id=business_id, member_id=member_id, text=text,
                        created_at=now + timedelta(microseconds=n),  # keeps the typed order
                        added_by=added_by[:80] if added_by else None,
                        due_on=due_on, private_to=private_to,
                    )
                )  # fmt: skip
        return ids

    async def board(
        self, business_id: UUID, zone: ZoneInfo, *, viewer: UUID | None = None
    ) -> list[Chore]:
        """Open chores, plus ones crossed off since local midnight: the shared
        ones, and the ``viewer``'s own private ones (none for the screen)."""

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
                    or_(
                        HouseholdChoreRecord.private_to.is_(None),
                        HouseholdChoreRecord.private_to == viewer,
                    ),
                )
                .order_by(HouseholdChoreRecord.created_at, HouseholdChoreRecord.id)
            )
            return [_chore(r) for r in rows]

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
            return _chore(row)

    def _midnight(self, zone: ZoneInfo) -> datetime:
        return datetime.combine(self._clock().astimezone(zone).date(), time(), zone)

    async def remove(self, business_id: UUID, chore_id: UUID) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRecord, chore_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                return False
            row.removed_at = self._clock()
            return True

    async def rename(
        self, business_id: UUID, chore_id: UUID, text: str, *, by: str
    ) -> Chore | None:
        """The screen's edit mode rewrites a line. None when it's gone."""

        text = " ".join(text.split())
        if not text or len(text) > 120:
            raise ValueError("A chore needs a short description (up to 120 characters).")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRecord, chore_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                return None
            row.text = text
            return _chore(row)

    async def take_off(self, business_id: UUID, chore_id: UUID, *, by: str) -> bool:
        """The screen's edit mode deletes any line, texted ones too, after a Yes."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRecord, chore_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                return False
            row.removed_at, row.removed_by = self._clock(), by[:80]
            return True

    async def remove_added(self, business_id: UUID, chore_id: UUID, *, by: str) -> bool:
        """The counter screen takes back a to-do it added. Texted ones stay."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdChoreRecord, chore_id, with_for_update=True)
            if (
                row is None
                or row.business_id != business_id
                or row.removed_at is not None
                or row.added_by is None
            ):
                return False
            row.removed_at, row.removed_by = self._clock(), by[:80]
            return True

    async def send_notices(self, texter: ReminderTexter) -> int:
        """Texts each person about to-dos added for them on the screen: only
        to a phone with a recorded yes, outside quiet hours, at most one text
        an hour (later adds wait and go together)."""

        now = self._clock()
        async with self._sessions() as session:
            waiting = list(
                await session.scalars(
                    select(HouseholdChoreRecord)
                    .where(
                        HouseholdChoreRecord.added_by.is_not(None),
                        HouseholdChoreRecord.notified_at.is_(None),
                        HouseholdChoreRecord.removed_at.is_(None),
                        HouseholdChoreRecord.member_id.is_not(None),
                    )
                    .order_by(HouseholdChoreRecord.created_at)
                )
            )
        groups: dict[tuple[UUID, UUID], list[HouseholdChoreRecord]] = {}
        for row in waiting:
            if row.member_id is not None:
                groups.setdefault((row.business_id, row.member_id), []).append(row)
        sent = 0
        for (business_id, member_id), rows in groups.items():
            async with self._sessions() as session:
                consent = (
                    await session.execute(
                        select(
                            HouseholdTextConsentRecord.phone, HouseholdTextConsentRecord.source
                        ).where(
                            HouseholdTextConsentRecord.business_id == business_id,
                            HouseholdTextConsentRecord.member_id == member_id,
                            HouseholdTextConsentRecord.revoked_at.is_(None),
                        )
                    )
                ).first()
                phone = consent.phone if consent else None
                last = await session.scalar(
                    select(HouseholdChoreRecord.notified_at)
                    .where(
                        HouseholdChoreRecord.business_id == business_id,
                        HouseholdChoreRecord.member_id == member_id,
                        HouseholdChoreRecord.notified_at.is_not(None),
                        HouseholdChoreRecord.added_by.is_not(None),
                    )
                    .order_by(HouseholdChoreRecord.notified_at.desc())
                    .limit(1)
                )
            if phone:
                names = await HouseholdReminders(self._sessions, clock=self._clock).names(
                    business_id
                )
                if not may_text(names.get(member_id, ""), phone) and (
                    consent is None or consent.source != JOINED_SOURCE
                ):
                    phone = None
            if phone:
                zone = await HouseholdReminders(self._sessions, clock=self._clock).zone(business_id)
                if in_quiet_hours(now, zone) or (last is not None and now - last < NOTICE_EVERY):
                    continue
                labels = {r.added_by for r in rows}
                text = sticky_notice(
                    [r.text for r in rows], labels.pop() if len(labels) == 1 else None
                )
                try:
                    await texter.send(
                        business_id, phone, text,
                        key=f"household.todo:{member_id}:{rows[0].id}",
                    )  # fmt: skip
                except Exception:
                    # Left waiting for the next sweep; others still get theirs.
                    logger.exception("household to-do notice failed")
                    continue
                sent += 1
            async with self._sessions() as session, session.begin():
                for row in rows:
                    fresh = await session.get(HouseholdChoreRecord, row.id, with_for_update=True)
                    if fresh is not None and fresh.notified_at is None:
                        fresh.notified_at = now
        return sent


def sticky_notice(items: list[str], added_on: str | None, limit: int = 300) -> str:
    """'2 new on your sticky, added on the Kitchen:' then one numbered item a
    line; items that don't fit become '...and N more'."""

    text = (
        f"{len(items)} new on your sticky"
        + (f", added on the {added_on}" if added_on else "")
        + ":"
    )
    whole = text + "".join(f"\n{i + 1}. {item}" for i, item in enumerate(items))
    if len(whole) <= limit:
        return whole
    for i, item in enumerate(items):
        line, left = f"\n{i + 1}. {item}", len(items) - i
        more = f"\n…and {left - 1} more" if left > 1 else ""
        if len(text) + len(line) + len(more) > limit:
            return text + f"\n…and {left} more"
        text += line
    return text


def _chore(row: HouseholdChoreRecord) -> Chore:
    return Chore(
        row.id, row.member_id, row.text, row.done_at, row.added_by is not None, row.due_on,
        row.private_to,
    )  # fmt: skip
