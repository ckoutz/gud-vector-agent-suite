"""Stickers on calendar days, kept in Oma's own data: the counter screen shows
them in a small slot on the day; nothing is written to Google."""

from __future__ import annotations

import calendar
import re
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
class DayLook:
    """How a sticker sits on one day in the Day view's sticker zone: turned
    (degrees), sized (share of the biggest that fits) and placed (``x``/``y``,
    0-1 across the room left in the zone; None: its usual spot)."""

    day: date
    turn: int
    size: float
    x: float | None = None
    y: float | None = None


@dataclass(frozen=True)
class DaySticker:
    id: UUID
    #: None: every year on that month and day.
    year: int | None
    month: int
    day: int
    kind: str
    #: "month": on ``day`` of every month from ``year``/``month``.
    repeat: str | None = None
    #: Days a repeating sticker was taken off just for that day.
    skips: tuple[date, ...] = ()
    #: How it sits on the days it was turned, sized or moved.
    looks: tuple[DayLook, ...] = ()

    def on(self, when: date) -> bool:
        """Whether it shows on ``when``."""

        if when in self.skips:
            return False
        if self.repeat == "month":
            if (when.year, when.month) < (self.year or 0, self.month):
                return False
            return min(self.day, calendar.monthrange(when.year, when.month)[1]) == when.day
        if (when.month, when.day) != (self.month, self.day):
            return False
        return self.year is None or self.year == when.year


def ordinal(n: int) -> str:
    end = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{end}"


def monthly_label(day: int) -> str:
    """ "the 1st of every month" (the 29th to 31st say what shorter months do)."""

    last = " (the last day in shorter months)" if day >= 29 else ""
    return f"the {ordinal(day)} of every month{last}"


LOOK_TURN = 180
LOOK_SIZES = (0.3, 1.0)


def _of(r: HouseholdDayStickerRecord) -> DaySticker:
    looks = tuple(
        DayLook(
            date.fromisoformat(day), int(look["turn"]), float(look["size"]),
            look.get("x"), look.get("y"),
        )
        for day, look in sorted((r.looks or {}).items())
    )  # fmt: skip
    return DaySticker(r.id, r.year, r.month, r.day, r.kind, r.repeat, tuple(r.skips or ()), looks)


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


def _meets(new: DaySticker, have: list[DaySticker], start: date) -> list[date]:
    """The days ``new`` would show on that could already be full: its own days
    for eight years (repeats line up within that) and every one-date sticker's
    day it lands on."""

    days: set[date] = set()
    if new.repeat == "month":
        y, m = start.year, start.month
        for _ in range(8 * 12):
            days.add(date(y, m, min(new.day, calendar.monthrange(y, m)[1])))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    elif new.year is None:
        for y in range(start.year - 1, start.year + 8):
            if new.month != 2 or new.day != 29 or calendar.isleap(y):
                days.add(date(y, new.month, new.day))
    else:
        days.add(start)
    for h in have:
        if h.repeat != "month" and h.year is not None:
            when = date(h.year, h.month, h.day)
            if new.on(when):
                days.add(when)
    return sorted(days)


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
            return [_of(r) for r in rows]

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

    async def add(
        self,
        business_id: UUID,
        on: date,
        kind: str,
        *,
        every_year: bool = False,
        every_month: bool = False,
        month_day: int | None = None,
    ) -> UUID:
        """Puts a sticker on ``on`` (or on its month and day every year, or its day
        of every month from then); refused when a day would hold more than
        ``DAY_MAX``. ``month_day``: every month's day when it isn't ``on``'s
        (the 31st, starting in a shorter month)."""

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
            have = [
                _of(r)
                for r in await session.scalars(
                    select(HouseholdDayStickerRecord).where(
                        HouseholdDayStickerRecord.business_id == business_id
                    )
                )
            ]
            new = DaySticker(
                uuid4(),
                None if every_year and not every_month else on.year,
                on.month,
                (month_day or on.day) if every_month else on.day,
                kind,
                "month" if every_month else None,
            )
            for when in _meets(new, have, on):
                if sum(1 for h in have if h.on(when)) >= DAY_MAX:
                    raise DayStickerError(
                        f"{day_label(when)} already has {DAY_MAX} stickers, the most a day "
                        "holds. Take one down first."
                    )
            session.add(
                HouseholdDayStickerRecord(
                    id=new.id, business_id=business_id, year=new.year, month=new.month,
                    day=new.day, kind=kind, repeat=new.repeat, skips=[], looks={},
                    created_at=self._clock(),
                )
            )  # fmt: skip
        return new.id

    async def skip(self, business_id: UUID, sticker_id: UUID, on: date) -> bool:
        """Takes a repeating sticker off just ``on`` (a one-date one comes off);
        False if it's gone already."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDayStickerRecord, sticker_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                return False
            if row.repeat != "month" and row.year is not None:
                await session.delete(row)
            elif on not in (row.skips or []):
                row.skips = [*(row.skips or []), on]
            return True

    async def set_look(
        self,
        business_id: UUID,
        sticker_id: UUID,
        on: date,
        *,
        turn: int,
        size: float,
        x: float | None = None,
        y: float | None = None,
    ) -> bool:
        """How the sticker sits on ``on`` (turned, sized and placed, that day
        only); False if it's gone already."""

        spots = [v for v in (x, y) if v is not None]
        if (
            not -LOOK_TURN <= turn <= LOOK_TURN
            or not LOOK_SIZES[0] <= size <= LOOK_SIZES[1]
            or any(not 0 <= v <= 1 for v in spots)
        ):
            raise DayStickerError("Turn it at most halfway round, and keep it in its space.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDayStickerRecord, sticker_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                return False
            if not _of(row).on(on):
                raise DayStickerError(f"That sticker isn't on {day_label(on)}.")
            row.looks = {
                **(row.looks or {}),
                on.isoformat(): {
                    "turn": turn,
                    "size": round(size, 3),
                    **({"x": round(x, 3)} if x is not None else {}),
                    **({"y": round(y, 3)} if y is not None else {}),
                },  # fmt: skip
            }
            return True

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
