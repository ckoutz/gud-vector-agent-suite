import io
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.infrastructure.household_pictures import (
    InMemoryPictureStore,
    PillowPictureCleaner,
    reading_of,
)
from gvas.scheduling.household.pictures import (
    ASK,
    Box,
    HouseholdPictures,
    PictureError,
    PictureEvent,
    PictureReading,
    invite_choice,
)
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")


def _paper() -> bytes:
    """A cream card lying on a dark table, inside the reader's rough box."""

    picture = Image.new("RGB", (1000, 1000), (70, 50, 35))
    picture.paste((245, 238, 220), (300, 260, 700, 740))
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=92)
    return out.getvalue()


def _jpeg(width: int = 300, height: int = 200, *, gps: bool = False) -> bytes:
    picture = Image.new("RGB", (width, height), (200, 180, 120))
    out = io.BytesIO()
    exif = Image.Exif()
    if gps:
        exif[0x8825] = {1: "N", 2: (37.0, 58.0, 40.0)}
        exif[0x0110] = "Test phone"
    picture.save(out, format="JPEG", exif=exif)
    return out.getvalue()


class Reader:
    def __init__(self) -> None:
        self.next: list[PictureReading] = []
        self.captions: list[str] = []
        self.categories: list[str] = []

    async def read(
        self,
        image: bytes,
        media_type: str,
        *,
        caption: str,
        people: Sequence[str],
        today: date,
        categories: Sequence[str] = (),
        say: Callable[[str], str] | None = None,
    ) -> PictureReading:
        self.captions.append(caption)
        self.categories = list(categories)
        return self.next.pop(0) if self.next else PictureReading("photo", "Murphy at the park")


def _service(
    factory: async_sessionmaker[AsyncSession], clock: Clock
) -> tuple[HouseholdPictures, InMemoryPictureStore, Reader]:
    store = InMemoryPictureStore()
    reader = Reader()
    return (
        HouseholdPictures(factory, store, reader, PillowPictureCleaner(), clock=clock),
        store,
        reader,
    )


@pytest.mark.asyncio
async def test_photo_invite_and_mail_cards(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, ids = await _household(postgres_session_factory, clock)
    pictures, store, reader = _service(postgres_session_factory, clock)

    [photo] = await pictures.intake(business_id, [(_jpeg(400, 900, gps=True), "image/jpeg")])
    done = await pictures.process(business_id, [photo], "")
    assert done == type(done)("Pinned Murphy at the park on the board.", None)
    [card] = await pictures.cards(business_id)
    assert (card.kind, card.has_image, card.height > card.width) == ("photo", True, True)
    large = Image.open(io.BytesIO(await pictures.image(business_id, photo, "large")))
    assert not large.getexif() and "exif" not in large.info

    clock.advance(timedelta(minutes=1))
    reader.next.append(
        PictureReading("invite", "Maya's birthday", "Emily",
                       PictureEvent(date(2026, 12, 19), time(14), time(16),
                                    "45 Oak Street, Springfield", date(2026, 12, 14)))
    )  # fmt: skip
    [invite] = await pictures.intake(business_id, [(_jpeg(), "image/png")])
    done = await pictures.process(business_id, [invite], "party for Emily")
    assert reader.captions[-1] == "party for Emily"
    # Asked first: not on the board, nothing offered for the calendar yet.
    assert done == type(done)(f"Maya's birthday, Sat Dec 19, 2 to 4 PM. {ASK}", None)
    assert invite not in {c.id for c in await pictures.cards(business_id)}
    assert await pictures.choose(business_id, "both") == (
        "Pinned Maya's birthday on the board.",
        (
            'Add "Maya\'s birthday" Sat Dec 19 from 2:00 PM to 4:00 PM, '
            "location 45 Oak Street, Springfield, RSVP by 2026-12-14, for Emily",
        ),
        "",
    )
    assert (await pictures.cards(business_id))[0].member_id == ids["Emily"]
    assert await pictures.choose(business_id, "both") is None

    clock.advance(timedelta(minutes=1))
    reader.next.append(PictureReading("mail", "Dentist letter", unsure=True,
                                      summary="Dentist: cleaning Tue Jan 6, 9 AM"))  # fmt: skip
    [letter] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [letter], "")
    # Nothing is ever blacked out or held back: an unsure letter is still the picture.
    assert done.event_request is None
    assert (await pictures.cards(business_id))[0].has_image
    assert not _dark(await pictures.image(business_id, letter, "large"))
    assert (await pictures.find(business_id, "the dentist letter")).id == letter

    # Not readable as a picture, not an image, or someone else's household: nothing.
    assert await pictures.intake(business_id, [(b"x", "text/plain")]) == []
    other, _ = await _household(postgres_session_factory, clock)
    with pytest.raises(PictureError):
        await pictures.image(other, photo, "large")
    assert (await pictures.process(other, [photo], "")).reply == "I couldn't use that picture."


