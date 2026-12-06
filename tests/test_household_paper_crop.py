from io import BytesIO

from PIL import Image, ImageDraw, ImageStat

from gvas.infrastructure.household_pictures import PillowPictureCleaner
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
