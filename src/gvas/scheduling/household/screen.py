"""Counter screen settings. They change only how a screen looks and sounds:
status tags (the ring and see-through fill an all-day event puts on a
person's day), person colours, and one screen's own choices (night mode, text
size, boxes, clock, ...). Nothing here reaches accounts, keys, texts,
calendars or pairing. Every change is written to ``household_screen_changes``."""

import json
import math
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.records import SchedulingResourceRecord
from gvas.scheduling.household.records import (
    HouseholdBoardLayoutRecord,
    HouseholdMemberRecord,
    HouseholdScreenChangeRecord,
    HouseholdScreenSettingsRecord,
    HouseholdStatusTagRecord,
)
from gvas.scheduling.household.rules import VACATION, WORKING, is_work_title

#: The colours a person or a status tag may have (day-mode shades; the screen
#: has a lighter night shade for each). Each keeps text readable on its tint.
PALETTE: dict[str, str] = {
    "#d0612a": "orange", "#b8456b": "rose", "#6a4bc4": "purple", "#1d6b8f": "blue",
    "#4b5563": "slate", "#2f7d4f": "green", "#a16207": "amber", "#0f766e": "teal",
    "#7a2445": "berry", "#7a4d10": "brown",
}  # fmt: skip
#: The first tags, in the order today's rings use these colours.
_FIRST_COLORS = ("#d0612a", "#b8456b", "#6a4bc4", "#1d6b8f", "#4b5563")
MAX_TAGS = 16


class ScreenError(ValueError):
    """A settings change the screen may not make; the message says why."""


@dataclass(frozen=True, slots=True)
class StatusTag:
    id: UUID
    name: str
    trigger: str
    member_id: UUID | None
    color: str
    enabled: bool
    away: bool
    position: int

    def reads(self, title: str, member_id: UUID) -> bool:
        return (
            self.enabled
            and (self.member_id is None or self.member_id == member_id)
            and (
                title.strip().casefold().startswith(self.trigger.casefold())
                or (self.trigger.casefold() == WORKING and is_work_title(title))
            )
        )


def first_tag(tags: Sequence[StatusTag], title: str, member_id: UUID) -> StatusTag | None:
    """The outermost live tag an all-day event with ``title`` makes."""

    return next((tag for tag in tags if tag.reads(title, member_id)), None)


class Boxes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chores: bool = True
    due: bool = True
    coming: bool = True
    oma: bool = True


