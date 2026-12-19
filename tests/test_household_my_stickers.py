import io
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.application.owner_assistant import NOTHING_CHANGED_REPLY, _unconfirmed
from gvas.composition.household_tools import MakeSticker
from gvas.domain.owner_assistant import OwnerChangeRefusedError
from gvas.infrastructure.household_pictures import PillowPictureCleaner, _sticker_outline
from gvas.scheduling.household.pictures import MINE_MAX, NO_LIFT, PictureError, PictureReading
from gvas.scheduling.household.records import HouseholdStickerRecord
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.screen import HouseholdScreen
from scheduling_fixtures import Clock
from test_household_pictures import _jpeg, _service
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
KEPT = "Saved it in Ours, kept in {}; text me to change it."


@pytest.mark.parametrize("size", [(33, 47), (3, 17), (11, 2)])
@pytest.mark.parametrize("radius", range(2, 7))
def test_sticker_outline_matches_square_max_filter(size: tuple[int, int], radius: int) -> None:
    w, h = size
    mask = Image.frombytes(
        "L", size, bytes((x * 111 + y * 43 + x * y * 9) % 256 for y in range(h) for x in range(w))
    )
    expected = mask.filter(ImageFilter.MaxFilter(2 * radius + 1))
    assert _sticker_outline(mask, radius).tobytes() == expected.tobytes()


def _alpha(picture: Image.Image, xy: tuple[int, int]) -> int:
    return cast(tuple[int, int, int, int], picture.getpixel(xy))[3]


def _cut_out_jpeg(
    background: tuple[int, int, int] = (0, 0, 0), shift: int = 0, plate: str = ""
) -> bytes:
    """A phone cut-out after MMS: the dog on plain black, saved as a JPEG."""

    picture = Image.new("RGB", (400, 480), background)
    draw = ImageDraw.Draw(picture)
    draw.ellipse((80 + shift, 60, 320 + shift, 440), fill=(230, 200, 160))
    draw.ellipse((150 + shift, 150, 170 + shift, 170), fill=(10, 10, 10))  # a dark eye inside
    if plate:
        draw.text((150 + shift, 300), plate, fill=(120, 70, 30))  # a nameplate's words
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _cut_out_png() -> bytes:
    picture = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    ImageDraw.Draw(picture).ellipse((50, 40, 250, 260), fill=(240, 120, 40, 255))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


