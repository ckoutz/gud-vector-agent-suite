"""Pictures texted to the household number, pinned on the cork board.

Only the household's authorized phone can send them. The board shows at most
BOARD_CARDS; when one more arrives the oldest unpinned card slides to the
shelf (nothing is deleted). At most MAX_PINS cards are pinned; a pinned card
never goes to the shelf. An invitation moves to the shelf the day after its
event. A card is deleted only by text or a tap on the screen, and can be
brought back for UNDO_FOR; after that the original and the cleaned copies are
deleted from storage.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.household.records import HouseholdPictureRecord
from gvas.scheduling.household.reminders import HouseholdReminders, ReminderError, fold_name

BOARD_CARDS = 10
MAX_PINS = 4
UNDO_FOR = timedelta(hours=24)
# A picture no text ever used (a redelivered MMS, a read that failed).
NEW_KEPT_FOR = timedelta(days=7)
MAX_BYTES = 5_000_000
KINDS = ("photo", "invite", "mail", "doc")
IMAGE_NAMES = ("original", "small", "large")
PICTURE_PREFIX = "[picture:"
FILLER = {"the", "a", "my", "that", "this", "card", "picture", "down", "take"}


class PictureError(Exception):
    """Plain words for the owner or the screen."""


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


@dataclass(frozen=True)
class CleanedPicture:
    small: bytes
    large: bytes
    width: int
    height: int


class PictureStore(Protocol):
    async def put(
        self, business_id: UUID, picture_id: UUID, name: str, content: bytes, media_type: str
    ) -> None: ...

    async def get(self, business_id: UUID, picture_id: UUID, name: str) -> bytes: ...

    async def delete(self, business_id: UUID, picture_id: UUID, names: Sequence[str]) -> None: ...


class PictureReader(Protocol):
    async def read(
        self, image: bytes, media_type: str, *, caption: str, people: Sequence[str], today: date
    ) -> PictureReading: ...


class PictureCleaner(Protocol):
    def clean(self, image: bytes, cover: Sequence[Box]) -> CleanedPicture:
        """Turns the picture upright, drops its metadata (GPS and all), covers
        ``cover`` with solid bars and makes the board and enlarged copies."""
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


@dataclass(frozen=True)
class Processed:
    reply: str
    # A plain request for Mom Bot's usual add-an-event step (with YES).
    event_request: str | None = None


def _card(row: HouseholdPictureRecord) -> Card:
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
    )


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
    return f'Add "{title}" {when}{place}{rsvp}, for {who or "family"}'


class HouseholdPictures:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        store: PictureStore,
        reader: PictureReader,
        cleaner: PictureCleaner,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._store = store
        self._reader = reader
        self._cleaner = cleaner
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

    async def process(self, business_id: UUID, ids: Sequence[UUID], caption: str) -> Processed:
        """Reads new pictures, cleans them and puts them on the board."""

        zone = await self._reminders.zone(business_id)
        today = self._clock().astimezone(zone).date()
        names = await self._reminders.names(business_id)
        pinned: list[str] = []
        requests: list[str] = []
        failed = 0
        unread = 0
        for picture_id in ids:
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
                reading = await self._reader.read(
                    original,
                    row.media_type,
                    caption=caption,
                    people=sorted(names.values()),
                    today=today,
                )
            except PictureError:
                # Often a passing outage: keep the original (it stays unused
                # and is cleared after NEW_KEPT_FOR) and ask for it again.
                unread += 1
                continue
            kind = reading.kind if reading.kind in KINDS else "photo"
            member: UUID | None = None
            if reading.about:
                try:
                    member = await self._reminders.member_id(business_id, reading.about)
                except ReminderError:
                    member = None
            cleaned: CleanedPicture | None = None
            if not (kind in ("mail", "doc") and reading.unsure):
                try:
                    # Bars only on mail and documents: an invitation's place and time are the point.
                    cover = reading.cover if kind in ("mail", "doc") else ()
                    cleaned = self._cleaner.clean(original, cover)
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
                fresh.height = cleaned.height if cleaned else 0
                fresh.event_day = event.day if event else None
            pinned.append(
                title or {"photo": "the photo", "invite": "the invitation"}.get(kind, "it")
            )
            if event is not None and event.day >= today:
                who = names.get(member, "") if member else ""
                requests.append(event_request(title or "the event", event, who))
            elif cleaned is None:
                pinned[-1] += " (as a text card; I couldn't hide the private bits on the picture)"
        await self._make_room(business_id)
        if not pinned:
            if unread:
                return Processed("I couldn't read that just now; please send it again in a bit.")
            return Processed("I couldn't use that picture.")
        reply = "Pinned " + ", ".join(pinned) + " on the board."
        if unread:
            count = "one picture" if unread == 1 else f"{unread} pictures"
            reply += f" I couldn't read {count} just now; please send it again in a bit."
        if failed:
            reply += f" I couldn't open {'one picture' if failed == 1 else f'{failed} pictures'}."
        return Processed(reply, requests[0] if requests else None)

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
            for row in sorted(rows, key=lambda r: r.created_at):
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
            HouseholdPictureRecord.state != "new",
        )
        if state:
            query = query.where(HouseholdPictureRecord.state == state)
        return list(await session.scalars(query))

    async def cards(self, business_id: UUID) -> list[Card]:
        """Board cards newest first, then the shelf newest first."""

        async with self._sessions() as session:
            rows = await self._live(session, business_id)
        rows.sort(key=lambda r: (r.state != "board", -r.created_at.timestamp()))
        return [_card(row) for row in rows]

    async def _row(
        self, session: AsyncSession, business_id: UUID, picture_id: UUID
    ) -> HouseholdPictureRecord:
        row = await session.get(HouseholdPictureRecord, picture_id)
        if row is None or row.business_id != business_id or row.state == "new":
            raise PictureError("That card isn't on the board.")
        return row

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
            row.note = ""
            return _card(row)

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
            return _card(row)

    async def undelete(self, business_id: UUID, picture_id: UUID) -> Card:
        async with self._sessions() as session, session.begin():
            row = await self._row(session, business_id, picture_id)
            if row.deleted_at is None:
                return _card(row)
            if row.purged_at is not None or self._clock() - row.deleted_at >= UNDO_FOR:
                raise PictureError("It's been more than a day; that card is gone.")
            row.deleted_at = None
            row.deleted_by = None
            if row.pinned_at is not None:
                pins = [r for r in await self._live(session, business_id) if r.pinned_at]
                if len([r for r in pins if r.id != row.id]) >= MAX_PINS:
                    row.pinned_at = None
            card = _card(row)
        await self._make_room(business_id)
        return card

    async def find(self, business_id: UUID, words: str, *, deleted: bool = False) -> Card:
        """The card a text means ("the dentist letter"), newest first."""

        wanted = [fold_name(w) for w in words.split() if fold_name(w)]
        wanted = [
            w for w in wanted if w not in {"the", "a", "my", "that", "this", "card", "picture"}
        ]
        async with self._sessions() as session:
            query = select(HouseholdPictureRecord).where(
                HouseholdPictureRecord.business_id == business_id,
                HouseholdPictureRecord.state != "new",
                HouseholdPictureRecord.purged_at.is_(None),
            )
            rows = list(await session.scalars(query))
        rows = [r for r in rows if (r.deleted_at is not None) == deleted]
        rows.sort(key=lambda r: r.created_at, reverse=True)

        def score(row: HouseholdPictureRecord) -> int:
            text = fold_name(f"{row.title} {row.kind} {row.note}")
            kind_words = {"letter": "mail", "invitation": "invite", "invite": "invite",
                          "flyer": "invite", "photo": "photo", "mail": "mail"}  # fmt: skip
            return sum(1 for w in wanted if w in text or kind_words.get(w) == row.kind)

        best = max(rows, key=score, default=None)
        if best is None or (wanted and score(best) == 0):
            raise PictureError("I can't find that card on the board.")
        return _card(best)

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
        the cards removed more than a day ago. Returns the cards purged."""

        now = self._clock()
        purged = 0
        async with self._sessions() as session:
            rows = list(
                await session.scalars(
                    select(HouseholdPictureRecord).where(HouseholdPictureRecord.purged_at.is_(None))
                )
            )
        zones: dict[UUID, date] = {}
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
                    zone = await self._reminders.zone(business_id)
                    zones[business_id] = now.astimezone(zone).date()
                if row.event_day < zones[business_id]:
                    async with self._sessions() as session, session.begin():
                        fresh = await session.get(HouseholdPictureRecord, row.id)
                        if fresh is not None and fresh.pinned_at is None:
                            fresh.state = "shelf"
                            fresh.shelved_at = now
        return purged