@pytest.mark.asyncio
async def test_board_cap_pins_shelf_and_delete_undo(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, store, reader = _service(postgres_session_factory, clock)
    made = []
    for n in range(10):
        clock.advance(timedelta(minutes=1))
        reader.next.append(PictureReading("photo", f"Photo {n}"))
        made += await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
        await pictures.process(business_id, made[-1:], "")
    for picture_id in made[:4]:
        await pictures.pin(business_id, picture_id)
    with pytest.raises(PictureError, match="4 cards are already pinned. Unpin one first."):
        await pictures.pin(business_id, made[4])

    clock.advance(timedelta(minutes=1))
    eleventh = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, eleventh, "")
    cards = await pictures.cards(business_id)
    shelf = [c.id for c in cards if c.on_shelf]
    assert shelf == [made[4]]  # oldest unpinned; pinned ones stay
    assert sum(not c.on_shelf for c in cards) == 10

    await pictures.unpin(business_id, made[0])
    await pictures.pin(business_id, made[4])  # back from the shelf, pinned
    cards = await pictures.cards(business_id)
    assert [c.id for c in cards if c.on_shelf] == [made[0]]

    # Put on board counts as the newest, so the oldest other unpinned card makes room.
    await pictures.to_board(business_id, made[0])
    assert [c.id for c in await pictures.cards(business_id) if c.on_shelf] == [made[5]]
    await pictures.shelve(business_id, made[0])
    assert {c.id for c in await pictures.cards(business_id) if c.on_shelf} == {made[0], made[5]}

    deleted = await pictures.delete(business_id, made[1], by="Kitchen")
    assert deleted.id not in [c.id for c in await pictures.cards(business_id)]
    clock.advance(timedelta(days=29))
    await pictures.undelete(business_id, made[1])
    await pictures.delete(business_id, made[1], by="text")
    assert [c.id for c, _ in await pictures.removed(business_id)] == [made[1]]
    clock.advance(timedelta(days=30))
    assert await pictures.removed(business_id) == []
    with pytest.raises(PictureError, match="more than 30 days"):
        await pictures.undelete(business_id, made[1])
    assert await pictures.sweep() == 1
    assert not [k for k in store.objects if str(made[1]) in k]
    assert [k for k in store.objects if str(made[2]) in k]
    # "Put it back" means the card taken down last, not the newest upload.
    await pictures.delete(business_id, made[3], by="text")
    clock.advance(timedelta(hours=1))
    await pictures.delete(business_id, made[2], by="text")
    assert (await pictures.find(business_id, "", deleted=True)).id == made[2]