def test_cut_out_keeps_transparency_and_lifts_a_plain_background() -> None:
    cleaner = PillowPictureCleaner()
    # Real transparency is a sticker, whatever the text says.
    png = cleaner.cut_out(_cut_out_png(), plain=False)
    assert png is not None
    sticker = Image.open(io.BytesIO(png.png))
    assert sticker.mode == "RGBA" and _alpha(sticker, (0, 0)) == 0
    assert (png.width, png.height) == sticker.size == (201, 221)
    # A plain black surround only with "sticker" in the text.
    assert cleaner.cut_out(_cut_out_jpeg(), plain=False) is None
    lifted = cleaner.cut_out(_cut_out_jpeg(), plain=True)
    assert lifted is not None
    dog = Image.open(io.BytesIO(lifted.png))
    w, h = dog.size
    assert dog.mode == "RGBA" and _alpha(dog, (0, 0)) == 0
    assert _alpha(dog, (w // 2, h // 2)) == 255
    # The dark eye inside the dog isn't cut away.
    assert _alpha(dog, (160 - 80, 160 - 60)) == 255
    # An ordinary photo never turns into a sticker.
    assert cleaner.cut_out(_jpeg(), plain=True) is None
    # The same picture is the same sticker; one changed a little is its own.
    again = cleaner.cut_out(_cut_out_jpeg(), plain=True)
    assert again is not None and again.digest == lifted.digest
    edited = cleaner.cut_out(_cut_out_jpeg(plate="Just Married"), plain=True)
    assert edited is not None and edited.digest != lifted.digest


def test_a_tall_cut_out_touching_its_edges_still_lifts() -> None:
    """A child cropped tight: hair, elbows and shoes reach the picture's edges."""

    picture = Image.new("RGB", (120, 300), (0, 0, 0))
    draw = ImageDraw.Draw(picture)
    draw.rectangle((20, 0, 100, 299), fill=(230, 220, 200))
    draw.rectangle((0, 120, 119, 140), fill=(200, 160, 140))
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=90)
    lifted = PillowPictureCleaner().cut_out(out.getvalue(), plain=True)
    assert lifted is not None
    child = Image.open(io.BytesIO(lifted.png))
    assert _alpha(child, (2, 2)) == 0 and _alpha(child, (child.width // 2, 2)) == 255

    # A coloured subject filling most of the edge isn't taken for the background.
    wide = Image.new("RGB", (120, 300), (0, 0, 0))
    ImageDraw.Draw(wide).rectangle((0, 20, 119, 299), fill=(40, 110, 200))
    out = io.BytesIO()
    wide.save(out, format="JPEG", quality=90)
    assert PillowPictureCleaner().cut_out(out.getvalue(), plain=True) is None


def _house_on(
    background: tuple[int, int, int], *, checker: tuple[int, int, int] | None = None
) -> bytes:
    """An AI paper-art house: one flat colour (or a fake checkerboard) all round,
    a dark window inside."""

    picture = Image.new("RGB", (320, 320), background)
    draw = ImageDraw.Draw(picture)
    if checker:
        for x in range(0, 320, 16):
            for y in range(0, 320, 16):
                if (x + y) // 16 % 2:
                    draw.rectangle((x, y, x + 15, y + 15), fill=checker)
    draw.rectangle((70, 110, 250, 250), fill=(205, 175, 125))
    draw.polygon([(60, 115), (160, 50), (260, 115)], fill=(120, 60, 50))
    draw.rectangle((100, 150, 140, 190), fill=background)  # a dark window inside
    draw.ellipse((296, 296, 306, 306), fill=(230, 230, 230))  # a maker's sparkle mark
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=90)
    return out.getvalue()


def test_with_sticker_a_flat_coloured_background_lifts_and_insides_stay() -> None:
    cleaner = PillowPictureCleaner()
    for background, checker in (
        ((52, 51, 49), None),  # dark charcoal
        ((90, 92, 95), None),  # dark grey
        ((190, 172, 145), None),  # tan
        ((153, 153, 153), (204, 204, 204)),  # a fake checkerboard
    ):
        sent = _house_on(background, checker=checker)
        # Only when asked: an ordinary picture on a plain wall stays a photo.
        assert cleaner.cut_out(sent, plain=False) is None
        lifted = cleaner.cut_out(sent, plain=True)
        assert lifted is not None, background
        house = Image.open(io.BytesIO(lifted.png))
        assert _alpha(house, (0, house.height - 1)) == 0
        assert _alpha(house, (house.width // 2, house.height // 2)) == 255
        # The window matches the background but is inside the house, so it stays.
        assert _alpha(house, (120 - 60, 170 - 50)) == 255
        # Cut to the house: the corner mark is dropped.
        assert max(house.size) <= 205

    # A white and grey grid, and one softened by a resize, lift whole.
    for checker, soften in (((255, 255, 255), False), ((204, 204, 204), True)):
        sent = _house_on((153, 153, 153) if soften else (204, 204, 204), checker=checker)
        if soften:
            big = Image.open(io.BytesIO(sent)).resize((640, 640), Image.Resampling.BILINEAR)
            small = big.resize((317, 317), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            small.save(out, format="JPEG", quality=90)
            sent = out.getvalue()
        lifted = cleaner.cut_out(sent, plain=True)
        assert lifted is not None, checker
        assert max(Image.open(io.BytesIO(lifted.png)).size) <= 205, checker

    # A grey cat on the grid keeps its body; only the grid and its seams go.
    grid = Image.open(io.BytesIO(_house_on((153, 153, 153), checker=(204, 204, 204))))
    ImageDraw.Draw(grid).ellipse((20, 200, 120, 319), fill=(178, 178, 178))
    out = io.BytesIO()
    grid.save(out, format="JPEG", quality=90)
    lifted = cleaner.cut_out(out.getvalue(), plain=True)
    assert lifted is not None
    cat = Image.open(io.BytesIO(lifted.png))
    assert _alpha(cat, (70 - 20, cat.height - 40)) == 255

    # A grey subject touching a white edge here and there isn't taken for a grid.
    tight = Image.new("RGB", (300, 300), (255, 255, 255))
    draw = ImageDraw.Draw(tight)
    draw.ellipse((40, 40, 260, 260), fill=(150, 150, 150))
    for box in ((0, 120, 60, 150), (130, 0, 150, 60), (250, 60, 299, 200), (90, 250, 200, 299)):
        draw.rectangle(box, fill=(150, 150, 150))
    out = io.BytesIO()
    tight.save(out, format="JPEG", quality=90)
    kept = cleaner.cut_out(out.getvalue(), plain=True)
    assert kept is not None
    assert _alpha(Image.open(io.BytesIO(kept.png)), (kept.width // 2, kept.height // 2)) == 255

    # A busy edge (a real photo) is never lifted, however it's asked.
    busy = Image.effect_noise((320, 320), 90).convert("RGB")
    out = io.BytesIO()
    busy.save(out, format="JPEG", quality=90)
    assert cleaner.cut_out(out.getvalue(), plain=True) is None


@pytest.mark.asyncio
async def test_a_sticker_that_cant_be_lifted_isnt_pinned_as_a_photo(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 7, 22, 40, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    busy = Image.effect_noise((320, 320), 90).convert("RGB")
    out = io.BytesIO()
    busy.save(out, format="JPEG", quality=90)
    reader.next.append(PictureReading("photo", "Beach day"))
    [sent] = await pictures.intake(business_id, [(out.getvalue(), "image/jpeg")])
    done = await pictures.process(business_id, [sent], "sticker")
    assert done.reply == NO_LIFT
    assert "so I didn't put it up" in done.reply
    assert await pictures.cards(business_id) == []
    assert await pictures.my_stickers(business_id) == []


@pytest.mark.asyncio
async def test_a_texted_sticker_goes_up_and_into_mine_once(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 7, 9, 50, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, store, reader = _service(postgres_session_factory, clock)
    screen = HouseholdScreen(postgres_session_factory, clock=clock)

    reader.next.append(PictureReading("photo", "Dog sticker"))
    sent = _cut_out_jpeg()
    [first] = await pictures.intake(business_id, [(sent, "image/jpeg")])
    done = await pictures.process(business_id, [first], "Add sticker to pinboard")
    assert done.reply == "Put the Dog sticker up on the board. " + KEPT.format("Biscuit and pets")
    assert await pictures.cards(business_id) == []
    [mine] = await pictures.my_stickers(business_id)
    assert mine.title == "Dog sticker"
    assert await store.get(business_id, mine.id, "original") == sent
    png = Image.open(io.BytesIO(await pictures.sticker_image(business_id, mine.id)))
    assert png.format == "PNG" and png.mode == "RGBA"
    # The board's copy: small, outline and shadow drawn on, made once and kept.
    small = await pictures.sticker_image(business_id, mine.id, "board")
    board = Image.open(io.BytesIO(small))
    assert board.format == "WEBP" and board.mode == "RGBA"
    assert max(board.size) <= round(480 * 1.36) + 1
    assert abs(board.width / board.height - png.width / png.height) < 0.03
    assert _alpha(board, (0, 0)) == 0
    assert await store.get(business_id, mine.id, "board") == small
    assert await pictures.sticker_image(business_id, mine.id, "board") == small
    # The picker's copy: the board's, smaller still, made once and kept.
    thumb = await pictures.sticker_image(business_id, mine.id, "thumb")
    tiny = Image.open(io.BytesIO(thumb))
    assert tiny.format == "WEBP" and max(tiny.size) <= 160
    assert await store.get(business_id, mine.id, "thumb") == thumb
    with pytest.raises(PictureError):
        await pictures.sticker_image(business_id, mine.id, "huge")
    layout = await screen.layout(business_id)
    assert [s.kind for s in (layout.stickers or {}).values()] == ["mine:" + mine.id.hex]

    # Texted again: still one in Ours, and no second copy goes up.
    clock.advance(timedelta(minutes=5))
    reader.next.append(PictureReading("photo", "Biscuit"))
    [second] = await pictures.intake(business_id, [(sent, "image/jpeg")])
    done = await pictures.process(business_id, [second], "sticker")
    assert done.reply == (
        "The Dog sticker is already in Ours, so I didn't put up another. "
        "Tap it in Stickers, then Ours, to put it up."
    )
    assert [s.id for s in await pictures.my_stickers(business_id)] == [mine.id]
    assert len((await screen.layout(business_id)).stickers or {}) == 1
    # A sticker kept before exact matching is still found by its kept original.
    async with postgres_session_factory() as session, session.begin():
        legacy = await session.get(HouseholdStickerRecord, mine.id)
        assert legacy is not None
        legacy.digest = "0" * 42
    reader.next.append(PictureReading("photo", "Dog"))
    [legacy_copy] = await pictures.intake(business_id, [(sent, "image/jpeg")])
    done = await pictures.process(business_id, [legacy_copy], "sticker")
    assert done.reply.startswith("The Dog sticker is already in Ours")
    assert len((await screen.layout(business_id)).stickers or {}) == 1
    # Taken down, then texted again: it stays down.
    [up_key] = (await screen.layout(business_id)).stickers or {}
    assert await screen.remove_sticker(business_id, up_key)
    reader.next.append(PictureReading("photo", "Dog"))
    [resent] = await pictures.intake(business_id, [(sent, "image/jpeg")])
    await pictures.process(business_id, [resent], "sticker")
    assert not (await screen.layout(business_id)).stickers

    # Nearly the same picture (other words on the nameplate) is its own sticker.
    reader.next.append(PictureReading("photo", "Just Married boat"))
    [boat] = await pictures.intake(
        business_id, [(_cut_out_jpeg(plate="Just Married"), "image/jpeg")]
    )
    done = await pictures.process(business_id, [boat], "sticker")
    assert done.reply == "Put the Just Married boat sticker up on the board. " + KEPT.format(
        "Other"
    )
    assert len(await pictures.my_stickers(business_id)) == 2
    [boat_mine] = [s for s in await pictures.my_stickers(business_id) if s.id != mine.id]
    await pictures.remove_sticker(business_id, boat_mine.id)
    assert await screen.remove_sticker(
        business_id, next(iter((await screen.layout(business_id)).stickers or {}))
    )
    await screen.add_sticker(business_id, "mine:" + mine.id.hex)

    # A see-through PNG is a sticker without the word.
    clock.advance(timedelta(minutes=1))
    reader.next.append(PictureReading("photo", "Orange ball"))
    [ball] = await pictures.intake(business_id, [(_cut_out_png(), "image/png")])
    done = await pictures.process(business_id, [ball], "")
    assert done.reply == "Put the Orange ball sticker up on the board. " + KEPT.format("Other")

    # Out of Ours; the board copies stay and still show.
    await pictures.remove_sticker(business_id, mine.id)
    assert [s.title for s in await pictures.my_stickers(business_id)] == ["Orange ball sticker"]
    assert len((await screen.layout(business_id)).stickers or {}) == 2
    assert await pictures.sticker_image(business_id, mine.id)
    with pytest.raises(PictureError):
        await pictures.remove_sticker(business_id, mine.id)
    # Texting it once more brings it back to Ours.
    reader.next.append(PictureReading("photo", "Dog"))
    [third] = await pictures.intake(business_id, [(sent, "image/jpeg")])
    done = await pictures.process(business_id, [third], "sticker please")
    assert done.reply == "Put the Dog sticker up on the board. " + KEPT.format("Biscuit and pets")
    assert len(await pictures.my_stickers(business_id)) == 2
    assert len((await screen.layout(business_id)).stickers or {}) == 3
    assert MINE_MAX == 500


def _flag(top: tuple[int, int, int], bottom: tuple[int, int, int]) -> bytes:
    picture = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    draw = ImageDraw.Draw(picture)
    draw.rectangle((20, 20, 279, 99), fill=(*top, 255))
    draw.rectangle((20, 100, 279, 179), fill=(*bottom, 255))
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


def test_look_alikes_stay_apart_and_dark_subjects_stay() -> None:
    cleaner = PillowPictureCleaner()
    poland = cleaner.cut_out(_flag((255, 255, 255), (220, 20, 60)), plain=False)
    indonesia = cleaner.cut_out(_flag((220, 20, 60), (255, 255, 255)), plain=False)
    assert poland is not None and indonesia is not None
    assert poland.digest != indonesia.digest

    picture = Image.new("RGB", (300, 300), (0, 0, 0))
    ImageDraw.Draw(picture).ellipse((60, 60, 240, 240), fill=(0, 0, 128))
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=92)
    navy = cleaner.cut_out(out.getvalue(), plain=True)
    assert navy is not None
    sticker = Image.open(io.BytesIO(navy.png))
    assert _alpha(sticker, (sticker.width // 2, sticker.height // 2)) == 255
    assert _alpha(sticker, (0, 0)) == 0


@pytest.mark.asyncio
async def test_a_picture_pinned_then_called_a_sticker_becomes_one_and_undo_puts_it_back(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 7, 15, 20, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, store, reader = _service(postgres_session_factory, clock)
    screen = HouseholdScreen(postgres_session_factory, clock=clock)

    # The phone's cut-out came alone, so it was pinned as a framed photo.
    reader.next.append(PictureReading("photo", "Child in suspenders"))
    sent = _cut_out_jpeg()
    [child] = await pictures.intake(business_id, [(sent, "image/jpeg")])
    assert (await pictures.process(business_id, [child], "")).reply == (
        "Pinned Child in suspenders on the board."
    )
    clock.advance(timedelta(minutes=2))
    card = await pictures.sticker_candidate(business_id)
    assert card.id == child
    said, made = await pictures.make_sticker(business_id, child)
    assert said == (
        "Took down the framed photo. Put the Child in suspenders sticker up on the board. "
        + KEPT.format("Other")
    )
    assert await pictures.cards(business_id) == []
    [mine] = await pictures.my_stickers(business_id)
    assert await store.get(business_id, mine.id, "original") == sent
    layout = await screen.layout(business_id)
    assert [s.kind for s in (layout.stickers or {}).values()] == ["mine:" + mine.id.hex]
    with pytest.raises(PictureError, match="a sticker already"):
        await pictures.sticker_candidate(business_id)

    # Undo: the sticker comes down and out of Ours, and the photo is back.
    assert await pictures.unmake_sticker(business_id, made) == (
        "Took the sticker down and put the photo back up."
    )
    assert [c.id for c in await pictures.cards(business_id)] == [child]
    assert await pictures.my_stickers(business_id) == []
    assert not (await screen.layout(business_id)).stickers

    # Made again: still one in Ours; an ordinary photo can't be lifted.
    said, _ = await pictures.make_sticker(business_id, child)
    assert said.endswith(KEPT.format("Other"))
    assert len(await pictures.my_stickers(business_id)) == 1
    reader.next.append(PictureReading("photo", "Biscuit at the park"))
    [photo] = await pictures.intake(business_id, [(_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [photo], "")
    with pytest.raises(PictureError, match="couldn't lift the background"):
        await pictures.make_sticker(business_id, photo)
    assert [c.id for c in await pictures.cards(business_id)] == [photo]

    # Only a picture from the last 10 minutes is "that" picture.
    clock.advance(timedelta(minutes=11))
    with pytest.raises(PictureError, match="last few minutes"):
        await pictures.sticker_candidate(business_id)
    assert (await pictures.sticker_candidate(business_id, "Biscuit park")).id == photo

    # A picture that went straight up as a sticker is "that" one, not an older photo.
    reader.next.append(PictureReading("photo", "Bear"))
    [bear] = await pictures.intake(business_id, [(_cut_out_jpeg(shift=30), "image/jpeg")])
    await pictures.process(business_id, [bear], "sticker")
    with pytest.raises(PictureError, match="a sticker already"):
        await pictures.sticker_candidate(business_id)


@pytest.mark.asyncio
async def test_sticker_an_hour_after_the_picture_means_the_last_one_and_says_which(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 7, 15, 20, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    tool = MakeSticker(HouseholdReminders(postgres_session_factory, clock=clock), pictures)
    business: Any = SimpleNamespace(business_id=business_id, timezone="America/Los_Angeles")

    reader.next.append(PictureReading("photo", "Owl"))
    [owl] = await pictures.intake(business_id, [(_cut_out_jpeg(), "image/jpeg")])
    await pictures.process(business_id, [owl], "")
    clock.advance(timedelta(minutes=1))
    reader.next.append(PictureReading("photo", "Child in suspenders"))
    [child] = await pictures.intake(business_id, [(_cut_out_jpeg(shift=30), "image/jpeg")])
    await pictures.process(business_id, [child], "")

    # Within the last few minutes, as before.
    plan = await tool.prepare(business, {"which": None})
    assert plan.arguments == {"card": str(child), "name": "Child in suspenders"}

    # An hour later: the last picture, and the reply says which.
    clock.advance(timedelta(hours=1))
    plan = await tool.prepare(business, {"which": None})
    assert plan.arguments == {"card": str(child), "name": "Child in suspenders", "earlier": True}
    said, made = await tool.apply_now(business, plan.arguments)
    assert said.startswith(
        "Used your last picture, Child in suspenders. Took down the framed photo. "
    )
    # Its photo is down, so the next one back is the owl.
    assert (await tool.prepare(business, {"which": None})).arguments["card"] == str(owl)
    await tool.undo(business, made)

    # A day on, Oma asks which instead of guessing.
    clock.advance(timedelta(days=1))
    with pytest.raises(OwnerChangeRefusedError, match="Which picture"):
        await tool.prepare(business, {"which": None})
    assert (await tool.prepare(business, {"which": "owl"})).arguments["card"] == str(owl)


@pytest.mark.parametrize(
    ("said", "passed_on"),
    [
        ("Got it, it's a sticker!", NOTHING_CHANGED_REPLY),
        ("Got it. What time should I remind you?", "What time should I remind you?"),
        ("I've added it as a sticker.", NOTHING_CHANGED_REPLY),
        ("You have the dentist at 3 PM.", "You have the dentist at 3 PM."),
    ],
)
def test_no_confirmation_without_a_change(said: str, passed_on: str) -> None:
    assert _unconfirmed(said) == passed_on


@pytest.mark.asyncio
async def test_ours_categories_named_moved_renamed_and_dropped(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    clock = Clock(datetime(2026, 12, 7, 9, 50, tzinfo=LA))
    business_id, _ = await _household(postgres_session_factory, clock)
    pictures, _, reader = _service(postgres_session_factory, clock)
    [member, *_] = (await pictures._reminders.names(business_id)).keys()

    # The reader's pick is kept, and the reply says where (and who texted it is kept).
    reader.next.append(PictureReading("photo", "Pizza sticker", category="food"))
    [first] = await pictures.intake(business_id, [(_cut_out_jpeg(), "image/jpeg")])
    done = await pictures.process(business_id, [first], "sticker", added_by=member)
    assert done.reply == "Put the Pizza sticker up on the board. " + KEPT.format("Food")
    assert reader.categories == [
        "Family", "Biscuit and pets", "Food", "Holidays", "Places", "Funny", "Other"
    ]  # fmt: skip
    [pizza] = await pictures.my_stickers(business_id)
    assert pizza.category == "Food"
    async with postgres_session_factory() as session:
        row = await session.get(HouseholdStickerRecord, pizza.id)
        assert row is not None and row.added_by == member

    # A guess that isn't a tab falls back to the name, then Other.
    clock.advance(timedelta(minutes=1))
    reader.next.append(PictureReading("photo", "Biscuit sticker", category="Dogs"))
    [second] = await pictures.intake(business_id, [(_cut_out_png(), "image/png")])
    done = await pictures.process(business_id, [second], "sticker")
    assert done.reply.endswith(KEPT.format("Biscuit and pets"))

    # Moved by name; "pets" means Biscuit and pets; a new name adds a tab before Other.
    assert (await pictures.find_sticker(business_id, "")).title == "Biscuit sticker"
    assert (await pictures.find_sticker(business_id, "the pizza")).id == pizza.id
    assert await pictures.set_category(business_id, pizza.id, "Funny") == "Food"
    assert await pictures.set_category(business_id, pizza.id, "pizza night") == "Funny"
    assert (await pictures.categories(business_id))[-2:] == ["Pizza night", "Other"]

    # Renamed with its stickers; dropped moves them to Other; Other stays.
    moved = await pictures.in_category(business_id, "Pizza night")
    before = await pictures.categories(business_id)
    assert await pictures.rename_category(business_id, "pizza night", "Dinners") == "Dinners"
    assert (await pictures.find_sticker(business_id, "pizza")).category == "Dinners"
    assert await pictures.drop_category(business_id, "Dinners") == "Dinners"
    assert (await pictures.find_sticker(business_id, "pizza")).category == "Other"
    assert len(await pictures.my_stickers(business_id)) == 2
    with pytest.raises(PictureError, match="Other stays"):
        await pictures.drop_category(business_id, "other")

    # Undo puts the tabs and the stickers back.
    await pictures.restore_categories(business_id, before, moved)
    assert await pictures.categories(business_id) == before
    assert (await pictures.find_sticker(business_id, "pizza")).category == "Pizza night"

    # Undoing an add takes away just that tab; one added since by someone else stays.
    listed = await pictures.categories(business_id)
    assert await pictures.add_category(business_id, "Trips") == "Trips"
    assert await pictures.add_category(business_id, "Baseball") == "Baseball"
    await pictures.restore_categories(business_id, listed, {}, "Trips")
    assert await pictures.categories(business_id) == [*listed[:-1], "Baseball", "Other"]
