"""Pictures texted to the household number, pinned on the cork board.

Only the household's authorized phone can send them. The board shows at most
BOARD_CARDS; when one more arrives the oldest unpinned card slides to the
shelf (nothing is deleted). At most MAX_PINS cards are pinned; a pinned card
never goes to the shelf. An invitation moves to the shelf the day after its
event. An invitation with an upcoming date first waits off the board and off
the calendar while Oma asks Cam: Pinboard and calendar, just calendar, or
just Pinboard; unanswered, she asks once more the next morning, then leaves
it. Move to shelf and Put on board move a card by hand; one put on board
counts as the newest, and stays even after its event. A card is deleted only
by text or a tap on the screen, and can be brought back for UNDO_FOR (the
screen's Recently removed); after that the original and the cleaned copies
are deleted from storage.
"""

import hashlib
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import (
    HouseholdPictureRecord,
    HouseholdSettingsRecord,
    HouseholdStickerRecord,
)
from gvas.scheduling.household.reminders import HouseholdReminders, ReminderError, fold_name
from gvas.scheduling.household.screen import HouseholdScreen, ScreenError
from gvas.scheduling.household.words import Words

JsonLike = str | bool | None

BOARD_CARDS = 10
MAX_PINS = 4
UNDO_FOR = timedelta(days=30)
# A picture no text ever used (a redelivered MMS, a read that failed).
NEW_KEPT_FOR = timedelta(days=7)
MAX_BYTES = 5_000_000
KINDS = ("photo", "invite", "mail", "doc")
NO_LIFT_TIP = (
    "I couldn't lift the background off that picture. A sticker needs its subject on one "
    "plain colour, or see-through; on the iPhone, touch and hold the subject, then Copy or "
    "Share it."
)
NO_LIFT = NO_LIFT_TIP.replace(" picture.", " picture, so I didn't put it up.", 1)
IMAGE_NAMES = ("original", "small", "large")
#: Stickers kept in the tray's Ours tab (the board itself holds 30 of any kind).
MINE_MAX = 500
#: Ours' starting tabs; the household can rename, add and drop its own (Other stays).
CATEGORIES = ("Family", "Biscuit and pets", "Food", "Holidays", "Places", "Funny", "Other")
OTHER = "Other"
CATEGORIES_MAX = 20
CATEGORY_LONGEST = 30
#: A first guess from a sticker's name when the reader gave none (the
#: household's own words in place of the examples).
_GUESS = (
    ("Biscuit and pets", ("Biscuit", "dog", "puppy", "pup", "cat", "kitten", "pet", "paw")),
    ("Holidays", ("christmas", "xmas", "santa", "halloween", "pumpkin", "thanksgiving",
                  "easter", "hanukkah", "valentine", "tree", "ornament", "reindeer")),
    ("Food", ("cake", "pizza", "cookie", "taco", "burger", "coffee", "pie", "donut", "food")),
    ("Places", ("beach", "park", "lake", "mountain", "trip", "city", "bridge", "house")),
)  # fmt: skip
MINE_KIND = "mine:"
# "sticker" in the text: a cut-out whose see-through part the phone sent as a plain colour.
STICKER_WORD = re.compile(r"\bstickers?\b", re.IGNORECASE)
#: "That's a sticker" this soon after a picture means that picture.
STICKER_AFTER = timedelta(minutes=10)
#: With none that recent, "that's a sticker" means the newest picture from this long.
STICKER_EARLIER = timedelta(days=1)
PICTURE_PREFIX = "[picture:"
FILLER = {"the", "a", "my", "that", "this", "card", "picture", "down", "take"}
# "this is the back of the party flyer" with a picture puts it on that card's back.
BACK_OF = re.compile(r"\bback (?:side )?of (.+)", re.IGNORECASE)
SIDES = re.compile(r"\b(front|back|both sides|two sides)\b", re.IGNORECASE)
# A lone picture this soon after an invitation: Oma asks if it's the back.
PAIR_WINDOW = timedelta(minutes=5)
# Words that say what a card is, not which one.
VAGUE = {"flyer", "invitation", "invite", "party", "card", "picture", "photo", "letter", "of"}
#: An invitation with a date waits off the board and off the calendar until Cam says.
ASK = "Pinboard and calendar, just calendar, or just Pinboard?"
#: How long after the question (or the one re-ask) a short answer still means it.
ASK_FOR = timedelta(hours=36)
CHOICES = ("both", "calendar", "board", "neither")
_CHOICE_WORDS = {
    "both", "pinboard", "board", "pin", "calendar", "cal", "neither", "nothing", "skip",
    "put", "it", "them", "that", "on", "in", "the", "just", "only", "and", "please",
    "thanks", "thank", "you", "to", "add", "a", "ok", "okay", "oma", "hey",
}  # fmt: skip


class PictureError(Exception):
    """Plain words for the owner or the screen."""


class NoRecentPictureError(PictureError):
    """No picture was texted in the last few minutes."""


@dataclass(frozen=True)
class Box:
    """Part of a page to cover, as fractions of the width and height."""

    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class PictureEvent:
    day: date
    start: time | None = None
    end: time | None = None
    place: str = ""
    rsvp: date | None = None
    notes: str = ""


@dataclass(frozen=True)
class PictureReading:
    kind: str
    title: str
    about: str = ""
    event: PictureEvent | None = None
    cover: tuple[Box, ...] = ()
    # Mail or a document the reader couldn't clean with confidence: the board
    # shows a text-only card with ``summary`` instead of the picture.
    unsure: bool = False
    summary: str = ""
    # The card or paper's edges when it's held or lying on something.
    crop: Box | None = None
    # Its best-fitting Ours tab, for a cut-out (a sticker); "" otherwise.
    category: str = ""


@dataclass(frozen=True)
class CutOut:
    """A sticker: the picture without its see-through background, as a PNG."""

    png: bytes
    width: int
    height: int
    #: Its look: two 64-bit difference hashes (across, down), the average
    #: colour and the shape (32 + 6 + 4 hex digits); a re-saved copy is a near match.
    digest: str


@dataclass(frozen=True)
class MySticker:
    id: UUID
    title: str
    width: int
    height: int
    category: str = OTHER


@dataclass(frozen=True)
class StuckUp:
    """What putting a texted-in sticker up did."""

    reply: str
    sticker_id: UUID | None
    #: Its key on the board; None when the board was full (or Ours, so nothing was kept).
    key: str | None
    #: It wasn't in Ours before (new, or back after a remove).
    added: bool
    #: It was in Ours already, so it wasn't put up again.
    kept_already: bool = False


@dataclass(frozen=True)
class CleanedPicture:
    small: bytes
    large: bytes
    width: int
    height: int
    paper: bool = False


class PictureStore(Protocol):
    async def put(
        self, business_id: UUID, picture_id: UUID, name: str, content: bytes, media_type: str
    ) -> None: ...

    async def get(self, business_id: UUID, picture_id: UUID, name: str) -> bytes: ...

    async def delete(self, business_id: UUID, picture_id: UUID, names: Sequence[str]) -> None: ...


class PictureReader(Protocol):
    async def read(
        self,
        image: bytes,
        media_type: str,
        *,
        caption: str,
        people: Sequence[str],
        today: date,
        categories: Sequence[str] = CATEGORIES,
        say: Callable[[str], str] | None = None,
    ) -> PictureReading: ...