@pytest.mark.asyncio
async def test_invites_go_to_the_shelf_the_day_after_unless_pinned(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    invites = []
    for title in ("Party", "Recital"):
        reader.next.append(PictureReading("invite", title, event=PictureEvent(date(2026, 12, 6))))
        invites += await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
        await pictures.process(business_id, invites[-1:], "")
        await pictures.choose(business_id, "both")
    await pictures.pin(business_id, invites[1])
    clock.advance(timedelta(days=1))
    await pictures.sweep()
    assert not any(c.on_shelf for c in await pictures.cards(business_id))
    clock.advance(timedelta(days=1))
    await pictures.sweep()
    shelf = {c.title: c.on_shelf for c in await pictures.cards(business_id)}
    assert shelf == {"Party": True, "Recital": False}

    # Put on board by hand: it stays up after its event; Move to shelf takes the pin off.
    await pictures.to_board(business_id, invites[0])
    await pictures.shelve(business_id, invites[1])
    clock.advance(timedelta(days=1))
    await pictures.sweep()
    cards = {c.title: (c.on_shelf, c.pinned) for c in await pictures.cards(business_id)}
    assert cards == {"Party": (False, False), "Recital": (True, False)}


def test_cleaner_covers_boxes_and_reader_parses_strictly() -> None:
    cleaned = PillowPictureCleaner().clean(_jpeg(1000, 1000), [Box(0.5, 0.5, 0.2, 0.2)])
    large = Image.open(io.BytesIO(cleaned.large)).convert("RGB")
    assert large.getpixel((600, 600)) == (20, 20, 20)
    assert large.getpixel((100, 100)) != (20, 20, 20)
    reading = reading_of(
        {"kind": "invite", "title": "Party", "about": "", "summary": "", "unsure": False,
         "event": {"day": "2026-12-19", "start": "14:00", "end": "nope",
                   "place": "45 Oak  Street, Springfield", "rsvp": "2026-12-14"},
         "cover": [{"x": -1, "y": 0.2, "w": 2, "h": 0.1}, {"x": 0, "y": 0, "w": 0, "h": 0}]}
    )  # fmt: skip
    assert reading.event == PictureEvent(
        date(2026, 12, 19), time(14), None, "45 Oak Street, Springfield", date(2026, 12, 14)
    )
    assert reading.cover == (Box(0.0, 0.2, 1.0, 0.1),)


@pytest.mark.asyncio
async def test_display_key_sees_cards_and_pictures_and_pins_or_deletes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    import httpx
    from fastapi import FastAPI

    from gvas.interfaces.http.household import create_household_display_router
    from gvas.scheduling.household.calendar import HouseholdCalendar
    from gvas.scheduling.household.chores import HouseholdChores
    from gvas.scheduling.household.display import HouseholdDisplayLinks

    factory = postgres_session_factory
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(factory, clock)
    other, _ = await _household(factory, clock)
    pictures, _, _ = _service(factory, clock)
    [photo] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [photo], "")
    links = HouseholdDisplayLinks(factory, clock=clock)
    key = {"Authorization": f"Bearer {(await links.issue(business_id, 'Kitchen')).token}"}
    theirs = {"Authorization": f"Bearer {(await links.issue(other, 'Theirs')).token}"}
    app = FastAPI()
    app.include_router(
        create_household_display_router(
            links, HouseholdCalendar(factory, clock=clock), HouseholdChores(factory, clock=clock),
            pictures=pictures,
        )
    )  # fmt: skip
    base = "/v1/household/display"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api"
    ) as api:
        shown = await api.get(
            base, params={"start": "2026-12-05", "end": "2026-12-06"}, headers=key
        )
        [card] = shown.json()["cards"]
        assert (card["id"], card["title"], card["pinned"]) == (
            str(photo),
            "Murphy at the park",
            False,
        )
        image = await api.get(f"{base}/pictures/{photo}/small", headers=key)
        assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
        assert image.headers["cache-control"].startswith("private")
        assert (await api.get(f"{base}/pictures/{photo}/small")).status_code == 401
        assert (await api.get(f"{base}/pictures/{photo}/small", headers=theirs)).status_code == 404
        assert (await api.get(f"{base}/pictures/{photo}/original", headers=key)).status_code == 404
        assert (await api.post(f"{base}/pictures/{photo}/pin", headers=theirs)).status_code == 422
        assert (await api.post(f"{base}/pictures/{photo}/pin", headers=key)).json()["pinned"]
        assert (await api.post(f"{base}/pictures/{photo}/delete", headers=key)).status_code == 200
        assert (await api.get(f"{base}/pictures/{photo}/small", headers=key)).status_code == 404
        assert (await api.post(f"{base}/pictures/{photo}/undelete", headers=key)).status_code == 200
        assert (await api.post(f"{base}/pictures/{photo}/burn", headers=key)).status_code == 404