class ScreenValues(BaseModel):
    """One screen's own choices. Unknown keys are refused."""

    model_config = ConfigDict(extra="forbid")
    #: auto: night between ``night_from`` and ``night_to``; sunset: sunset to sunrise.
    night: Literal["auto", "sunset", "on", "off"] = "auto"
    night_from: str = Field("21:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    night_to: str = Field("06:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    #: Dimmer and warmer while it is night.
    dim: bool = True
    text: Literal["s", "m", "l"] = "m"
    boxes: Boxes = Boxes()
    view: Literal["day", "week", "month", "board"] = "day"
    week_start: Literal["sun", "mon"] = "sun"
    clock: Literal["12", "24"] = "12"
    saver: bool = False
    #: What shows once idle: the board's photos, the cork board full screen, or a view.
    idle: Literal["photos", "board", "day", "week", "month"] = "photos"
    saver_minutes: int = Field(10, ge=2, le=60)
    units: Literal["f", "c"] = "f"
    #: Empty for the household's default voice.
    voice: str = Field("", max_length=40)
    volume: int = Field(80, ge=0, le=100)


def _tag(row: HouseholdStatusTagRecord) -> StatusTag:
    return StatusTag(
        row.id, row.name, row.trigger, row.member_id, row.color, row.enabled, row.away,
        row.position,
    )  # fmt: skip


def _clean(text: str, what: str) -> str:
    text = " ".join(text.split())
    if not 1 <= len(text) <= 40:
        raise ScreenError(f"The {what} needs 1 to 40 letters.")
    return text


def _color(color: str) -> str:
    color = color.strip().lower()
    if color not in PALETTE:
        raise ScreenError("Pick one of the colours shown.")
    return color


BOARD_KEY = re.compile(r"[a-z]-[A-Za-z0-9-]{1,80}")
BOARD_ITEMS = 60
#: Stickers on the Pinboard at once.
STICKERS_MAX = 30
STICKER_KEY = re.compile(r"k-[A-Za-z0-9-]{1,40}")
#: A sticker taken down stays in Recently removed this long, to put back.
REMOVED_FOR = timedelta(days=30)
REMOVED_MAX = 60


class Sticker(BaseModel):
    """A decoration on the Pinboard: one of the screen's own drawings (by
    name) or an emoji, turned by ``turn`` degrees. Its spot is in ``boxes``."""

    model_config = ConfigDict(extra="forbid")
    #: A drawing's name, an emoji, or "mine:<id>" for one texted in.
    kind: str = Field(min_length=1, max_length=40)
    turn: float = 0.0


class RemovedSticker(BaseModel):
    """A sticker taken off the Pinboard, kept to put back where it was."""

    model_config = ConfigDict(extra="forbid")
    kind: str = Field(min_length=1, max_length=40)
    turn: float = 0.0
    box: tuple[float, float, float, float]
    at: datetime


def _still_kept(
    removed: dict[str, RemovedSticker] | None, now: datetime
) -> dict[str, RemovedSticker]:
    kept = {k: v for k, v in (removed or {}).items() if now - v.at < REMOVED_FOR}
    return dict(sorted(kept.items(), key=lambda kv: kv[1].at)[-REMOVED_MAX:])


class BoardLayout(BaseModel):
    """Cork-board spots: item key -> [left, top, width, height] as fractions
    of the board, so every screen size shows the same arrangement."""

    model_config = ConfigDict(extra="forbid")
    boxes: dict[str, tuple[float, float, float, float]] = Field(default_factory=dict)
    #: Items tapped to the front, front-most last; the rest keep their own stacking.
    #: Left out (an older screen), the saved stacking stays.
    order: list[str] | None = None
    #: Sticker key ("k-...") -> what it is. Left out (an older screen), the saved stickers stay.
    stickers: dict[str, Sticker] | None = None
    #: Stickers this screen took down. Any other saved sticker it didn't send
    #: (one texted in since it last loaded) stays. Not stored.
    gone: list[str] | None = Field(default=None, exclude=True)
    #: Recently removed: stickers taken down here in the last REMOVED_FOR, to put
    #: back. Kept by the server only; a screen's own copy is ignored.
    removed: dict[str, RemovedSticker] = Field(default_factory=dict)

    def checked(self) -> "BoardLayout":
        decorations = sum(1 for key in self.boxes if key.startswith("k-"))
        if len(self.boxes) - decorations > BOARD_ITEMS or decorations > STICKERS_MAX:
            raise ScreenError("Too many things on the board.")
        boxes: dict[str, tuple[float, float, float, float]] = {}
        for key, (left, top, width, height) in self.boxes.items():
            if not BOARD_KEY.fullmatch(key):
                raise ScreenError("That isn't something on the board.")
            if not all(map(math.isfinite, (left, top, width, height))):
                raise ScreenError("That spot isn't on the board.")
            width, height = min(max(width, 0.04), 1.0), min(max(height, 0.04), 1.0)
            boxes[key] = (
                round(min(max(left, 0.0), 1.0 - width), 4),
                round(min(max(top, 0.0), 1.0 - height), 4),
                round(width, 4),
                round(height, 4),
            )
        order = self.order
        if order is not None:
            if len(order) > BOARD_ITEMS or not all(map(BOARD_KEY.fullmatch, order)):
                raise ScreenError("That isn't something on the board.")
            order = list(dict.fromkeys(reversed(order)))[::-1]
        stickers = self.stickers
        if stickers is not None:
            if len(stickers) > STICKERS_MAX:
                raise ScreenError(f"The Pinboard holds {STICKERS_MAX} stickers at most.")
            if not all(map(STICKER_KEY.fullmatch, stickers)):
                raise ScreenError("That isn't a sticker.")
            # A sticker without a spot isn't on the board.
            stickers = {
                key: Sticker(
                    kind=st.kind.strip(),
                    turn=round(
                        max(-180.0, min(180.0, st.turn if math.isfinite(st.turn) else 0.0)), 1
                    ),
                )
                for key, st in stickers.items()
                if key in boxes and st.kind.strip()
            }
        gone = [k for k in self.gone or [] if STICKER_KEY.fullmatch(k)][: STICKERS_MAX * 2]
        return BoardLayout(boxes=boxes, order=order, stickers=stickers, gone=gone)


class HouseholdScreen:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = session_factory
        self._clock = clock

    async def _members(
        self, session: AsyncSession, business_id: UUID
    ) -> list[tuple[UUID, str, int, bool]]:
        rows = await session.execute(
            select(HouseholdMemberRecord, SchedulingResourceRecord.name)
            .join(SchedulingResourceRecord,
                  SchedulingResourceRecord.id == HouseholdMemberRecord.resource_id)
            .where(HouseholdMemberRecord.business_id == business_id,
                   SchedulingResourceRecord.active)
        )  # fmt: skip
        return [
            (member.resource_id, name, member.ring_rank, member.work_blocks)
            for member, name in rows.tuples()
        ]

    async def tags(self, business_id: UUID) -> list[StatusTag]:
        """Outer to inner. A household's first read makes today's rings into
        tags: a Vacation tag per person by ring rank, then Working for anyone
        with work blocks (away for chores)."""

        async with self._sessions() as session:
            rows = list(await session.scalars(self._tag_query(business_id)))
        if rows:
            return [_tag(row) for row in rows]
        async with self._sessions() as session, session.begin():
            # One screen at a time sets them up.
            await session.execute(
                select(func.pg_advisory_xact_lock(func.hashtext(f"tags:{business_id}")))
            )
            rows = list(await session.scalars(self._tag_query(business_id)))
            if rows:
                return [_tag(row) for row in rows]
            ranked = sorted(await self._members(session, business_id), key=lambda m: m[2])
            first = [(m[0], VACATION) for m in ranked] + [(m[0], WORKING) for m in ranked if m[3]]
            for i, (member_id, kind) in enumerate(first):
                row = HouseholdStatusTagRecord(
                    id=uuid4(), business_id=business_id,
                    name="Vacation" if kind == VACATION else "Working",
                    trigger="Vacation" if kind == VACATION else "Working",
                    member_id=member_id, color=_FIRST_COLORS[i % len(_FIRST_COLORS)],
                    enabled=True, away=kind == WORKING, position=i, updated_at=self._clock(),
                )  # fmt: skip
                session.add(row)
                rows.append(row)
            return [_tag(row) for row in rows]

    @staticmethod
    def _tag_query(business_id: UUID):  # type: ignore[no-untyped-def]
        return (
            select(HouseholdStatusTagRecord)
            .where(HouseholdStatusTagRecord.business_id == business_id)
            .order_by(HouseholdStatusTagRecord.position)
        )

    async def _check_member(
        self, session: AsyncSession, business_id: UUID, member_id: UUID | None
    ) -> str:
        if member_id is None:
            return "everyone"
        for found, name, _, _ in await self._members(session, business_id):
            if found == member_id:
                return name
        raise ScreenError("That person isn't in this household.")

    async def add_tag(
        self, business_id: UUID, *, name: str, trigger: str, member_id: UUID | None,
        color: str, away: bool, link_id: UUID, by: str, enabled: bool = True,
    ) -> StatusTag:  # fmt: skip
        tags = await self.tags(business_id)
        if len(tags) >= MAX_TAGS:
            raise ScreenError(
                f"A screen can have {MAX_TAGS} status tags; turn one off and edit it."
            )
        name, trigger, color = _clean(name, "name"), _clean(trigger, "event title"), _color(color)
        async with self._sessions() as session, session.begin():
            whose = await self._check_member(session, business_id, member_id)
            row = HouseholdStatusTagRecord(
                id=uuid4(), business_id=business_id, name=name, trigger=trigger,
                member_id=member_id, color=color, enabled=enabled, away=away,
                position=max((t.position for t in tags), default=-1) + 1,
                updated_at=self._clock(),
            )  # fmt: skip
            session.add(row)
            what = f'Added status tag "{name}" ({trigger}, {whose}, {PALETTE[color]})'
            self._log(session, business_id, link_id, by, what)
            return _tag(row)

    async def edit_tag(
        self, business_id: UUID, tag_id: UUID, *, name: str, trigger: str,
        member_id: UUID | None, color: str, enabled: bool, away: bool, link_id: UUID, by: str,
    ) -> StatusTag:  # fmt: skip
        name, trigger, color = _clean(name, "name"), _clean(trigger, "event title"), _color(color)
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdStatusTagRecord, tag_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                raise ScreenError("That status tag isn't on this screen.")
            whose = await self._check_member(session, business_id, member_id)
            before = _tag(row)
            row.name, row.trigger, row.member_id = name, trigger, member_id
            row.color, row.enabled, row.away = color, enabled, away
            row.updated_at = self._clock()
            after = _tag(row)
            if after != before:
                state = ("on" if enabled else "off") + (", away for chores" if away else "")
                what = (f'Status tag "{before.name}" is now "{name}" '
                        f"({trigger}, {whose}, {PALETTE[color]}, {state})")  # fmt: skip
                self._log(session, business_id, link_id, by, what)
            return after

    async def delete_tag(self, business_id: UUID, tag_id: UUID, *, link_id: UUID, by: str) -> None:
        """Deletes a status tag rule. No calendar event changes; days that
        matched it just lose its ring."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdStatusTagRecord, tag_id, with_for_update=True)
            if row is None or row.business_id != business_id:
                raise ScreenError("That status tag isn't on this screen.")
            name = row.name
            await session.delete(row)
            self._log(session, business_id, link_id, by, f'Status tag "{name}" was deleted')

    async def set_color(
        self, business_id: UUID, member_id: UUID, color: str, *, link_id: UUID, by: str
    ) -> str:
        """A person's colour tag, for every screen. Returns the person's name."""

        color = _color(color)
        async with self._sessions() as session, session.begin():
            member = await session.scalar(
                select(HouseholdMemberRecord).where(
                    HouseholdMemberRecord.business_id == business_id,
                    HouseholdMemberRecord.resource_id == member_id,
                )
            )
            resource = await session.get(SchedulingResourceRecord, member_id) if member else None
            if resource is None or resource.business_id != business_id:
                raise ScreenError("That person isn't in this household.")
            if resource.color != color:
                resource.color = color
                self._log(session, business_id, link_id, by,
                          f"{resource.name}'s colour is now {PALETTE[color]}")  # fmt: skip
            return resource.name

    async def values(self, link_id: UUID) -> ScreenValues:
        async with self._sessions() as session:
            row = await session.get(HouseholdScreenSettingsRecord, link_id)
        if row is None:
            return ScreenValues()
        try:
            return ScreenValues.model_validate(json.loads(row.values))
        except (ValueError, ValidationError):
            return ScreenValues()

    async def save_values(
        self, business_id: UUID, link_id: UUID, values: ScreenValues, *, by: str
    ) -> ScreenValues:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdScreenSettingsRecord, link_id, with_for_update=True)
            before = ScreenValues()
            if row is not None:
                try:
                    before = ScreenValues.model_validate(json.loads(row.values))
                except (ValueError, ValidationError):
                    pass
            else:
                row = HouseholdScreenSettingsRecord(
                    link_id=link_id, business_id=business_id, values="{}", updated_at=self._clock()
                )
                session.add(row)
            old, new = before.model_dump(), values.model_dump()
            changed = [f"{key} {old[key]} → {new[key]}" for key in new if old[key] != new[key]]
            row.values = values.model_dump_json()
            row.updated_at = self._clock()
            if changed:
                self._log(session, business_id, link_id, by, "Settings: " + "; ".join(changed))
            return values

    async def layout(self, business_id: UUID) -> BoardLayout:
        async with self._sessions() as session:
            row = await session.get(HouseholdBoardLayoutRecord, business_id)
        if row is None:
            return BoardLayout(order=[], stickers={})
        try:
            layout = BoardLayout.model_validate(json.loads(row.boxes))
        except (ValueError, ValidationError):
            return BoardLayout(order=[], stickers={})
        return layout.model_copy(
            update={
                "order": layout.order or [],
                "stickers": layout.stickers or {},
                "removed": _still_kept(layout.removed, self._clock()),
            }
        )

    async def save_layout(self, business_id: UUID, layout: BoardLayout) -> BoardLayout:
        """Replaces the whole arrangement; a key left out goes back to its
        automatic spot."""
        layout = layout.checked()
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdBoardLayoutRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdBoardLayoutRecord(
                    business_id=business_id, boxes="{}", updated_at=self._clock()
                )
                session.add(row)
            try:
                stored = BoardLayout.model_validate(json.loads(row.boxes))
            except (ValueError, ValidationError):
                stored = BoardLayout()
            if layout.order is None:
                layout = layout.model_copy(update={"order": stored.order or []})
            removed = _still_kept(stored.removed, self._clock())
            if layout.stickers is not None:
                gone = set(layout.gone or [])
                for k in gone:
                    st = (stored.stickers or {}).get(k)
                    if st is not None and k not in layout.stickers and k in stored.boxes:
                        removed[k] = RemovedSticker(
                            kind=st.kind, turn=st.turn, box=stored.boxes[k], at=self._clock()
                        )
                removed = _still_kept(removed, self._clock())
                newer = {
                    k: v
                    for k, v in (stored.stickers or {}).items()
                    if k not in layout.stickers and k not in gone and k in stored.boxes
                }
                room = max(0, STICKERS_MAX - len(layout.stickers))
                newer = dict(list(newer.items())[:room])
                layout = layout.model_copy(
                    update={
                        "stickers": {**layout.stickers, **newer},
                        "boxes": {**layout.boxes, **{k: stored.boxes[k] for k in newer}},
                    }
                )
            else:
                # A screen that doesn't know stickers yet leaves them, spots and all.
                kept = stored.stickers or {}
                layout = layout.model_copy(
                    update={
                        "stickers": kept,
                        "boxes": {
                            **layout.boxes,
                            **{k: stored.boxes[k] for k in kept if k in stored.boxes},
                        },
                    }
                )
            layout = layout.model_copy(update={"gone": None, "removed": removed})
            row.boxes = layout.model_dump_json()
            row.updated_at = self._clock()
        return layout

    async def add_sticker(self, business_id: UUID, kind: str) -> str:
        """Puts a sticker (a drawing's name or an emoji) somewhere on the Pinboard; its key."""

        kind = kind.strip()[:40]
        if not kind:
            raise ScreenError("Say which sticker.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdBoardLayoutRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdBoardLayoutRecord(
                    business_id=business_id, boxes="{}", updated_at=self._clock()
                )
                session.add(row)
            try:
                layout = BoardLayout.model_validate(json.loads(row.boxes))
            except (ValueError, ValidationError):
                layout = BoardLayout()
            stickers = dict(layout.stickers or {})
            if len(stickers) >= STICKERS_MAX:
                raise ScreenError(
                    f"The Pinboard has {STICKERS_MAX} stickers already; take one down first."
                )
            key = f"k-{uuid4().hex[:12]}"
            spot = random.Random(key)  # noqa: S311 - where a sticker lands, not a secret
            stickers[key] = Sticker(kind=kind, turn=round(spot.uniform(-14, 14), 1))
            box = (
                round(spot.uniform(0.04, 0.84), 4),
                round(spot.uniform(0.04, 0.8), 4),
                0.09,
                0.14,
            )
            layout = layout.model_copy(
                update={"boxes": {**layout.boxes, key: box}, "stickers": stickers}
            )
            row.boxes = layout.model_dump_json()
            row.updated_at = self._clock()
        return key

    async def remove_sticker(self, business_id: UUID, key: str, *, keep: bool = False) -> bool:
        """Takes one sticker off the Pinboard; False if it's gone already. With
        ``keep`` (a take-down on the screen) it goes to Recently removed; without
        (an undo of putting it up) it's just gone."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdBoardLayoutRecord, business_id, with_for_update=True)
            if row is None:
                return False
            try:
                layout = BoardLayout.model_validate(json.loads(row.boxes))
            except (ValueError, ValidationError):
                return False
            stickers = dict(layout.stickers or {})
            st = stickers.pop(key, None)
            if st is None:
                return False
            removed = _still_kept(layout.removed, self._clock())
            if keep and key in layout.boxes:
                removed[key] = RemovedSticker(
                    kind=st.kind, turn=st.turn, box=layout.boxes[key], at=self._clock()
                )
            boxes = {k: v for k, v in layout.boxes.items() if k != key}
            row.boxes = layout.model_copy(
                update={
                    "boxes": boxes,
                    "stickers": stickers,
                    "removed": _still_kept(removed, self._clock()),
                }
            ).model_dump_json()
            row.updated_at = self._clock()
        return True

    async def put_back_sticker(self, business_id: UUID, key: str) -> bool:
        """A sticker from Recently removed goes back where it was; False if it
        isn't there (put back already, or emptied)."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdBoardLayoutRecord, business_id, with_for_update=True)
            if row is None:
                return False
            try:
                layout = BoardLayout.model_validate(json.loads(row.boxes))
            except (ValueError, ValidationError):
                return False
            removed = _still_kept(layout.removed, self._clock())
            back = removed.pop(key, None)
            if back is None:
                return False
            stickers = dict(layout.stickers or {})
            if len(stickers) >= STICKERS_MAX:
                raise ScreenError(
                    f"The Pinboard has {STICKERS_MAX} stickers already; take one down first."
                )
            stickers[key] = Sticker(kind=back.kind, turn=back.turn)
            row.boxes = layout.model_copy(
                update={
                    "boxes": {**layout.boxes, key: back.box},
                    "stickers": stickers,
                    "removed": removed,
                }
            ).model_dump_json()
            row.updated_at = self._clock()
        return True

    async def empty_removed(self, business_id: UUID) -> int:
        """Empties the stickers out of Recently removed for good; how many."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdBoardLayoutRecord, business_id, with_for_update=True)
            if row is None:
                return 0
            try:
                layout = BoardLayout.model_validate(json.loads(row.boxes))
            except (ValueError, ValidationError):
                return 0
            count = len(_still_kept(layout.removed, self._clock()))
            row.boxes = layout.model_copy(update={"removed": {}}).model_dump_json()
            row.updated_at = self._clock()
        return count

    async def changes(self, business_id: UUID, limit: int = 50) -> list[tuple[datetime, str, str]]:
        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdScreenChangeRecord)
                .where(HouseholdScreenChangeRecord.business_id == business_id)
                .order_by(HouseholdScreenChangeRecord.at.desc())
                .limit(limit)
            )
            return [(row.at, row.by, row.what) for row in rows]

    def _log(
        self, session: AsyncSession, business_id: UUID, link_id: UUID, by: str, what: str
    ) -> None:
        session.add(
            HouseholdScreenChangeRecord(
                id=uuid4(), business_id=business_id, link_id=link_id, by=by[:80],
                what=what[:240], at=self._clock(),
            )
        )  # fmt: skip