class PictureCleaner(Protocol):
    def clean(self, image: bytes, cover: Sequence[Box], crop: Box | None = None) -> CleanedPicture:
        """Turns the picture upright, drops its metadata (GPS and all), covers
        ``cover`` with solid bars, crops to ``crop`` (with a little margin) and
        makes the board and enlarged copies. The original is never changed."""
        ...

    def cut_out(self, image: bytes, *, plain: bool) -> CutOut | None:
        """The picture as a sticker when it's see-through around its subject;
        with ``plain``, also when the background is one plain colour (a
        phone's cut-out that lost its transparency on the way). None otherwise."""
        ...

    def board_sticker(self, png: bytes) -> bytes:
        """A sticker's small copy for the board, its white outline and soft shadow
        already drawn on (a WebP with BOARD_STICKER_MARGIN of room on every side)."""
        ...

    def thumb_sticker(self, board: bytes) -> bytes:
        """The sticker picker's copy: the board's copy made small (a WebP)."""
        ...


@dataclass(frozen=True)
class Card:
    id: UUID
    member_id: UUID | None
    kind: str
    title: str
    note: str
    has_image: bool
    width: int
    height: int
    event_day: date | None
    pinned: bool
    on_shelf: bool
    created_at: datetime
    # The picture on the card's back (a flyer's other side), if any.
    back: UUID | None = None
    paper: bool = False


@dataclass(frozen=True)
class Processed:
    reply: str
    # A plain request for Mom Bot's usual add-an-event step.
    event_request: str | None = None
    # A plain request to put the newest card on another card's back (with YES).
    pair_request: str | None = None


def _card(row: HouseholdPictureRecord, back: UUID | None = None) -> Card:
    return Card(
        id=UUID(str(row.id)),
        member_id=UUID(str(row.member_id)) if row.member_id else None,
        kind=row.kind,
        title=row.title,
        note=row.note,
        has_image=row.has_image,
        width=row.width,
        height=row.height,
        event_day=row.event_day,
        pinned=row.pinned_at is not None,
        on_shelf=row.state == "shelf",
        created_at=row.created_at,
        back=back,
        paper=row.paper,
    )


def _crop(kind: str, reading: PictureReading) -> Box | None:
    """Only paper gets cropped, and only when its edges are clearly inside
    the picture (not almost all of it, nor a sliver)."""

    box = reading.crop
    if kind == "photo" or box is None or not 0.1 <= box.w * box.h <= 0.9:
        return None
    return box


def _say_time(at: time) -> str:
    hour = at.hour % 12 or 12
    return f"{hour}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}"


def event_request(title: str, event: PictureEvent, who: str) -> str:
    when = event.day.strftime("%a %b ") + str(event.day.day)
    if event.start:
        when += f" from {_say_time(event.start)}"
        if event.end:
            when += f" to {_say_time(event.end)}"
    else:
        when += ", all day"
    place = f", location {event.place}" if event.place else ""
    rsvp = f", RSVP by {event.rsvp.isoformat()}" if event.rsvp else ""
    notes = f", notes {event.notes}" if event.notes else ""
    return f'Add "{title}" {when}{place}{rsvp}{notes}, for {who or "family"}'


def invite_choice(text: str) -> str | None:
    """A short answer to Oma's invitation question ("both", "just calendar",
    "pinboard only", "neither"), or None for anything else."""

    words = re.findall(r"[a-z]+", text.lower().replace("pin board", "pinboard"))
    if not words or len(words) > 8 or any(w not in _CHOICE_WORDS for w in words):
        return None
    said = set(words)
    board = bool(said & {"pinboard", "board", "pin"})
    calendar = bool(said & {"calendar", "cal"})
    if "both" in said or (board and calendar):
        return "both"
    if calendar:
        return "calendar"
    if board:
        return "board"
    return "neither" if said & {"neither", "nothing", "skip"} else None


def ask_said(title: str, event: PictureEvent) -> str:
    """How the question names an invitation: "Maya's party, Sat Dec 19, 2 to 4 PM"."""

    def at(when: time) -> str:
        return _say_time(when).replace(":00 ", " ")

    said = f"{title}, {event.day.strftime('%a %b ')}{event.day.day}"
    if event.start:
        start = at(event.start)
        if event.end:
            end = at(event.end)
            # "2 to 4 PM"; "11 AM to 1 PM" keeps both halves of the day.
            if start[-2:] == end[-2:]:
                start = start[:-3]
            start += f" to {end}"
        said += f", {start}"
    return said[:200]