def _dark(picture: bytes) -> bool:
    image = Image.open(io.BytesIO(picture)).convert("L")
    return image.getpixel((image.width // 2, image.height // 2)) < 40  # type: ignore[operator]


@pytest.mark.asyncio
async def test_nothing_is_ever_covered_and_uncover_still_works(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    everything = (Box(0.0, 0.0, 1.0, 1.0),)

    reader.next.append(PictureReading("invite", "Maya's party", cover=everything))
    [invite] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [invite], "")
    assert not _dark(await pictures.image(business_id, invite, "large"))

    reader.next.append(PictureReading("mail", "Water bill", cover=everything))
    [bill] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [bill], "")
    assert not _dark(await pictures.image(business_id, bill, "large"))
    card = await pictures.uncover(business_id, bill)
    assert card.has_image and not _dark(await pictures.image(business_id, bill, "large"))
    assert not _dark(await pictures.image(business_id, bill, "small"))

    other, _ = await _household(postgres_session_factory, clock)
    with pytest.raises(PictureError):
        await pictures.uncover(other, bill)


@pytest.mark.asyncio
async def test_flyers_have_a_front_and_a_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, store, reader = _service(postgres_session_factory, clock)
    party = PictureEvent(date(2026, 12, 19), time(14), time(16), "45 Oak Street, Springfield")

    # Two pictures in one text: one card, the RSVP date read off the back.
    reader.next += [
        PictureReading("invite", "Maya's birthday", event=party),
        PictureReading("invite", "", event=replace(party, rsvp=date(2026, 12, 14))),
    ]
    front, back = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")] * 2)
    done = await pictures.process(business_id, [front, back], "")
    assert done.reply == f"Maya's birthday, Sat Dec 19, 2 to 4 PM. {ASK}"
    assert await pictures.cards(business_id) == []
    chosen = await pictures.choose(business_id, "both")
    assert chosen is not None and "RSVP by 2026-12-14" in chosen[1][0]
    [card] = await pictures.cards(business_id)
    assert (card.id, card.back) == (front, back)
    assert await pictures.image(business_id, back, "large")
    with pytest.raises(PictureError):
        await pictures.pin(business_id, back)

    # The back later, by name; the back of a card with a back is refused.
    clock.advance(timedelta(hours=1))
    reader.next.append(PictureReading("invite", "Soccer party", event=party))
    [soccer] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [soccer], "")
    assert await pictures.choose(business_id, "board") == (
        "Pinned Soccer party on the board; nothing goes on the calendar.",
        (),
        "",
    )
    clock.advance(timedelta(hours=1))
    [later] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    reader.next.append(PictureReading("mail", "", cover=()))
    done = await pictures.process(business_id, [later], "this is the back of the soccer party")
    assert done.reply == "Put that on the back of Soccer party; tap the card to flip it."
    assert {c.id: c.back for c in await pictures.cards(business_id)}[soccer] == later

    # A lone picture just after an invitation: Oma asks, YES pairs them.
    clock.advance(timedelta(hours=1))
    reader.next.append(PictureReading("invite", "Bake sale"))
    [sale] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [sale], "")
    clock.advance(timedelta(minutes=2))
    [other] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [other], "")
    assert done.pair_request == "Put the newest picture on the back of Bake sale."
    newest = await pictures.newest(business_id, besides=sale)
    assert newest.id == other
    card = await pictures.pair(business_id, sale, other)
    assert card.back == other
    with pytest.raises(PictureError):
        await pictures.pair(business_id, sale, front)
    assert other not in {c.id for c in await pictures.cards(business_id)}

    # Taking down the front takes the back with it, and undo brings both back.
    await pictures.delete(business_id, front, by="text")
    assert front not in {c.id for c in await pictures.cards(business_id)}
    await pictures.undelete(business_id, front)
    assert {c.id: c.back for c in await pictures.cards(business_id)}[front] == back


@pytest.mark.asyncio
async def test_unsure_backs_ask_and_dont_replace_an_event_offer(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    party = PictureEvent(date(2026, 12, 19), time(14), time(16), "45 Oak Street, Springfield")

    reader.next.append(PictureReading("invite", "Maya's birthday", event=party))
    [maya] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [maya], "")
    await pictures.choose(business_id, "both")
    # A picture two minutes later: the event offer stays; Oma only says how.
    clock.advance(timedelta(minutes=2))
    [other] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [other], "")
    assert done.pair_request is None
    assert done.reply.endswith("text \"that's the back of Maya's birthday\".")

    # "the back of the party flyer" names no card: Oma asks first.
    clock.advance(timedelta(hours=1))
    [vague] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [vague], "this is the back of the party flyer")
    assert done.pair_request == "Put the newest picture on the back of Maya's birthday."
    assert vague in {c.id for c in await pictures.cards(business_id)}

    # A card with a back gets no second one.
    await pictures.pair(business_id, maya, vague)
    assert (await pictures.find(business_id, "maya")).back == vague
    [more] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [more], "the back of Maya's party")
    assert more in {c.id for c in await pictures.cards(business_id)}


