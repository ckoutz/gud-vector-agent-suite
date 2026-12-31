"""Stickers on calendar days, kept in Oma's own data: the counter screen shows
them in a small slot on the day; nothing is written to Google."""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.domain.identifiers import JsonValue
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
DAY_MAX = 1
MINE = "mine:"
_MINE_KIND = re.compile(r"mine:[0-9a-f]{32}")
_FILLER = {
    "the",
    "a",
    "an",
    "my",
    "our",
    "ours",
    "mine",
    "sticker",
    "stickers",
    "one",
    "of",
    "from",
    "in",
}


class DayStickerError(ValueError):
    """The sticker can't go on (or change) as asked; the message says why."""


@dataclass(frozen=True)
class DayLook:
    """How a sticker sits on one day in the Day view's sticker zone: turned
    (degrees), sized (share of the biggest that fits) and placed (``x``/``y``,
    0-1 across the room left in the zone; None: its usual spot). In Month and
    Week, nudged from its corner by ``nx``/``ny`` (shares of the biggest it gets there)."""

    day: date
    turn: int
    size: float
    x: float | None = None
    y: float | None = None
    nx: float | None = None
    ny: float | None = None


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
    #: A repeating one's look (turn, size, and any of x, y, nx, ny) on every day
    #: without its own.
    every_look: dict[str, float] | None = None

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
#: A day's look before anyone changes it (the site's usual turn and size).
LOOK_USUAL = {"turn": 0, "size": 0.9}
#: How far Month and Week may nudge a sticker from its corner (share of its biggest there).
LOOK_NUDGE = 0.5
#: The key in ``looks`` for a repeating sticker's look on all its days.
EVERY = "every"


def _of(r: HouseholdDayStickerRecord) -> DaySticker:
    looks = tuple(
        DayLook(
            date.fromisoformat(day), int(look["turn"]), float(look["size"]),
            look.get("x"), look.get("y"), look.get("nx"), look.get("ny"),
        )
        for day, look in sorted((r.looks or {}).items())
        if day != EVERY
    )  # fmt: skip
    every = (r.looks or {}).get(EVERY)
    return DaySticker(
        r.id, r.year, r.month, r.day, r.kind, r.repeat, tuple(r.skips or ()), looks,
        dict(every) if every else None,
    )  # fmt: skip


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