class HouseholdPictures:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        store: PictureStore,
        reader: PictureReader,
        cleaner: PictureCleaner,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        categories: Sequence[str] = CATEGORIES,
        words: Callable[[UUID], Awaitable[Words]] | None = None,
    ) -> None:
        self._sessions = sessions
        self._store = store
        self._reader = reader
        self._cleaner = cleaner
        self._starting_tabs = tuple(categories)
        self._words = words
        self._clock = clock
        self._reminders = HouseholdReminders(sessions, clock=clock)

    async def intake(self, business_id: UUID, images: Sequence[tuple[bytes, str]]) -> list[UUID]:
        """Keeps each picture's original as it arrived (read later)."""

        ids: list[UUID] = []
        for content, media_type in images:
            if not content or len(content) > MAX_BYTES or not media_type.startswith("image/"):
                continue
            picture_id = uuid4()
            await self._store.put(business_id, picture_id, "original", content, media_type)
            async with self._sessions() as session, session.begin():
                session.add(
                    HouseholdPictureRecord(
                        id=picture_id,
                        business_id=business_id,
                        state="new",
                        kind="photo",
                        title="",
                        note="",
                        media_type=media_type[:40],
                        has_image=False,
                        width=0,
                        height=0,
                        created_at=self._clock(),
                    )
                )
            ids.append(picture_id)
        return ids

    async def process(
        self,
        business_id: UUID,
        ids: Sequence[UUID],
        caption: str,
        *,
        added_by: UUID | None = None,
    ) -> Processed:
        """Reads new pictures, cleans them and puts them on the board; a sticker
        quietly keeps ``added_by``, the member who texted it."""

        zone = await self._reminders.zone(business_id)
        categories = await self.categories(business_id)
        today = self._clock().astimezone(zone).date()
        names = await self._reminders.names(business_id)
        pinned: list[str] = []
        backs: list[str] = []
        # Front card id -> (title, event, who) for the add-an-event offer.
        events: dict[UUID, tuple[str, PictureEvent, str]] = {}
        failed = 0
        unread = 0
        named: Card | None = None
        ask: str | None = None
        if match := BACK_OF.search(caption):
            try:
                named = await self.find(business_id, match.group(1))
            except PictureError:
                named = None
            said = {fold_name(w) for w in match.group(1).split()} - FILLER - VAGUE
            if named is not None and not any(w and w in fold_name(named.title) for w in said):
                # Only "the flyer" or "the party": Oma asks which card first.
                ask, named = (named.title or None), None
        first: tuple[UUID, str, str] | None = None
        made: list[UUID] = []
        stuck: list[str] = []
        for index, picture_id in enumerate(ids):
            async with self._sessions() as session:
                row = await session.get(HouseholdPictureRecord, picture_id)
            if (
                row is None
                or row.business_id != business_id
                or row.state != "new"
                or row.deleted_at is not None
            ):
                continue
            try:
                original = await self._store.get(business_id, picture_id, "original")
                reading = await self._read(
                    business_id,
                    original,
                    row.media_type,
                    caption=caption,
                    people=sorted(names.values()),
                    today=today,
                    categories=categories,
                )
            except PictureError:
                # Often a passing outage: keep the original (it stays unused
                # and is cleared after NEW_KEPT_FOR) and ask for it again.
                unread += 1
                continue
            kind = reading.kind if reading.kind in KINDS else "photo"
            try:
                cut = self._cleaner.cut_out(original, plain=bool(STICKER_WORD.search(caption)))
            except PictureError:
                cut = None
            if cut is None and STICKER_WORD.search(caption):
                # Asked for a sticker: never a framed photo instead. The original
                # stays (unused) for NEW_KEPT_FOR.
                stuck.append(NO_LIFT)
                continue
            if cut is not None:
                up = await self._stick_up(business_id, original, row.media_type, cut,
                                          " ".join(reading.title.split())[:120],
                                          category=reading.category, added_by=added_by)  # fmt: skip
                stuck.append(up.reply)
                if up.sticker_id is None:
                    # Ours was full: the original stays (unused) for NEW_KEPT_FOR.
                    continue
                # The picture itself never becomes a card (Ours keeps the original).
                async with self._sessions() as session, session.begin():
                    fresh_picture = await session.get(HouseholdPictureRecord, picture_id)
                    if fresh_picture is not None and fresh_picture.deleted_at is None:
                        fresh_picture.deleted_at = self._clock() - UNDO_FOR
                        fresh_picture.deleted_by = "sticker"
                continue
            member: UUID | None = None
            if reading.about:
                try:
                    member = await self._reminders.member_id(business_id, reading.about)
                except ReminderError:
                    member = None
            front: tuple[UUID, str] | None = None
            if named is not None and not backs and named.back is None:
                front = (named.id, named.title)
            elif (
                index == 1
                and len(ids) == 2
                and first is not None
                and first[1] == "invite"
                and (SIDES.search(caption) or kind == "invite")
            ):
                front = (first[0], first[2])
            if front is not None:
                try:
                    side = self._cleaner.clean(original, (), _crop(kind, reading))
                except PictureError:
                    failed += 1
                    await self._discard(picture_id)
                    continue
                await self._store.put(business_id, picture_id, "small", side.small, "image/jpeg")
                await self._store.put(business_id, picture_id, "large", side.large, "image/jpeg")
                back_event = reading.event if kind == "invite" else None
                async with self._sessions() as session, session.begin():
                    fresh = await session.get(HouseholdPictureRecord, picture_id)
                    owner = await session.get(HouseholdPictureRecord, front[0])
                    if fresh is None or fresh.deleted_at is not None or owner is None:
                        continue
                    fresh.state = "back"
                    fresh.back_of = front[0]
                    fresh.kind = kind
                    fresh.title = " ".join(reading.title.split())[:120]
                    fresh.has_image = True
                    fresh.width, fresh.height = side.width, side.height
                    dated = owner.event_day is not None
                    if back_event is not None and not dated:
                        owner.event_day = back_event.day
                # Both sides are read for the event: the back fills what the front lacks.
                if back_event is not None:
                    had = events.get(front[0])
                    if had is None and back_event.day >= today and not dated:
                        who = names.get(member, "") if member else ""
                        events[front[0]] = (front[1] or "the event", back_event, who)
                    elif had is not None and had[1].rsvp is None and back_event.rsvp:
                        events[front[0]] = (had[0], replace(had[1], rsvp=back_event.rsvp), had[2])
                backs.append(front[1] or "the card")
                continue
            cleaned: CleanedPicture | None = None
            # Nothing is ever blacked out: Cameron's rule for every picture.
            try:
                cleaned = self._cleaner.clean(original, (), _crop(kind, reading))
            except PictureError:
                failed += 1
                await self._discard(picture_id)
                continue
            await self._store.put(business_id, picture_id, "small", cleaned.small, "image/jpeg")
            await self._store.put(business_id, picture_id, "large", cleaned.large, "image/jpeg")
            title = " ".join(reading.title.split())[:120]
            event = reading.event if kind == "invite" else None
            async with self._sessions() as session, session.begin():
                fresh = await session.get(HouseholdPictureRecord, picture_id)
                if fresh is None or fresh.deleted_at is not None:
                    continue
                fresh.state = "board"
                fresh.kind = kind
                fresh.title = title
                fresh.note = " ".join(reading.summary.split())[:200] if cleaned is None else ""
                fresh.member_id = member
                fresh.has_image = cleaned is not None
                fresh.width = cleaned.width if cleaned else 0
                fresh.paper = bool(cleaned and cleaned.paper)
                fresh.height = cleaned.height if cleaned else 0
                fresh.event_day = event.day if event else None
            pinned.append(
                title or {"photo": "the photo", "invite": "the invitation"}.get(kind, "it")
            )
            made.append(picture_id)
            if first is None:
                first = (picture_id, kind, title)
            if event is not None and event.day >= today:
                who = names.get(member, "") if member else ""
                events[picture_id] = (title or "the event", event, who)
            elif cleaned is None:
                pinned[-1] += " (as a text card; I couldn't hide the private bits on the picture)"
        held = [k for k in made if k in events]
        asked = await self._hold(business_id, held, events)
        if asked:
            keep = [i for i, k in enumerate(made) if k not in held]
            pinned, made = [pinned[i] for i in keep], [made[i] for i in keep]
        # One invitation per question, newest first; the next is asked after the answer.
        question = f"{asked[-1]}. {ASK}" if asked else ""
        if len(asked) > 1:
            question += " Then I'll ask about the other " + (
                "invitation." if len(asked) == 2 else f"{len(asked) - 1} invitations."
            )
        await self._make_room(business_id)
        requests = [event_request(*events[k]) for k in events]
        if question and not pinned:
            # Nothing pinned and nothing on the calendar until Cam answers.
            reply = question
            if stuck:
                reply += " " + " ".join(stuck)
            if unread:
                count = "one picture" if unread == 1 else f"{unread} pictures"
                reply += f" I couldn't read {count} just now; please send it again in a bit."
            if failed:
                many = "one picture" if failed == 1 else f"{failed} pictures"
                reply += f" I couldn't open {many}."
            return Processed(reply)
        if stuck and not pinned and not backs:
            return Processed(" ".join(stuck))
        if backs and not pinned:
            reply = "Put that on the back of " + ", ".join(backs) + "; tap the card to flip it."
            return Processed(reply, requests[0] if requests else None)
        if not pinned:
            if unread:
                return Processed("I couldn't read that just now; please send it again in a bit.")
            return Processed("I couldn't use that picture.")
        reply = "Pinned " + ", ".join(pinned) + " on the board."
        if backs:
            reply = (
                "Pinned "
                + ", ".join(pinned)
                + " on the board, with "
                + ("its back" if len(backs) == 1 else "their backs")
                + "."
            )
        pair = ask if ask and len(made) == 1 else None
        if len(ids) == 1 and len(made) == 1 and not caption.strip():
            recent = await self._recent_front(business_id, made[0])
            if recent is not None and recent[1]:
                # Its add-an-event offer may still be waiting for YES; don't replace it.
                reply += (
                    f" If it's the back of {recent[0]}, text \"that's the back of {recent[0]}\"."
                )
            elif recent is not None:
                pair = recent[0]
        if stuck:
            reply += " " + " ".join(stuck)
        if unread:
            count = "one picture" if unread == 1 else f"{unread} pictures"
            reply += f" I couldn't read {count} just now; please send it again in a bit."
        if failed:
            reply += f" I couldn't open {'one picture' if failed == 1 else f'{failed} pictures'}."
        if question:
            reply += " " + question
            pair = None
        if pair is not None and requests:
            # The add-an-event offer goes first; pairing is a text away.
            reply += f" If it's the back of {pair}, text \"that's the back of {pair}\"."
            pair = None
        if pair is not None:
            # Oma asks before joining them (the usual YES step).
            return Processed(reply, None, f"Put the newest picture on the back of {pair}.")
        return Processed(reply, requests[0] if requests else None)

    async def _hold(
        self,
        business_id: UUID,
        ids: Sequence[UUID],
        events: dict[UUID, tuple[str, PictureEvent, str]],
    ) -> list[str]:
        """Takes invitations with an upcoming date off the board until Cam says
        where they go (``choose``); their event offers wait with them."""

        said: list[str] = []
        async with self._sessions() as session, session.begin():
            for picture_id in ids:
                row = await session.get(HouseholdPictureRecord, picture_id)
                title, event, who = events.pop(picture_id)
                if row is None or row.deleted_at is not None:
                    continue
                row.state = "ask"
                row.ask_said = ask_said(title, event)
                row.ask_event = event_request(title, event, who)
                said.append(row.ask_said)
        return said

    async def choose(
        self, business_id: UUID, choice: str
    ) -> tuple[str, tuple[str, ...], str] | None:
        """Cam's answer to the latest invitation question: the reply, for the
        calendar the add-an-event request (Oma's usual add step), and the
        question about the next invitation waiting, if any. None when no
        question is waiting."""

        if choice not in CHOICES:
            raise PictureError("Say Pinboard and calendar, just calendar, or just Pinboard.")
        now = self._clock()

        def asked(row: HouseholdPictureRecord) -> datetime:
            return row.asked_again_at or row.created_at

        async with self._sessions() as session, session.begin():
            rows = [
                row
                for row in await session.scalars(
                    select(HouseholdPictureRecord)
                    .where(
                        HouseholdPictureRecord.business_id == business_id,
                        HouseholdPictureRecord.state == "ask",
                        HouseholdPictureRecord.ask_said.is_not(None),
                        HouseholdPictureRecord.deleted_at.is_(None),
                    )
                    .order_by(HouseholdPictureRecord.created_at)
                    .with_for_update()
                )
                if now - asked(row) <= ASK_FOR
            ]
            if not rows:
                return None
            # The invitation in the latest question; the rest wait their turn.
            row = max(rows, key=lambda r: (asked(r), r.created_at))
            waiting = [other for other in rows if other is not row]
            titles = row.title or "the invitation"
            events = (row.ask_event,) if row.ask_event and choice in ("both", "calendar") else ()
            if choice == "neither":
                # Answered: never asked again, never placed.
                row.ask_said = None
                row.asked_again_at = row.asked_again_at or now
            else:
                row.state = "board" if choice in ("both", "board") else "shelf"
                row.shelved_at = now if choice == "calendar" else None
                row.ask_said = row.ask_event = None
            following = max(waiting, key=lambda r: (asked(r), r.created_at), default=None)
            then = ""
            if following is not None:
                # Asked now: its answer window starts now (and it counts as asked again).
                following.asked_again_at = now
                then = f"Next: {following.ask_said}. {ASK}"
        if choice in ("both", "board"):
            await self._make_room(business_id)
        reply = {
            "both": f"Pinned {titles} on the board.",
            "board": f"Pinned {titles} on the board; nothing goes on the calendar.",
            "calendar": f"Kept {titles} on the Shelf, off the board.",
            "neither": f"OK, {titles} stays off the board and the calendar.",
        }[choice]
        return reply, events, then

    async def _recent_front(self, business_id: UUID, newest: UUID) -> tuple[str, bool] | None:
        """The invitation pinned just before ``newest`` (within PAIR_WINDOW)
        that has no back yet: its title, and whether it has an event date."""

        async with self._sessions() as session:
            row = await session.get(HouseholdPictureRecord, newest)
            rows = await self._live(session, business_id, "board")
            taken = set(
                await session.scalars(
                    select(HouseholdPictureRecord.back_of).where(
                        HouseholdPictureRecord.business_id == business_id,
                        HouseholdPictureRecord.back_of.is_not(None),
                        HouseholdPictureRecord.deleted_at.is_(None),
                    )
                )
            )
        if row is None:
            return None
        earlier = [
            r
            for r in rows
            if r.id != newest
            and r.kind == "invite"
            and r.id not in taken
            and r.title
            and timedelta(0) <= row.created_at - r.created_at <= PAIR_WINDOW
        ]
        if not earlier:
            return None
        front = max(earlier, key=lambda r: r.created_at)
        return front.title, front.event_day is not None

    async def pair(self, business_id: UUID, front_id: UUID, back_id: UUID) -> Card:
        """Puts the card ``back_id`` on the back of ``front_id``."""

        async with self._sessions() as session, session.begin():
            front = await self._row(session, business_id, front_id)
            back = await self._row(session, business_id, back_id)
            if front.id == back.id or front.deleted_at or back.deleted_at or not back.has_image:
                raise PictureError("Those two can't go together.")
            sides = set(
                await session.scalars(
                    select(HouseholdPictureRecord.back_of).where(
                        HouseholdPictureRecord.back_of.in_([front.id, back.id]),
                        HouseholdPictureRecord.deleted_at.is_(None),
                    )
                )
            )
            if front.id in sides:
                raise PictureError(f"{front.title or 'That card'} already has a back.")
            if back.id in sides:
                raise PictureError("That card has its own back.")
            if front.event_day is None:
                # The back's date (if it had one) is the card's now.
                front.event_day = back.event_day
            back.state = "back"
            back.back_of = front.id
            back.pinned_at = None
            back.shelved_at = None
            card = _card(front, UUID(str(back.id)))
        return card

    async def newest(self, business_id: UUID, *, besides: UUID | None = None) -> Card:
        """The newest card on the board other than ``besides``."""

        async with self._sessions() as session:
            rows = await self._live(session, business_id, "board")
        rows = [r for r in rows if r.id != besides]
        if not rows:
            raise PictureError("There's no other picture to put on the back.")
        return _card(max(rows, key=lambda r: r.created_at))

    async def _discard(self, picture_id: UUID) -> None:
        """An unusable picture is removed like a deleted card (sweep purges it)."""

        async with self._sessions() as session, session.begin():
            fresh = await session.get(HouseholdPictureRecord, picture_id)
            if fresh is not None and fresh.deleted_at is None:
                fresh.deleted_at = self._clock() - UNDO_FOR
                fresh.deleted_by = "unreadable"

    async def _make_room(self, business_id: UUID) -> None:
        now = self._clock()
        async with self._sessions() as session, session.begin():
            rows = await self._live(session, business_id, "board")
            over = len(rows) - BOARD_CARDS
            for row in sorted(rows, key=lambda r: r.boarded_at or r.created_at):
                if over <= 0:
                    break
                if row.pinned_at is None:
                    row.state = "shelf"
                    row.shelved_at = now
                    over -= 1

    @staticmethod
    async def _live(
        session: AsyncSession, business_id: UUID, state: str | None = None
    ) -> list[HouseholdPictureRecord]:
        query = select(HouseholdPictureRecord).where(
            HouseholdPictureRecord.business_id == business_id,
            HouseholdPictureRecord.deleted_at.is_(None),
            HouseholdPictureRecord.state.not_in(("new", "back", "ask")),
        )
        if state:
            query = query.where(HouseholdPictureRecord.state == state)
        return list(await session.scalars(query))

    async def cards(self, business_id: UUID) -> list[Card]:
        """Board cards newest first, then the shelf newest first."""

        async with self._sessions() as session:
            rows = await self._live(session, business_id)
            sides = await session.scalars(
                select(HouseholdPictureRecord).where(
                    HouseholdPictureRecord.business_id == business_id,
                    HouseholdPictureRecord.state == "back",
                    HouseholdPictureRecord.deleted_at.is_(None),
                )
            )
            back = {UUID(str(r.back_of)): UUID(str(r.id)) for r in sides if r.back_of}
        rows.sort(key=lambda r: (r.state != "board", -r.created_at.timestamp()))
        return [_card(row, back.get(UUID(str(row.id)))) for row in rows]

    async def _row(
        self, session: AsyncSession, business_id: UUID, picture_id: UUID, *, lock: bool = False
    ) -> HouseholdPictureRecord:
        row = await session.get(HouseholdPictureRecord, picture_id, with_for_update=lock)
        if row is None or row.business_id != business_id or row.state in ("new", "back", "ask"):
            raise PictureError("That card isn't on the board.")
        return row

    @staticmethod
    async def _backs(
        session: AsyncSession, row: HouseholdPictureRecord
    ) -> list[HouseholdPictureRecord]:
        return list(
            await session.scalars(
                select(HouseholdPictureRecord).where(
                    HouseholdPictureRecord.back_of == row.id,
                    HouseholdPictureRecord.purged_at.is_(None),
                )
            )
        )

    async def pin(self, business_id: UUID, picture_id: UUID) -> Card:
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id)
            if row.deleted_at is not None:
                raise PictureError("That card isn't on the board.")
            if row.pinned_at is None:
                pins = [r for r in await self._live(session, business_id) if r.pinned_at]
                if len(pins) >= MAX_PINS:
                    raise PictureError(f"{MAX_PINS} cards are already pinned. Unpin one first.")
                row.pinned_at = self._clock()
            row.state = "board"
            row.shelved_at = None
            card = _card(row)
        await self._make_room(business_id)
        return card

    async def recrop(self, business_id: UUID, picture_id: UUID) -> Card:
        """Reads a card's original again and crops it to the card or paper
        itself, never with bars. The original is kept."""

        async with self._sessions() as session:
            row = await self._row(session, business_id, picture_id)
            if row.deleted_at is not None or not row.has_image:
                raise PictureError("That card isn't on the board.")
            media_type = row.media_type
        original = await self._store.get(business_id, picture_id, "original")
        reading = await self._read(
            business_id, original, media_type, caption="", people=(), today=self._clock().date()
        )
        crop = _crop(row.kind, reading)
        if crop is None:
            raise PictureError("I couldn't find the card's edges, so it stays as it is.")
        cleaned = self._cleaner.clean(original, (), crop)
        await self._store.put(business_id, picture_id, "small", cleaned.small, "image/jpeg")
        await self._store.put(business_id, picture_id, "large", cleaned.large, "image/jpeg")
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id)
            row.width, row.height = cleaned.width, cleaned.height
            row.paper = cleaned.paper
            return _card(row)

    async def uncover(self, business_id: UUID, picture_id: UUID) -> Card:
        """Remakes a card's pictures from the original without bars (still
        upright and without metadata). Only the display link shows them."""

        async with self._sessions() as session:
            row = await self._row(session, business_id, picture_id)
            if row.deleted_at is not None:
                raise PictureError("That card isn't on the board.")
        original = await self._store.get(business_id, picture_id, "original")
        cleaned = self._cleaner.clean(original, ())
        await self._store.put(business_id, picture_id, "small", cleaned.small, "image/jpeg")
        await self._store.put(business_id, picture_id, "large", cleaned.large, "image/jpeg")
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id)
            row.has_image = True
            row.width, row.height = cleaned.width, cleaned.height
            row.paper = cleaned.paper
            row.note = ""
            return _card(row)

    async def shelve(self, business_id: UUID, picture_id: UUID) -> Card:
        """Move to shelf: off the board into storage (a pin comes off with it)."""

        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id, lock=True)
            if row.deleted_at is not None:
                raise PictureError("That card isn't on the board.")
            if row.state != "shelf":
                row.state = "shelf"
                row.shelved_at = self._clock()
            row.pinned_at = None
            return _card(row)

    async def to_board(self, business_id: UUID, picture_id: UUID) -> Card:
        """Put on board: back from the shelf as the newest card (the oldest
        unpinned one makes room), and kept there even after its event."""

        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id, lock=True)
            if row.deleted_at is not None:
                raise PictureError("That card isn't on the shelf.")
            if row.state == "shelf":
                row.state = "board"
                row.shelved_at = None
                row.boarded_at = self._clock()
            card = _card(row)
        await self._make_room(business_id)
        return card

    async def unpin(self, business_id: UUID, picture_id: UUID) -> Card:
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id)
            row.pinned_at = None
            card = _card(row)
        await self._make_room(business_id)
        return card

    async def delete(self, business_id: UUID, picture_id: UUID, *, by: str) -> Card:
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id)
            if row.deleted_at is None:
                row.deleted_at = self._clock()
                row.deleted_by = by[:80]
                # The back goes (and comes back) with its card.
                for side in await self._backs(session, row):
                    if side.deleted_at is None:
                        side.deleted_at, side.deleted_by = row.deleted_at, row.deleted_by
            return _card(row)

    async def undelete(self, business_id: UUID, picture_id: UUID) -> Card:
        async with self._sessions() as session, session.begin():
            # Locked, so an Empty at the same moment either sees it back or wins.
            row = await self._row(session, business_id, picture_id, lock=True)
            if row.deleted_at is None:
                return _card(row)
            if row.purged_at is not None or self._clock() - row.deleted_at >= UNDO_FOR:
                raise PictureError("It's been more than 30 days; that card is gone.")
            for side in await self._backs(session, row):
                if side.deleted_at == row.deleted_at:
                    side.deleted_at, side.deleted_by = None, None
            row.deleted_at = None
            row.deleted_by = None
            if row.pinned_at is not None:
                pins = [r for r in await self._live(session, business_id) if r.pinned_at]
                if len([r for r in pins if r.id != row.id]) >= MAX_PINS:
                    row.pinned_at = None
            card = _card(row)
        await self._make_room(business_id)
        return card

    async def _removed_rows(
        self, session: AsyncSession, business_id: UUID, *, lock: bool = False
    ) -> list[HouseholdPictureRecord]:
        now = self._clock()
        query = select(HouseholdPictureRecord).where(
            HouseholdPictureRecord.business_id == business_id,
            HouseholdPictureRecord.state.in_(("board", "shelf")),
            HouseholdPictureRecord.deleted_at.is_not(None),
            HouseholdPictureRecord.purged_at.is_(None),
        )
        rows = await session.scalars(query.with_for_update() if lock else query)
        # One made into a sticker is up as the sticker, not removed.
        return [
            r
            for r in rows
            if r.deleted_by != "sticker" and r.deleted_at and now - r.deleted_at < UNDO_FOR
        ]

    async def removed(self, business_id: UUID) -> list[tuple[Card, datetime]]:
        """Recently removed cards, newest first, with when each came down."""

        async with self._sessions() as session:
            rows = await self._removed_rows(session, business_id)
        rows.sort(key=lambda r: r.deleted_at or r.created_at, reverse=True)
        return [(_card(r), r.deleted_at) for r in rows if r.deleted_at]

    async def empty_removed(self, business_id: UUID) -> int:
        """Recently removed emptied: those cards are deleted for good on the
        next sweep and can't be put back. How many."""

        async with self._sessions() as session, session.begin():
            rows = await self._removed_rows(session, business_id, lock=True)
            gone = self._clock() - UNDO_FOR
            for row in rows:
                for side in await self._backs(session, row):
                    if side.deleted_at == row.deleted_at:
                        side.deleted_at = gone
                row.deleted_at = gone
        return len(rows)

    async def find(
        self,
        business_id: UUID,
        words: str,
        *,
        deleted: bool = False,
        besides: UUID | None = None,
    ) -> Card:
        """The card a text means ("the dentist letter"), newest first."""

        wanted = [fold_name(w) for w in words.split() if fold_name(w)]
        wanted = [
            w for w in wanted if w not in {"the", "a", "my", "that", "this", "card", "picture"}
        ]
        async with self._sessions() as session:
            query = select(HouseholdPictureRecord).where(
                HouseholdPictureRecord.business_id == business_id,
                HouseholdPictureRecord.state.not_in(("new", "back", "ask")),
                HouseholdPictureRecord.purged_at.is_(None),
            )
            rows = list(await session.scalars(query))
        # A picture turned into a sticker isn't in Recently removed, so it isn't put back by text.
        rows = [
            r
            for r in rows
            if (r.deleted_at is not None) == deleted
            and r.id != besides
            and not (deleted and r.deleted_by == "sticker")
        ]
        # Taken down: the latest taken down first (kept 30 days, so "put it back" means
        # the one just removed, not an older upload removed weeks ago).
        rows.sort(key=lambda r: (deleted and r.deleted_at) or r.created_at, reverse=True)

        def score(row: HouseholdPictureRecord) -> int:
            text = fold_name(f"{row.title} {row.kind} {row.note}")
            kind_words = {"letter": "mail", "invitation": "invite", "invite": "invite",
                          "flyer": "invite", "photo": "photo", "mail": "mail"}  # fmt: skip
            return sum(1 for w in wanted if w in text or kind_words.get(w) == row.kind)

        best = max(rows, key=score, default=None)
        if best is None or (wanted and score(best) == 0):
            raise PictureError("I can't find that card on the board.")
        async with self._sessions() as session:
            back = await session.scalar(
                select(HouseholdPictureRecord.id).where(
                    HouseholdPictureRecord.back_of == best.id,
                    HouseholdPictureRecord.purged_at.is_(None),
                )
            )
        return _card(best, UUID(str(back)) if back else None)

    async def _stick_up(
        self,
        business_id: UUID,
        original: bytes,
        media_type: str,
        cut: CutOut,
        title: str,
        *,
        category: str = "",
        added_by: UUID | None = None,
    ) -> StuckUp:
        """Keeps a texted-in sticker in Ours (once, however often it's sent),
        in ``category`` (its best guess when that isn't one of Ours' tabs),
        and puts it up on the board."""

        name = title or "sticker"
        if "sticker" not in name.lower():
            name += " sticker"
        now = self._clock()
        async with self._sessions() as session:
            rows = list(
                await session.scalars(
                    select(HouseholdStickerRecord).where(
                        HouseholdStickerRecord.business_id == business_id
                    )
                )
            )
        rows = await self._exact_digests(business_id, rows)
        kept = next((r for r in rows if r.digest == cut.digest), None)
        mine = sum(r.removed_at is None for r in rows)
        again = kept is not None and kept.removed_at is None
        if kept is not None and kept.title:
            name = kept.title
        categories = await self.categories(business_id)
        tab = (
            kept.category
            if kept is not None and kept.category in categories
            else _fit(category, categories)
            or guess_category(name, categories, await self._say(business_id))
        )
        # Oma says where it went, so a wrong guess is one text to fix.
        kept_in = f"Saved it in Ours, kept in {tab}; text me to change it."
        if again and kept is not None:
            # Only a tap in Ours (or asking) puts a sticker up again; one taken down stays down.
            return StuckUp(
                f"The {name} is already in Ours, so I didn't put up another. "
                "Tap it in Stickers, then Ours, to put it up.",
                UUID(str(kept.id)),
                None,
                False,
                kept_already=True,
            )
        if not again and mine >= MINE_MAX:
            return StuckUp(
                f"Ours already holds {MINE_MAX} stickers, so I didn't keep the {name}; "
                "remove one in the sticker tray first.",
                None,
                None,
                False,
            )
        if kept is None:
            sticker_id = uuid4()
            await self._store.put(business_id, sticker_id, "original", original, media_type)
            await self._store.put(business_id, sticker_id, "sticker", cut.png, "image/png")
            async with self._sessions() as session, session.begin():
                session.add(
                    HouseholdStickerRecord(
                        id=sticker_id,
                        business_id=business_id,
                        digest=cut.digest,
                        title=name[:120],
                        category=tab,
                        added_by=added_by,
                        width=cut.width,
                        height=cut.height,
                        created_at=now,
                    )
                )
        else:
            sticker_id = UUID(str(kept.id))
            if kept.removed_at is not None:
                async with self._sessions() as session, session.begin():
                    fresh = await session.get(HouseholdStickerRecord, sticker_id)
                    if fresh is not None:
                        fresh.removed_at = None
                        fresh.category = tab
        try:
            key = await HouseholdScreen(self._sessions, clock=self._clock).add_sticker(
                business_id, MINE_KIND + sticker_id.hex
            )
        except ScreenError as error:
            return StuckUp(f"{error} {kept_in}", sticker_id, None, True)
        return StuckUp(f"Put the {name} up on the board. {kept_in}", sticker_id, key, True)

    async def _exact_digests(
        self, business_id: UUID, rows: list[HouseholdStickerRecord]
    ) -> list[HouseholdStickerRecord]:
        """Ours stickers kept before exact digests get theirs, from the kept original
        (one that can't be lifted again, or a copy of another, gets a digest of its own)."""

        old = [r for r in rows if len(r.digest) != 64]
        if not old:
            return rows
        taken = {r.digest for r in rows if len(r.digest) == 64}
        async with self._sessions() as session, session.begin():
            for row in sorted(old, key=lambda r: r.created_at):
                digest = None
                try:
                    original = await self._store.get(business_id, UUID(str(row.id)), "original")
                    cut = self._cleaner.cut_out(original, plain=True)
                    digest = cut.digest if cut else None
                except PictureError:
                    pass
                if digest is None or digest in taken:
                    digest = hashlib.sha256(b"own:" + UUID(str(row.id)).bytes).hexdigest()
                taken.add(digest)
                fresh = await session.get(HouseholdStickerRecord, row.id)
                if fresh is not None:
                    fresh.digest = digest
                row.digest = digest
        return rows

    async def sticker_candidate(self, business_id: UUID, words: str = "") -> Card:
        """The picture a "that's a sticker" text means: the card its words
        name, or else the picture texted in the last STICKER_AFTER."""

        if words.strip():
            return await self.find(business_id, words)
        async with self._sessions() as session:
            row = await session.scalar(
                select(HouseholdPictureRecord)
                .where(
                    HouseholdPictureRecord.business_id == business_id,
                    HouseholdPictureRecord.created_at >= self._clock() - STICKER_AFTER,
                    HouseholdPictureRecord.state != "back",
                )
                .order_by(HouseholdPictureRecord.created_at.desc())
                .limit(1)
            )
        if row is None:
            raise NoRecentPictureError(
                "I don't see a picture from the last few minutes. "
                "Text it again with the word sticker."
            )
        if row.deleted_by == "sticker":
            raise PictureError("That picture is a sticker already.")
        if row.state not in ("board", "shelf") or row.purged_at is not None:
            raise PictureError("I couldn't use that picture. Text it again with the word sticker.")
        return _card(row)

    async def earlier_sticker_candidate(self, business_id: UUID) -> Card:
        """With no picture in the last few minutes: the newest picture from the
        last STICKER_EARLIER still up or on the shelf that isn't a sticker yet."""

        async with self._sessions() as session:
            row = await session.scalar(
                select(HouseholdPictureRecord)
                .where(
                    HouseholdPictureRecord.business_id == business_id,
                    HouseholdPictureRecord.created_at >= self._clock() - STICKER_EARLIER,
                    HouseholdPictureRecord.state.in_(("board", "shelf")),
                    HouseholdPictureRecord.deleted_at.is_(None),
                    HouseholdPictureRecord.purged_at.is_(None),
                )
                .order_by(HouseholdPictureRecord.created_at.desc())
                .limit(1)
            )
        if row is None:
            raise PictureError(
                "Which picture? Say a word from it, like the owl picture, "
                "or text it again with the word sticker."
            )
        return _card(row)

    async def make_sticker(
        self, business_id: UUID, picture_id: UUID
    ) -> tuple[str, dict[str, JsonLike]]:
        """Turns a pinned picture into a sticker: the cut-out goes up and into
        Ours, and the framed photo comes down. What Oma says, and what undo needs."""

        async with self._sessions() as session:
            row = await session.get(HouseholdPictureRecord, picture_id)
        if (
            row is None
            or row.business_id != business_id
            or row.purged_at is not None
            or row.state not in ("board", "shelf")
        ):
            raise PictureError("I can't find that picture any more.")
        if row.deleted_by == "sticker":
            raise PictureError("That picture is a sticker already.")
        async with self._sessions() as session:
            if await self._backs(session, row):
                raise PictureError("That card has a back, so it stays a card.")
        original = await self._store.get(business_id, picture_id, "original")
        try:
            cut = self._cleaner.cut_out(original, plain=True)
        except PictureError:
            cut = None
        if cut is None:
            raise PictureError(NO_LIFT_TIP)
        up = await self._stick_up(
            business_id, original, row.media_type, cut, row.title, added_by=row.member_id
        )
        if up.sticker_id is None or up.kept_already:
            raise PictureError(up.reply)
        made: dict[str, JsonLike] = {
            "picture": str(picture_id),
            "sticker": str(up.sticker_id),
            "key": up.key,
            "added": up.added,
            "down_at": row.deleted_at.isoformat() if row.deleted_at else None,
            "down_by": row.deleted_by,
        }
        if up.key is None:
            # The board is full: the photo stays up until a sticker comes down.
            return f"{up.reply} The photo stays up for now.", made
        async with self._sessions() as session, session.begin():
            fresh = await session.get(HouseholdPictureRecord, picture_id)
            if fresh is not None:
                fresh.deleted_at = fresh.deleted_at or self._clock()
                fresh.deleted_by = "sticker"
        was_up = row.deleted_at is None
        return (f"Took down the framed photo. {up.reply}" if was_up else up.reply), made

    async def unmake_sticker(self, business_id: UUID, made: dict[str, JsonLike]) -> str:
        """Undoes make_sticker: the sticker comes down (and out of Ours if it
        was added), and the framed photo goes back as it was."""

        if isinstance(key := made.get("key"), str):
            await HouseholdScreen(self._sessions, clock=self._clock).remove_sticker(
                business_id, key
            )
        if made.get("added"):
            async with self._sessions() as session, session.begin():
                sticker = await session.get(HouseholdStickerRecord, UUID(str(made["sticker"])))
                if sticker is not None and sticker.removed_at is None:
                    sticker.removed_at = self._clock()
        back = False
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdPictureRecord, UUID(str(made["picture"])))
            if row is not None and row.purged_at is None and row.deleted_by == "sticker":
                down_at = made.get("down_at")
                row.deleted_at = (
                    datetime.fromisoformat(down_at) if isinstance(down_at, str) else None
                )
                row.deleted_by = str(made["down_by"]) if made.get("down_by") else None
                back = row.deleted_at is None
        if back:
            await self._make_room(business_id)
            return "Took the sticker down and put the photo back up."
        return "Took the sticker down."

    async def my_stickers(self, business_id: UUID) -> list[MySticker]:
        """The stickers in Ours, newest first."""

        async with self._sessions() as session:
            rows = await session.scalars(
                select(HouseholdStickerRecord)
                .where(
                    HouseholdStickerRecord.business_id == business_id,
                    HouseholdStickerRecord.removed_at.is_(None),
                )
                .order_by(HouseholdStickerRecord.created_at.desc())
            )
            listed = list(rows)
        categories = await self.categories(business_id)
        return [
            MySticker(
                UUID(str(r.id)),
                r.title,
                r.width,
                r.height,
                r.category if r.category in categories else OTHER,
            )
            for r in listed
        ]

    async def categories(self, business_id: UUID) -> list[str]:
        """Ours' tabs in order; Other is always there, last unless moved."""

        async with self._sessions() as session:
            row = await session.get(HouseholdSettingsRecord, business_id)
        saved = [c for c in (row.sticker_categories or []) if isinstance(c, str)] if row else []
        say = await self._say(business_id)
        listed = saved or [say(tab) for tab in self._starting_tabs]
        return listed if OTHER in listed else [*listed, OTHER]

    async def _say(self, business_id: UUID) -> Callable[[str], str]:
        """Oma's fixed words as the household's own."""

        return str if self._words is None else (await self._words(business_id)).fixed

    async def _read(
        self, business_id: UUID, image: bytes, media_type: str, **reading: Any
    ) -> PictureReading:
        if self._words is not None:
            say = reading["say"] = await self._say(business_id)
            reading.setdefault("categories", [say(tab) for tab in CATEGORIES])
        return await self._reader.read(image, media_type, **reading)

    async def _save_categories(self, business_id: UUID, listed: Sequence[str]) -> None:
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                row = HouseholdSettingsRecord(business_id=business_id, place="")
                session.add(row)
            row.sticker_categories = list(listed)
            row.updated_at = self._clock()

    async def find_sticker(self, business_id: UUID, words: str) -> MySticker:
        """The Ours sticker ``words`` names; none named means the newest one."""

        kept = await self.my_stickers(business_id)
        if not kept:
            raise PictureError("Ours has no stickers yet.")
        said = [w for w in _words(words) if w not in FILLER and w != "sticker"]
        if not said or said in (["last"], ["that"], ["it"], ["new"], ["newest"]):
            return kept[0]
        best = [s for s in kept if all(w in fold_name(s.title) for w in said)]
        if not best:
            raise PictureError(f'I don\'t see a "{words.strip()}" sticker in Ours.')
        return best[0]

    async def set_category(self, business_id: UUID, sticker_id: UUID, category: str) -> str:
        """Moves an Ours sticker to ``category`` (a new name adds that tab).
        Returns the tab it was in."""

        categories = await self.categories(business_id)
        tab = _fit(category, categories) or await self.add_category(business_id, category)
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdStickerRecord, sticker_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                raise PictureError("That sticker isn't in Ours.")
            before = row.category if row.category in categories else OTHER
            row.category = tab
        return before

    async def add_category(self, business_id: UUID, name: str) -> str:
        """Adds a tab to Ours (before Other); an existing one is just returned."""

        categories = await self.categories(business_id)
        tab = category_name(name)
        if found := _fit(tab, categories):
            return found
        if len(categories) >= CATEGORIES_MAX:
            raise PictureError(f"Ours holds {CATEGORIES_MAX} categories; drop one first.")
        at = categories.index(OTHER)
        await self._save_categories(business_id, [*categories[:at], tab, *categories[at:]])
        return tab

    async def rename_category(self, business_id: UUID, old: str, new: str) -> str:
        """Renames a tab, its stickers with it; renaming onto another tab merges them."""

        categories = await self.categories(business_id)
        was = _fit(old, categories)
        if was is None:
            raise PictureError(f'Ours has no "{old.strip()}" category.')
        if was == OTHER:
            raise PictureError("Other stays as it is; it holds whatever fits nowhere else.")
        tab = _fit(new, categories) or category_name(new)
        listed = [tab if c == was else c for c in categories]
        await self._save_categories(business_id, list(dict.fromkeys(listed)))
        await self._move_all(business_id, was, tab)
        return tab

    async def drop_category(self, business_id: UUID, name: str) -> str:
        """Drops a tab; its stickers move to Other (none is removed)."""

        categories = await self.categories(business_id)
        was = _fit(name, categories)
        if was is None:
            raise PictureError(f'Ours has no "{name.strip()}" category.')
        if was == OTHER:
            raise PictureError("Other stays; it holds whatever fits nowhere else.")
        await self._save_categories(business_id, [c for c in categories if c != was])
        await self._move_all(business_id, was, OTHER)
        return was

    async def restore_categories(
        self,
        business_id: UUID,
        listed: Sequence[str],
        moved: dict[str, str],
        made: str = "",
    ) -> None:
        """Undoes one category change: ``made`` (the tab it created) goes, the tabs it
        took away come back where they were, and each moved sticker goes back. Tabs
        added since by anyone else stay."""

        now = await self.categories(business_id)
        if made and made not in listed and made in now:
            now.remove(made)
            await self._move_all(business_id, made, OTHER)
        for i, tab in enumerate(listed):
            if tab in now:
                continue
            after = next((t for t in listed[i + 1 :] if t in now), OTHER)
            now.insert(now.index(after) if after in now else len(now), tab)
        await self._save_categories(business_id, now)
        async with self._sessions() as session, session.begin():
            for raw, tab in moved.items():
                row = await session.get(HouseholdStickerRecord, UUID(raw), with_for_update=True)
                if row is not None and row.business_id == business_id:
                    row.category = tab

    async def in_category(self, business_id: UUID, name: str) -> dict[str, str]:
        """Sticker id -> tab for the stickers in tab ``name`` (to undo a change)."""

        tab = _fit(name, await self.categories(business_id))
        kept = await self.my_stickers(business_id)
        return {str(s.id): s.category for s in kept if s.category == tab}

    async def _move_all(self, business_id: UUID, was: str, tab: str) -> None:
        async with self._sessions() as session, session.begin():
            rows = await session.scalars(
                select(HouseholdStickerRecord).where(
                    HouseholdStickerRecord.business_id == business_id
                )
            )
            for row in rows:
                if row.category == was or (was == OTHER and not row.category):
                    row.category = tab

    async def sticker_image(self, business_id: UUID, sticker_id: UUID, size: str = "full") -> bytes:
        """A texted-in sticker's PNG, also once removed from Ours (copies on the board
        stay); ``board`` is its small copy with outline and shadow, made the first time,
        and ``thumb`` that copy smaller still, for the sticker picker."""

        if size not in ("full", "board", "thumb"):
            raise PictureError("No such sticker.")
        async with self._sessions() as session:
            row = await session.get(HouseholdStickerRecord, sticker_id)
        if row is None or row.business_id != business_id:
            raise PictureError("No such sticker.")
        if size == "full":
            return await self._store.get(business_id, sticker_id, "sticker")
        if size == "thumb":
            try:
                return await self._store.get(business_id, sticker_id, "thumb")
            except PictureError:
                pass
        try:
            board = await self._store.get(business_id, sticker_id, "board")
        except PictureError:
            png = await self._store.get(business_id, sticker_id, "sticker")
            board = self._cleaner.board_sticker(png)
            await self._store.put(business_id, sticker_id, "board", board, "image/webp")
        if size == "board":
            return board
        thumb = self._cleaner.thumb_sticker(board)
        await self._store.put(business_id, sticker_id, "thumb", thumb, "image/webp")
        return thumb

    async def remove_sticker(self, business_id: UUID, sticker_id: UUID) -> None:
        """Takes a sticker out of Ours; any copy on the board stays up."""

        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdStickerRecord, sticker_id, with_for_update=True)
            if row is None or row.business_id != business_id or row.removed_at is not None:
                raise PictureError("That sticker isn't in Ours.")
            row.removed_at = self._clock()

    async def image(self, business_id: UUID, picture_id: UUID, size: str) -> bytes:
        if size not in ("small", "large"):
            raise PictureError("No such picture.")
        async with self._sessions() as session:
            row = await session.get(HouseholdPictureRecord, picture_id)
        if (
            row is None
            or row.business_id != business_id
            or not row.has_image
            or row.deleted_at is not None
        ):
            raise PictureError("No such picture.")
        return await self._store.get(business_id, picture_id, size)

    async def sweep(self) -> int:
        """Shelves invitations the day after their event and deletes for good
        the cards removed more than UNDO_FOR ago. Returns the cards purged."""

        now = self._clock()
        purged = 0
        async with self._sessions() as session:
            rows = list(
                await session.scalars(
                    select(HouseholdPictureRecord).where(HouseholdPictureRecord.purged_at.is_(None))
                )
            )
        zones: dict[UUID, ZoneInfo] = {}
        for row in rows:
            business_id = UUID(str(row.business_id))
            if row.state == "new" and row.deleted_at is None:
                if now - row.created_at >= NEW_KEPT_FOR:
                    await self._discard(UUID(str(row.id)))
                continue
            if row.deleted_at is not None and now - row.deleted_at >= UNDO_FOR:
                try:
                    await self._store.delete(business_id, UUID(str(row.id)), IMAGE_NAMES)
                except PictureError:
                    continue
                async with self._sessions() as session, session.begin():
                    fresh = await session.get(HouseholdPictureRecord, row.id)
                    if fresh is not None and fresh.deleted_at is not None:
                        fresh.purged_at = now
                        fresh.title = ""
                        fresh.note = ""
                        fresh.has_image = False
                        purged += 1
                continue
            if row.state == "board" and row.event_day and row.pinned_at is None:
                if business_id not in zones:
                    zones[business_id] = await self._reminders.zone(business_id)
                zone = zones[business_id]
                back = row.boarded_at and row.boarded_at.astimezone(zone).date() >= row.event_day
                if row.event_day < now.astimezone(zone).date() and not back:
                    async with self._sessions() as session, session.begin():
                        fresh = await session.get(HouseholdPictureRecord, row.id)
                        if fresh is not None and fresh.pinned_at is None:
                            fresh.state = "shelf"
                            fresh.shelved_at = now
        return purged


def category_name(name: str) -> str:
    """A tab's name as kept: one line, at most CATEGORY_LONGEST, first letter capital."""

    tab = " ".join(name.split())[:CATEGORY_LONGEST].strip()
    if not tab:
        raise PictureError("Give the category a name.")
    return tab[0].upper() + tab[1:]


def _fit(name: str, categories: Sequence[str]) -> str | None:
    """The tab ``name`` means (any case, "pets" for "Murphy and pets"), if any."""

    said = fold_name(name)
    if not said:
        return None
    exact = next((c for c in categories if fold_name(c) == said), None)
    if exact is not None:
        return exact
    words = set(_words(name)) - FILLER - {"and", "category", "tab"}
    loose = [c for c in categories if words and words <= set(_words(c))]
    return loose[0] if len(loose) == 1 else None


def guess_category(title: str, categories: Sequence[str], say: Callable[[str], str] = str) -> str:
    """A first tab for a sticker from its name alone; Other when nothing fits."""

    words = set(_words(title))
    for tab, hints in _GUESS:
        if say(tab) in categories and any(
            (said := set(_words(say(hint)))) and said <= words for hint in hints
        ):
            return say(tab)
    return OTHER


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())