@pytest.mark.asyncio
async def test_a_back_with_the_date_offers_the_event_and_lends_its_date(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    sale = PictureEvent(date(2026, 12, 12), time(10), None, "Oak School")

    reader.next.append(PictureReading("invite", "Bake sale"))
    [front] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [front], "")
    clock.advance(timedelta(hours=1))
    # The back reads like the front (same title) and carries the date.
    reader.next.append(PictureReading("invite", "Bake sale", event=sale))
    [back] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [back], "this is the back of the flyer")
    # A dated invitation is asked about first, even one that may be a back.
    assert done == type(done)(f"Bake sale, Sat Dec 12, 10 AM. {ASK}", None)
    chosen = await pictures.choose(business_id, "both")
    assert chosen is not None and "Bake sale" in chosen[1][0]

    # "that's the back of the bake sale": the newest card is the back.
    newest = await pictures.newest(business_id)
    assert newest.id == back
    assert (await pictures.find(business_id, "bake sale", besides=newest.id)).id == front
    card = await pictures.pair(business_id, front, back)
    assert card.event_day == date(2026, 12, 12)


@pytest.mark.asyncio
async def test_paper_is_cropped_to_its_edges_and_the_original_kept(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, store, reader = _service(postgres_session_factory, clock)
    ranch = "McGowan Family Ranch, Moss Landing"
    wedding = PictureEvent(date(2027, 5, 8), time(16), time(21), ranch,
                           notes="Dinner and dancing to follow")  # fmt: skip
    held = Box(0.25, 0.2, 0.5, 0.6)
    reader.next.append(
        PictureReading("invite", "Shelby and Kyle's wedding", event=wedding, crop=held)
    )
    [invite] = await pictures.intake(business_id, [(_paper(), "image/jpeg")])
    await pictures.process(business_id, [invite], "")
    done = await pictures.choose(business_id, "calendar")
    assert done is not None and done[1] == (
        'Add "Shelby and Kyle\'s wedding" Sat May 8 from 4:00 PM to 9:00 PM, location McGowan '
        "Family Ranch, Moss Landing, notes Dinner and dancing to follow, for family",
    )
    [card] = await pictures.cards(business_id)
    assert card.on_shelf
    # Cut just inside the card's own edges: no table left round it.
    assert card.paper and 360 <= card.width < 400 and 430 <= card.height < 480
    original = Image.open(io.BytesIO(await store.get(business_id, invite, "original")))
    assert original.size == (1000, 1000)

    # Unsure edges (almost the whole picture) or a photo: kept whole, quietly.
    reader.next.append(PictureReading("invite", "Bake sale", crop=Box(0, 0, 0.98, 0.98)))
    reader.next.append(PictureReading("photo", "Murphy", crop=held))
    ids = await pictures.intake(business_id, [(_jpeg(1000, 1000), "image/jpeg")] * 2)
    for one in ids:
        await pictures.process(business_id, [one], "")
    sizes = {c.title: (c.width, c.height) for c in await pictures.cards(business_id)}
    assert sizes["Bake sale"] == sizes["Murphy"] == (1000, 1000)

    # A card already on the board, read again and cropped again from its original.
    reader.next.append(PictureReading("invite", "Shelby and Kyle's wedding", crop=held))
    again = await pictures.recrop(business_id, card.id)
    assert again.paper and (again.width, again.height) == (card.width, card.height)
    bake = next(c for c in await pictures.cards(business_id) if c.title == "Bake sale")
    reader.next.append(PictureReading("invite", "Bake sale"))
    with pytest.raises(PictureError, match="edges"):
        await pictures.recrop(business_id, bake.id)


def test_reader_parses_the_card_edges_and_notes() -> None:
    reading = reading_of(
        {"kind": "invite", "title": "Shelby and Kyle's wedding", "about": "", "summary": "",
         "unsure": False, "cover": [], "card": {"x": 0.2, "y": 0.1, "w": 0.9, "h": 0.5},
         "event": {"day": "2027-05-08", "start": "16:00", "end": "21:00", "place": "",
                   "rsvp": "", "notes": " Dinner and  dancing to follow "}}
    )  # fmt: skip
    assert reading.crop == Box(0.2, 0.1, 0.8, 0.5)
    assert reading.event is not None and reading.event.notes == "Dinner and dancing to follow"
    assert reading_of({"kind": "photo", "card": {"x": 0, "y": 0, "w": 0, "h": 0}}).crop is None


def test_card_held_in_a_hand_by_a_pale_wall_is_still_cut_to_the_paper() -> None:
    picture = Image.new("RGB", (1000, 1000), (78, 60, 39))
    picture.paste((185, 175, 140), (0, 0, 330, 520))  # a pale wall touching the card
    picture.paste((216, 214, 200), (300, 260, 700, 740))
    picture.paste((216, 174, 146), (200, 480, 330, 700))  # a thumb over the left edge
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=92)
    card = PillowPictureCleaner().clean(out.getvalue(), (), Box(0.3, 0.26, 0.4, 0.48))
    assert card.paper and 360 <= card.width < 400 and 430 <= card.height < 480


