"""Stickers on calendar days, kept in Oma's own data: the counter screen shows
them in a small slot on the day; nothing is written to Google."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import (
    HouseholdDayStickerRecord,
    HouseholdStickerRecord,
    HouseholdYearlyRecord,
)

#: The screen's own drawings (gudvector-site's stickers.tsx), by key.
BUILT_IN: dict[str, str] = {
    "tree": "Tree", "wreath": "Wreath", "gift": "Gift", "candy-cane": "Candy cane",
    "ornament": "Ornament", "stocking": "Stocking", "snowflake": "Snowflake",
    "star": "Gold star", "holly": "Holly", "santa-hat": "Santa hat", "snowman": "Snowman",
    "mitten": "Mitten", "fireworks": "Fireworks", "heart": "Heart", "shamrock": "Shamrock",
    "egg": "Easter egg", "flower": "Flower", "tulip": "Tulip", "sun": "Sun", "flag": "Flag",
    "leaf": "Fall leaf", "pumpkin": "Pumpkin", "turkey": "Turkey",
    "washi-pink": "Washi tape (pink)", "washi-mint": "Washi tape (mint)",
    "washi-gold": "Washi tape (gold)", "balloon": "Balloon", "pin-flag": "Pin flag",
    "cake": "Birthday cake",
}  # fmt: skip
#: Stickers a day holds.
DAY_MAX = 2
MINE = "mine:"
_MINE_KIND = re.compile(r"mine:[0-9a-f]{32}")
_FILLER = {"the", "a", "an", "my", "our", "mine", "sticker", "stickers", "one", "of"}


class DayStickerError(ValueError):
    """The sticker can't go on (or change) as asked; the message says why."""


@dataclass(frozen=True)
class DaySticker:
    id: UUID
    #: None: every year on that month and day.
    year: int | None
    month: int
    day: int
    kind: str


def emoji_of(text: str) -> str | None:
    """``text`` as an emoji sticker: only pictures, no letters or digits."""

    emoji = "".join(text.split())[:24]
    if not emoji or any(c.isalnum() for c in emoji) or all(ord(c) < 0x2190 for c in emoji):
        return None
    return emoji


def day_label(on: date) -> str:
    return f"{on:%b} {on.day}"


def words_of(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.casefold()) if w not in _FILLER]


class HouseholdDayStickers:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = session_factory
        self._clock = clock

    async def stickers(self, business_id: UUID) -> list[DaySticker]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdDayStickerRecord)
                .where(HouseholdDayStickerRecord.business_id == business_id)
                .order_by(HouseholdDayStickerRecord.created_at, HouseholdDayStickerRecord.id)
            )
            return [DaySticker(r.id, r.year, r.month, r.day, r.kind) for r in rows]

    async def _kind(self, session: AsyncSession, business_id: UUID, kind: str) -> str:
        kind = kind.strip()
        if kind in BUILT_IN:
            return kind
        if _MINE_KIND.fullmatch(kind):
            row = await session.get(HouseholdStickerRecord, UUID(kind[len(MINE) :]))
            if row is not None and row.business_id == business_id:
                return kind
            raise DayStickerError("That sticker isn't in Mine.")
        if emoji := emoji_of(kind):
            return emoji
        raise DayStickerError("Pick a sticker from Stickers or Mine.")

    async def add(self, business_id: UUID, on: date, kind: str, *, every_year: bool) -> UUID:
        """Puts a sticker on ``on`` (or on its month and day every year); refused
        when that day would hold more than ``DAY_MAX``."""

        async with self._sessions() as session, session.begin():
            # One add at a time per household, so two at once can't make a third.
            await session.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"day-stickers:{business_id}", 0)
                    )
                )
            )
            kind = await self._kind(session, business_id, kind)
            rows = (
                await session.scalars(
                    select(HouseholdDayStickerRecord).where(
                        HouseholdDayStickerRecord.business_id == business_id,
                        HouseholdDayStickerRecord.month == on.month,
                        HouseholdDayStickerRecord.day == on.day,
                    )
                )
            ).all()
            yearly = sum(1 for r in rows if r.year is None)
            once = Counter(r.year for r in rows if r.year is not None)
            # Every year shows on every year's date, so it meets each year's own stickers.
            busiest = max(once.values(), default=0) if every_year else once[on.year]
            if yearly + busiest >= DAY_MAX:
                raise DayStickerError(
                    f"{day_label(on)} already has {DAY_MAX} stickers, the most a day holds. "
                    "Take one down first."
                )
            sticker_id = uuid4()
            session.add(
                HouseholdDayStickerRecord(
                    id=sticker_id, business_id=business_id,
                    year=None if every_year else on.year, month=on.month, day=on.day,
                    kind=kind, created_at=self._clock(),
                )
            )  # fmt: skip
        return sticker_id

    async def remove(self, business_id: UUID, sticker_id: UUID) -> bool:
        """Takes a sticker off its day (every year, for one that repeats); False
        if it's gone already."""

        async with self._sessions() as session, session.begin():
            gone = await session.execute(
                delete(HouseholdDayStickerRecord)
                .where(
                    HouseholdDayStickerRecord.business_id == business_id,
                    HouseholdDayStickerRecord.id == sticker_id,
                )
                .returning(HouseholdDayStickerRecord.id)
            )
            return gone.first() is not None

    async def set_yearly(self, business_id: UUID, event_id: UUID, kind: str | None) -> str | None:
        """The sticker a birthday or anniversary's label shows (None: its cake or
        heart again); returns the one it had."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdYearlyRecord, event_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.private:
                raise DayStickerError("I don't see that birthday or anniversary.")
            was = row.sticker
            row.sticker = await self._kind(session, business_id, kind) if kind else None
            return was

    async def find(self, business_id: UUID, name: str) -> tuple[str, str]:
        """The sticker a text names ("the tree", "my rose", "🎂"): (kind, name)."""

        if emoji := emoji_of(name):
            return emoji, emoji
        wanted = words_of(name)
        if not wanted:
            raise DayStickerError("Say which sticker, like: put the tree sticker on Dec 24.")
        mine_first = bool(re.search(r"\b(my|mine|our)\b", name, re.IGNORECASE))
        built = [
            (key, title.lower())
            for key, title in BUILT_IN.items()
            if set(wanted) <= set(words_of(title)) | set(key.split("-"))
        ]
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdStickerRecord)
                .where(HouseholdStickerRecord.business_id == business_id,
                       HouseholdStickerRecord.removed_at.is_(None))
                .order_by(HouseholdStickerRecord.created_at.desc())
            )  # fmt: skip
            kept = [
                (MINE + r.id.hex, re.sub(r"\s+sticker$", "", r.title.strip(), flags=re.I))
                for r in rows
                if set(wanted) <= set(words_of(r.title))
            ]
        for found in (kept, built) if mine_first else (built, kept):
            # "flag" is the Flag, not the Pin flag.
            exact = [f for f in found if words_of(f[1]) == wanted]
            if len(found) == 1 or len(exact) == 1:
                return (exact or found)[0]
            if found:
                names = " or ".join(f'"{n}"' for _, n in found[:3])
                raise DayStickerError(f"Which sticker: {names}?")
        raise DayStickerError(
            f'I don\'t see a "{name.strip()}" sticker. Pick one from Stickers or Mine on '
            "the screen, or text it as an emoji."
        )