def _kept(r: HouseholdDayStickerRecord) -> dict[str, JsonValue]:
    """A one-date sticker as ``put_back`` puts it on again."""

    return {
        "id": str(r.id), "year": r.year, "month": r.month, "day": r.day, "kind": r.kind,
        "looks": cast(JsonValue, dict(r.looks or {})),
    }  # fmt: skip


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
            raise DayStickerError("That sticker isn't in Ours.")
        if emoji := emoji_of(kind):
            return emoji
        raise DayStickerError("Pick a sticker from Stickers or Ours.")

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

        made, _ = await self._put(
            business_id, on, kind, every_year=every_year, every_month=every_month,
            month_day=month_day, replace=False,
        )  # fmt: skip
        return made

    async def replace(
        self,
        business_id: UUID,
        on: date,
        kind: str,
        *,
        every_year: bool = False,
        every_month: bool = False,
        month_day: int | None = None,
    ) -> tuple[UUID, list[dict[str, JsonValue]]]:
        """Like ``add``, but a sticker already on one of its days comes off that
        day (a repeating one just that day); returns what came off, for
        ``put_back``."""

        return await self._put(
            business_id, on, kind, every_year=every_year, every_month=every_month,
            month_day=month_day, replace=True,
        )  # fmt: skip

    async def _put(
        self,
        business_id: UUID,
        on: date,
        kind: str,
        *,
        every_year: bool,
        every_month: bool,
        month_day: int | None,
        replace: bool,
    ) -> tuple[UUID, list[dict[str, JsonValue]]]:
        async with self._sessions() as session, session.begin():
            # One add at a time per household, so two at once can't overfill a day.
            await session.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"day-stickers:{business_id}", 0)
                    )
                )
            )
            kind = await self._kind(session, business_id, kind)
            rows = {
                r.id: r
                for r in await session.scalars(
                    select(HouseholdDayStickerRecord).where(
                        HouseholdDayStickerRecord.business_id == business_id
                    )
                )
            }
            have = [_of(r) for r in rows.values()]
            new = DaySticker(
                uuid4(),
                None if every_year and not every_month else on.year,
                on.month,
                (month_day or on.day) if every_month else on.day,
                kind,
                "month" if every_month else None,
            )
            replaced: list[dict[str, JsonValue]] = []
            for when in _meets(new, have, on):
                there = [h for h in have if h.on(when)]
                if len(there) < DAY_MAX:
                    continue
                if replace and when < on:
                    # An every-year one also meets past years; those stay as they are.
                    continue
                if not replace:
                    was = await self._name(session, business_id, there[0].kind)
                    now = await self._name(session, business_id, kind)
                    raise DayStickerError(
                        f"{day_label(when)} already has the {was} sticker. Take it down "
                        f"first, or say replace it with {now}."
                    )
                for h in there:
                    row = rows[h.id]
                    if h.repeat != "month" and h.year is not None:
                        replaced.append(_kept(row))
                        await session.delete(row)
                        have.remove(h)
                    else:
                        replaced.append({"id": str(h.id), "skipped": when.isoformat()})
                        row.skips = [*(row.skips or []), when]
                        have[have.index(h)] = _of(row)
            session.add(
                HouseholdDayStickerRecord(
                    id=new.id, business_id=business_id, year=new.year, month=new.month,
                    day=new.day, kind=kind, repeat=new.repeat, skips=[], looks={},
                    created_at=self._clock(),
                )
            )  # fmt: skip
        return new.id, replaced

    async def put_back(self, business_id: UUID, replaced: list[dict[str, JsonValue]]) -> bool:
        """Undoes what ``replace`` took off: a one-date sticker goes back on, a
        repeating one is back on the day it was taken off. One whose day has
        another sticker by now stays off (False)."""

        all_back = True
        async with self._sessions() as session, session.begin():
            await session.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"day-stickers:{business_id}", 0)
                    )
                )
            )
            have = [
                _of(r)
                for r in await session.scalars(
                    select(HouseholdDayStickerRecord).where(
                        HouseholdDayStickerRecord.business_id == business_id
                    )
                )
            ]
            for was in replaced:
                sticker_id = UUID(str(was["id"]))
                if "skipped" in was:
                    day = date.fromisoformat(str(was["skipped"]))
                elif was["year"] is not None:
                    day = date(int(str(was["year"])), int(str(was["month"])), int(str(was["day"])))
                else:
                    continue
                if sum(1 for h in have if h.id != sticker_id and h.on(day)) >= DAY_MAX:
                    all_back = False
                    continue
                row = await session.get(HouseholdDayStickerRecord, sticker_id)
                if "skipped" in was:
                    if row is not None and row.business_id == business_id:
                        row.skips = [d for d in (row.skips or []) if d != day]
                        have = [_of(row) if h.id == row.id else h for h in have]
                elif row is None:
                    row = HouseholdDayStickerRecord(
                        id=sticker_id, business_id=business_id, year=day.year,
                        month=day.month, day=day.day, kind=str(was["kind"]), repeat=None,
                        skips=[], looks=was.get("looks") or {}, created_at=self._clock(),
                    )  # fmt: skip
                    session.add(row)
                    have.append(_of(row))
        return all_back

    async def _name(self, session: AsyncSession, business_id: UUID, kind: str) -> str:
        """What a sticker is called in a reply ("tree", "Paper rose")."""

        if kind in BUILT_IN:
            return BUILT_IN[kind].lower()
        if _MINE_KIND.fullmatch(kind):
            row = await session.get(HouseholdStickerRecord, UUID(kind[len(MINE) :]))
            if row is not None and row.business_id == business_id:
                return re.sub(r"\s+sticker$", "", row.title.strip(), flags=re.I)
            return "saved"
        return kind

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

    async def take_off(
        self, business_id: UUID, on: date, kind: str | None = None
    ) -> list[tuple[str, dict[str, JsonValue]]]:
        """Takes the stickers on ``on`` off it (only ``kind``'s, when given): a
        one-date one comes off, a repeating one skips just that day. Returns each
        one's name and what ``put_back`` needs to undo it."""

        async with self._sessions() as session, session.begin():
            await session.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"day-stickers:{business_id}", 0)
                    )
                )
            )
            if kind is not None:
                kind = await self._kind(session, business_id, kind)
            off: list[tuple[str, dict[str, JsonValue]]] = []
            for row in await session.scalars(
                select(HouseholdDayStickerRecord)
                .where(HouseholdDayStickerRecord.business_id == business_id)
                .order_by(HouseholdDayStickerRecord.created_at, HouseholdDayStickerRecord.id)
                .with_for_update()
            ):
                if not _of(row).on(on) or (kind is not None and row.kind != kind):
                    continue
                name = await self._name(session, business_id, row.kind)
                if row.repeat != "month" and row.year is not None:
                    off.append((name, _kept(row)))
                    await session.delete(row)
                else:
                    off.append((name, {"id": str(row.id), "skipped": on.isoformat()}))
                    row.skips = [*(row.skips or []), on]
            return off

    async def set_look(
        self,
        business_id: UUID,
        sticker_id: UUID,
        on: date,
        *,
        turn: int | None = None,
        size: float | None = None,
        x: float | None = None,
        y: float | None = None,
        nx: float | None = None,
        ny: float | None = None,
        every: bool = False,
    ) -> bool:
        """How the sticker sits on ``on`` (turned, sized and placed, that day
        only); False if it's gone already. With ``every``, a repeating one takes
        what's given on all its days (what isn't given stays as each day has it);
        only then may ``turn`` and ``size`` be left out (a move alone)."""

        spots = [v for v in (x, y) if v is not None]
        nudges = [v for v in (nx, ny) if v is not None]
        if (
            (not every and (turn is None or size is None))
            or (turn is not None and not -LOOK_TURN <= turn <= LOOK_TURN)
            or (size is not None and not LOOK_SIZES[0] <= size <= LOOK_SIZES[1])
            or any(not 0 <= v <= 1 for v in spots)
            or any(not -LOOK_NUDGE <= v <= LOOK_NUDGE for v in nudges)
        ):
            raise DayStickerError("Turn it at most halfway round, and keep it in its space.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdDayStickerRecord, sticker_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                return False
            if not _of(row).on(on):
                raise DayStickerError(f"That sticker isn't on {day_label(on)}.")
            given: dict[str, float] = {
                k: round(v, 3)
                for k, v in (
                    ("turn", turn), ("size", size), ("x", x), ("y", y), ("nx", nx), ("ny", ny)
                )
                if v is not None
            }  # fmt: skip
            looks = dict(row.looks or {})
            if every and (row.repeat == "month" or row.year is None):
                row.looks = {k: {**v, **given} for k, v in looks.items()} | {
                    EVERY: {**looks.get(EVERY, LOOK_USUAL), **given}
                }
                return True
            # That day only: what isn't given stays as it shows there now.
            day = on.isoformat()
            row.looks = {
                **looks,
                day: {**LOOK_USUAL, **looks.get(day, looks.get(EVERY, {})), **given},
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
        mine_first = bool(re.search(r"\b(my|mine|our|ours)\b", name, re.IGNORECASE))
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
            f'I don\'t see a "{name.strip()}" sticker. Pick one from Stickers or Ours on '
            "the screen, or text it as an emoji."
        )