def test_dark_card_with_a_photo_on_it_held_over_a_brown_table_is_cut_to_the_card() -> None:
    picture = Image.new("RGB", (1000, 1300), (150, 100, 60))
    draw = ImageDraw.Draw(picture)
    for y in range(0, 1300, 90):  # wood grain
        draw.line((0, y, 1000, y + 40), fill=(128, 84, 48), width=6)
    draw.rectangle((90, 300, 290, 1100), fill=(215, 170, 140))  # the hand
    for y in range(200, 1100):  # a dark red card, lighter toward the top right
        lift = max(0, 40 - (y - 200) // 12)
        draw.line((250, y, 750, y), fill=(80 + lift, 30 + lift // 2, 40 + lift // 2))
    draw.rectangle((380, 450, 620, 800), fill=(230, 228, 220))  # the photo on it
    draw.rectangle((400, 470, 600, 620), fill=(25, 25, 25))
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=92)
    card = PillowPictureCleaner().clean(out.getvalue(), (), Box(0.25, 0.15, 0.5, 0.7))
    assert card.paper and 450 <= card.width < 500 and 840 <= card.height < 900


@pytest.mark.asyncio
async def test_an_invitation_waits_for_cam_to_say_where_it_goes(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 21, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    party = PictureEvent(date(2026, 12, 19), time(14))

    # A photo and an invitation in one text: the photo is pinned, the invitation asked about.
    reader.next += [PictureReading("photo", "Murphy"), PictureReading("invite", "Maya's party",
                                                                       event=party)]  # fmt: skip
    photo, invite = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")] * 2)
    done = await pictures.process(business_id, [photo], "")
    done = await pictures.process(business_id, [invite], "")
    assert done == type(done)(f"Maya's party, Sat Dec 19, 2 PM. {ASK}", None)
    assert [c.id for c in await pictures.cards(business_id)] == [photo]
    with pytest.raises(PictureError):
        await pictures.pin(business_id, invite)
    with pytest.raises(PictureError):
        await pictures.find(business_id, "maya's party")

    # "Neither" leaves it off both, for good.
    assert await pictures.choose(business_id, "neither") == (
        "OK, Maya's party stays off the board and the calendar.",
        (),
        "",
    )
    assert [c.id for c in await pictures.cards(business_id)] == [photo]

    # An answer goes to the latest question only.
    clock.advance(timedelta(hours=1))
    reader.next.append(PictureReading("invite", "Bake sale", event=party))
    [sale] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [sale], "")
    clock.advance(timedelta(hours=2))
    reader.next.append(PictureReading("invite", "Recital", event=party))
    [recital] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [recital], "")
    assert await pictures.choose(business_id, "calendar") == (
        "Kept Recital on the Shelf, off the board.",
        ('Add "Recital" Sat Dec 19 from 2:00 PM, for family',),
        f"Next: Bake sale, Sat Dec 19, 2 PM. {ASK}",
    )
    assert await pictures.choose(business_id, "board") == (
        "Pinned Bake sale on the board; nothing goes on the calendar.",
        (),
        "",
    )
    assert {c.id: c.on_shelf for c in await pictures.cards(business_id)} == {
        photo: False, sale: False, recital: True
    }  # fmt: skip

    # Never answered: after the question (and its re-ask) runs out, it just stays off.
    reader.next.append(PictureReading("invite", "Play", event=party))
    [play] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [play], "")
    clock.advance(timedelta(hours=37))
    assert await pictures.choose(business_id, "both") is None
    await pictures.sweep()
    assert not {play, invite} & {c.id for c in await pictures.cards(business_id)}


