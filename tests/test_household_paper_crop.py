from io import BytesIO

from PIL import Image, ImageDraw, ImageStat

from gvas.infrastructure.household_pictures import CleanedPicture, PillowPictureCleaner
from gvas.scheduling.household.pictures import Box

CARD = [(300, 150), (880, 190), (860, 780), (280, 740)]


def _photo(background: tuple[int, int, int]) -> bytes:
    img = Image.new("RGB", (1200, 900), background)
    draw = ImageDraw.Draw(img)
    draw.polygon(CARD, fill=(245, 238, 220))
    draw.text((420, 400), "Shelby and Kyle", fill=(60, 50, 40))
    draw.ellipse((200, 420, 296, 540), fill=(150, 105, 85))  # a thumb at the left edge
    out = BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


ROUGH = Box(x=0.2, y=0.14, w=0.56, h=0.76)


def test_paper_on_a_dark_table_is_cut_tight_and_upright() -> None:
    clean = PillowPictureCleaner().clean(_photo((70, 45, 30)), [], ROUGH)

    assert clean.paper
    big = Image.open(BytesIO(clean.large)).convert("L")
    assert 0.9 < big.height / big.width < 1.15
    w, h = big.size
    for strip in ((0, 0, w, 4), (0, h - 4, w, h), (0, 0, 4, h), (w - 4, 0, w, h)):
        assert ImageStat.Stat(big.crop(strip)).mean[0] > 200


def test_unsure_edges_keep_the_full_photo() -> None:
    clean = PillowPictureCleaner().clean(_photo((235, 232, 225)), [], ROUGH)

    assert not clean.paper
    assert (
        clean.width / clean.height == 1200 / 900 or abs(clean.width / clean.height - 4 / 3) < 0.01
    )


def _card(points: list[tuple[int, int]], footer: bool = False) -> bytes:
    img = Image.new("RGB", (1200, 900), (70, 45, 30))
    draw = ImageDraw.Draw(img)
    draw.polygon(points, fill=(245, 238, 220))
    if footer:
        draw.rectangle((300, 600, 900, 780), fill=(25, 35, 90))
    out = BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


def _whole_card_with_its_footer(clean: CleanedPicture) -> None:
    """Either the full photo, or the whole card: never the light part without its footer."""

    if not clean.paper:
        return
    assert abs(clean.width / clean.height - 600 / 630) < 0.05
    big = Image.open(BytesIO(clean.large)).convert("L")
    assert ImageStat.Stat(big.crop((0, big.height - 20, big.width, big.height))).mean[0] < 90


def test_a_page_at_45_degrees_keeps_the_full_photo() -> None:
    diamond = [(600, 150), (900, 450), (600, 750), (300, 450)]
    clean = PillowPictureCleaner().clean(_card(diamond), [], Box(x=0.22, y=0.14, w=0.56, h=0.72))

    assert not clean.paper


def test_a_dark_printed_footer_is_kept_on_the_card() -> None:
    sheet = [(300, 150), (900, 150), (900, 780), (300, 780)]
    clean = PillowPictureCleaner().clean(
        _card(sheet, footer=True), [], Box(x=0.23, y=0.14, w=0.54, h=0.76)
    )

    _whole_card_with_its_footer(clean)


def test_a_plain_upright_sheet_is_flattened_to_its_shape() -> None:
    sheet = [(300, 150), (900, 150), (900, 780), (300, 780)]
    clean = PillowPictureCleaner().clean(_card(sheet), [], Box(x=0.23, y=0.14, w=0.54, h=0.76))

    assert clean.paper
    assert abs(clean.width / clean.height - 600 / 630) < 0.05


def test_a_shadow_across_the_table_still_flattens() -> None:
    img = Image.new("RGB", (1200, 900), (110, 80, 55))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 1200, 450), fill=(40, 28, 18))
    draw.polygon([(300, 150), (900, 150), (900, 780), (300, 780)], fill=(245, 238, 220))
    out = BytesIO()
    img.save(out, "JPEG", quality=92)
    clean = PillowPictureCleaner().clean(out.getvalue(), [], Box(x=0.23, y=0.14, w=0.54, h=0.76))

    assert clean.paper


def test_a_footer_matching_a_far_shadow_is_kept_on_the_card() -> None:
    img = Image.new("RGB", (1200, 900), (110, 80, 55))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 1200, 120), fill=(25, 35, 90))
    draw.polygon([(300, 150), (900, 150), (900, 780), (300, 780)], fill=(245, 238, 220))
    draw.rectangle((300, 600, 900, 780), fill=(25, 35, 90))
    out = BytesIO()
    img.save(out, "JPEG", quality=92)
    clean = PillowPictureCleaner().clean(out.getvalue(), [], Box(x=0.23, y=0.14, w=0.54, h=0.76))

    _whole_card_with_its_footer(clean)