def test_short_answers_to_the_invitation_question() -> None:
    assert invite_choice("Both") == "both"
    assert invite_choice("pinboard and calendar please") == "both"
    assert invite_choice("Just calendar") == "calendar"
    assert invite_choice("put it on the calendar") == "calendar"
    assert invite_choice("pin board only") == "board"
    assert invite_choice("Oma, just the Pinboard.") == "board"
    assert invite_choice("neither") == "neither"
    for other in ("yes", "no", "2", "what's on the calendar tomorrow?", "thanks", ""):
        assert invite_choice(other) is None


@pytest.mark.asyncio
async def test_a_texted_answer_places_the_invitation_and_offers_the_event(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from gvas.composition.household_tools import HouseholdAwareAnswering
    from gvas.domain.identifiers import BusinessId

    class Asked:
        def __init__(self) -> None:
            self.texts: list[str] = []

        async def answer(self, business_id: object, text: str, history: object = (), *,
                         conversation_ref: str = "") -> str:  # fmt: skip
            self.texts.append(text)
            return "Add it to the calendar? Reply YES."

    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    reader.next.append(
        PictureReading("invite", "Maya's party", event=PictureEvent(date(2026, 12, 19), time(14)))
    )
    [invite] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    mom_bot = Asked()
    router = HouseholdAwareAnswering(
        Asked(), mom_bot, postgres_session_factory, pictures=pictures, clock=clock
    )
    household = BusinessId(business_id)
    asked = await router.answer(household, f"[picture:{invite}]")
    assert asked == f"Maya's party, Sat Dec 19, 2 PM. {ASK}" and mom_bot.texts == []

    # A question about the calendar still goes to Oma as usual.
    await router.answer(household, "what's on the calendar tomorrow?")
    assert mom_bot.texts == ["what's on the calendar tomorrow?"]
    assert await pictures.cards(business_id) == []

    assert await router.answer(household, "Both please") == (
        "Pinned Maya's party on the board. Add it to the calendar? Reply YES."
    )
    assert mom_bot.texts[-1] == 'Add "Maya\'s party" Sat Dec 19 from 2:00 PM, for family'
    assert [c.id for c in await pictures.cards(business_id)] == [invite]
    # Nothing waiting any more: "both" is just a text to Oma.
    await router.answer(household, "both")
    assert mom_bot.texts[-1] == "both"


@pytest.mark.asyncio
async def test_two_invitations_a_minute_apart_are_asked_about_one_at_a_time(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 5, 9, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    party = PictureEvent(date(2026, 12, 19), time(14))
    asked = []
    for title in ("Recital", "Bake sale"):
        reader.next.append(PictureReading("invite", title, event=party))
        [one] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
        asked.append((await pictures.process(business_id, [one], "")).reply)
        clock.advance(timedelta(minutes=1))
    assert asked[1] == f"Bake sale, Sat Dec 19, 2 PM. {ASK}"
    first = await pictures.choose(business_id, "both")
    assert first is not None and first[0] == "Pinned Bake sale on the board."
    assert first[1] == ('Add "Bake sale" Sat Dec 19 from 2:00 PM, for family',)
    assert first[2] == f"Next: Recital, Sat Dec 19, 2 PM. {ASK}"
    clock.advance(timedelta(hours=35))
    second = await pictures.choose(business_id, "neither")
    assert second == ("OK, Recital stays off the board and the calendar.", (), "")
    assert [c.title for c in await pictures.cards(business_id)] == ["Bake sale"]
