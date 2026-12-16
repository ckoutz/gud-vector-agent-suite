"""Storage, reading and cleaning for the household cork board pictures.

Picture bytes stay in the tenant's private object storage; nothing here logs
a picture's content, its storage key or the carrier's link to it.
"""

import asyncio
import base64
import hashlib
import io
import itertools
import json
from collections.abc import Callable, Sequence
from datetime import date, time
from statistics import pstdev
from typing import Any, cast
from uuid import UUID

import httpx
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from gvas.config import OpenAISettings
from gvas.infrastructure.object_storage import R2PictureStore, picture_key
from gvas.scheduling.household.pictures import (
    CATEGORIES,
    KINDS,
    Box,
    CleanedPicture,
    CutOut,
    PictureError,
    PictureEvent,
    PictureReading,
)

__all__ = ["R2PictureStore", "picture_key"]

SMALL = (480, 720)
LARGE = (1200, 1600)
READ_SIZE = (1600, 1600)
COVER_PAD = 0.01
CROP_PAD = 0.08
FIND_SIZE = 320
INSET = 0.025
SOLID = 0.88
#: How far (RGB distance) a pixel may be from the middle of the paper and still be paper.
PAPER_TOLERANCES = (40, 60)
CONTRAST = 40
AROUND = 45
#: Colour change across two pixels (summed over red, green, blue) that counts as an edge.
EDGE_STRONG = 40
#: Share of a side's middle stretch that must be such an edge.
EDGE_SHARE = 0.6


def _otsu(hist: list[int]) -> int:
    total = sum(hist)
    weighted = sum(i * n for i, n in enumerate(hist))
    below = 0
    below_sum = 0.0
    best, cut = -1.0, 128
    for i, n in enumerate(hist):
        below += n
        if not below or below == total:
            continue
        below_sum += i * n
        m0 = below_sum / below
        m1 = (weighted - below_sum) / (total - below)
        spread = below * (total - below) * (m0 - m1) ** 2
        if spread > best:
            best, cut = spread, i
    return cut


def _perspective(
    out: list[tuple[float, float]], into: list[tuple[float, float]]
) -> tuple[float, ...]:
    """Pillow's PERSPECTIVE coefficients taking each ``out`` corner to its ``into`` corner."""

    rows: list[list[float]] = []
    for (x, y), (u, v) in zip(out, into, strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, v])
    n = 8
    for c in range(n):
        pivot = max(range(c, n), key=lambda r: abs(rows[r][c]))
        rows[c], rows[pivot] = rows[pivot], rows[c]
        if abs(rows[c][c]) < 1e-9:
            raise ValueError("corners don't make a shape")
        for r in range(n):
            if r != c:
                f = rows[r][c] / rows[c][c]
                rows[r] = [a - f * b for a, b in zip(rows[r], rows[c], strict=True)]
    return tuple(rows[i][n] / rows[i][i] for i in range(n))


def _surrounded(found: Image.Image, quad: list[tuple[int, int]]) -> bool:
    """Whether just outside each side of the sheet looks like the edge of the picture.

    A dark band printed on the paper (a footer) would otherwise pass for the table.
    """

    rw, rh = found.size
    colours = cast(list[tuple[int, int, int]], list(found.getdata()))
    reach = 0.12 * max(rw, rh)

    def rim(x: int, y: int) -> list[tuple[int, int, int]]:
        """The picture's edge nearest (x, y), so a far-off shadow can't stand in for it."""

        gaps = {"l": x, "r": rw - 1 - x, "t": y, "b": rh - 1 - y}
        side = min(gaps, key=lambda k: gaps[k])
        if side in "lr":
            col = 0 if side == "l" else rw - 1
            lo, hi = max(0, round(y - reach)), min(rh, round(y + reach) + 1)
            return [colours[yy * rw + col] for yy in range(lo, hi, 2)]
        row = 0 if side == "t" else rh - 1
        lo, hi = max(0, round(x - reach)), min(rw, round(x + reach) + 1)
        return [colours[row * rw + xx] for xx in range(lo, hi, 2)]

    step = 0.04 * max(rw, rh)
    for a, b in zip(quad, quad[1:] + quad[:1], strict=True):
        ex, ey = b[0] - a[0], b[1] - a[1]
        size = max(1e-9, (ex * ex + ey * ey) ** 0.5)
        like = 0
        for t in (0.2, 0.35, 0.5, 0.65, 0.8):
            x = round(a[0] + ex * t + ey / size * step)
            y = round(a[1] + ey * t - ex / size * step)
            if not (0 <= x < rw and 0 <= y < rh):
                like += 1
                continue
            c = colours[y * rw + x]
            # Near a colour on the closest stretch of the edge: a shadow across the
            # table still counts as table, a dark footer still doesn't.
            like += any(sum((c[i] - r[i]) ** 2 for i in range(3)) < AROUND**2 for r in rim(x, y))
        if like < 3:
            return False
    return True


def _sheet(
    found: Image.Image, pixels: list[int], mask: list[bool], darker_ok: bool = False
) -> list[tuple[int, int]] | None:
    """The corners of the sheet ``mask`` picks out around the middle, or None.

    ``darker_ok``: the sheet may be darker than what's around it (a dark card
    picked out by its own colour), as long as it differs as much."""

    rw, rh = found.size
    cx, cy = rw // 2, rh // 2
    seen = bytearray(rw * rh)
    inside: list[tuple[int, int]] = []
    edge = {"l": 0, "r": 0, "t": 0, "b": 0}
    # Nearest the middle first; a small patch there (a dark corner of a photo
    # printed on the card) is passed over for the sheet around it.
    for r in range(0, max(rw, rh) * 2 // 5):
        for sx, sy in ((cx + r, cy), (cx - r, cy), (cx, cy + r), (cx, cy - r)):
            if not (0 <= sx < rw and 0 <= sy < rh) or seen[sy * rw + sx] or not mask[sy * rw + sx]:
                continue
            seen[sy * rw + sx] = 1
            stack = [(sx, sy)]
            inside, edge = [], {"l": 0, "r": 0, "t": 0, "b": 0}
            while stack:
                x, y = stack.pop()
                inside.append((x, y))
                edge["l"] += x == 0
                edge["r"] += x == rw - 1
                edge["t"] += y == 0
                edge["b"] += y == rh - 1
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if 0 <= nx < rw and 0 <= ny < rh:
                        k = ny * rw + nx
                        if not seen[k] and mask[k]:
                            seen[k] = 1
                            stack.append((nx, ny))
            if len(inside) >= rw * rh * 0.2:
                break
        else:
            continue
        break
    if not inside:
        return None
    if len(inside) < rw * rh * 0.2:
        return None
    sheet = set(inside)
    for k in range(rw * rh):
        if seen[k] == 1 and (k % rw, k // rw) not in sheet:
            seen[k] = 0
    # A sheet that runs into the edge of the search area isn't separate from the background.
    if max(edge["l"], edge["r"]) > rh * 0.3 or max(edge["t"], edge["b"]) > rw * 0.3:
        return None
    if len(inside) < rw * rh * 0.2:
        return None
    # What's printed on the sheet (a photo, writing) leaves holes in it; they're
    # still the sheet: everything not reachable from the outside without crossing it.
    outside = 0
    stack = [
        (x, y)
        for x, y in [(x, 0) for x in range(rw)] + [(x, rh - 1) for x in range(rw)]
        + [(0, y) for y in range(rh)] + [(rw - 1, y) for y in range(rh)]
        if not seen[y * rw + x]
    ]  # fmt: skip
    for x, y in stack:
        seen[y * rw + x] = 2
    while stack:
        x, y = stack.pop()
        outside += 1
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < rw and 0 <= ny < rh and not seen[ny * rw + nx]:
                seen[ny * rw + nx] = 2
                stack.append((nx, ny))
    # Only for a sheet picked out by its colour; a light sheet keeps the old, stricter test.
    filled = rw * rh - outside if darker_ok else len(inside)
    tl = min(inside, key=lambda p: p[0] + p[1])
    br = max(inside, key=lambda p: p[0] + p[1])
    tr = max(inside, key=lambda p: p[0] - p[1])
    bl = min(inside, key=lambda p: p[0] - p[1])
    quad = [tl, tr, br, bl]
    area = 0.5 * abs(
        sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(quad, quad[1:] + quad[:1], strict=True))
    )
    # Corners picked off a sheet's side (one lying at 45 degrees) make a shape
    # smaller than the sheet itself, so the sheet must fit inside it as well as fill it.
    if not area or not SOLID <= filled / area <= 1 / SOLID**0.5:
        return None
    paper = sum(pixels[y * rw + x] for x, y in inside) / len(inside)
    if darker_ok:
        # Against what's around the sheet only, not what's printed on it.
        around = [pixels[k] for k in range(rw * rh) if seen[k] == 2]
        rest = sum(around) / max(1, len(around))
    else:
        rest = (sum(pixels) - paper * len(inside)) / max(1, rw * rh - len(inside))
    if (abs(paper - rest) if darker_ok else paper - rest) < CONTRAST:
        return None
    if not _surrounded(found, quad):
        return None
    return quad


def _edges(
    found: Image.Image, box: tuple[float, float, float, float]
) -> list[tuple[int, int]] | None:
    """The sheet's corners from its four straight edges near the sides of ``box``, or None.

    For paper that doesn't stand out by brightness or one plain colour (a dark
    card on a brown table, a card with a photo on it): each side is the
    strongest straight colour change near that side of where the paper was
    seen, running along most of it.
    """

    rw, rh = found.size
    rgb = cast(
        list[tuple[int, int, int]], list(found.filter(ImageFilter.GaussianBlur(1)).getdata())
    )
    bx0, by0, bx1, by1 = box
    slopes = [i / 100 for i in range(-25, 26)]

    def side(across: bool, at: float, lo: float, hi: float, out: int) -> tuple[float, float] | None:
        """(offset, slope) of the line near ``at`` (a row if ``across``, else a column).

        Of the strong ones, the outermost (``out``: -1 up or left, 1 down or right),
        so a frame printed just inside the card's edge isn't taken for it."""

        size, length = (rh, rw) if across else (rw, rh)
        lo, hi = max(0.0, lo), min(length - 1.0, hi)
        mid = (lo + hi) / 2
        steps = range(round(lo + 0.2 * (hi - lo)), round(hi - 0.2 * (hi - lo)), 2)
        if len(steps) < 5:
            return None
        band = round(0.08 * size)
        lines: list[tuple[int, int, float, float]] = []
        for c in range(round(at) - band, round(at) + band + 1):
            for s in slopes:
                total = hits = 0
                for t in steps:
                    u = round(c + s * (t - mid))
                    if not 1 <= u < size - 1:
                        break
                    a, b = (
                        ((u - 1) * rw + t, (u + 1) * rw + t)
                        if across
                        else (t * rw + u - 1, t * rw + u + 1)
                    )
                    p, q = rgb[a], rgb[b]
                    g = abs(p[0] - q[0]) + abs(p[1] - q[1]) + abs(p[2] - q[2])
                    total += min(g, 150)
                    hits += g >= EDGE_STRONG
                else:
                    if hits >= EDGE_SHARE * len(steps):
                        lines.append((total, c, c - s * mid, s))
        if not lines:
            return None
        strong = max(line[0] for line in lines) * 0.75
        _, _, offset, slope = max(
            (ln for ln in lines if ln[0] >= strong), key=lambda ln: (ln[1] * out, ln[0])
        )
        return offset, slope

    t = side(True, by0, bx0, bx1, -1)
    b = side(True, by1, bx0, bx1, 1)
    lft = side(False, bx0, by0, by1, -1)
    rgt = side(False, bx1, by0, by1, 1)
    if not (t and b and lft and rgt):
        return None

    def meet(row: tuple[float, float], col: tuple[float, float]) -> tuple[int, int] | None:
        # y = row0 + row1 * x and x = col0 + col1 * y
        d = 1 - row[1] * col[1]
        if abs(d) < 1e-6:
            return None
        x = (col[0] + col[1] * row[0]) / d
        return round(x), round(row[0] + row[1] * x)

    quad = [meet(t, lft), meet(t, rgt), meet(b, rgt), meet(b, lft)]
    if any(q is None or not (-2 <= q[0] <= rw + 1 and -2 <= q[1] <= rh + 1) for q in quad):
        return None
    corners = cast(list[tuple[int, int]], quad)
    pairs = zip(corners, corners[1:] + corners[:1], strict=True)
    area = 0.5 * abs(sum(a[0] * c[1] - c[0] * a[1] for a, c in pairs))
    if area < rw * rh * 0.2:
        return None
    return corners


def _flatten(picture: Image.Image, near: Box) -> Image.Image | None:
    """The paper inside ``near``, cut along its own four corners and made upright.

    None unless the corners are found with confidence: a light sheet that
    stands out from what's around it and fills the shape its corners make.
    """

    w, h = picture.size
    left = max(0.0, near.x - CROP_PAD) * w
    top = max(0.0, near.y - CROP_PAD) * h
    right = min(1.0, near.x + near.w + CROP_PAD) * w
    bottom = min(1.0, near.y + near.h + CROP_PAD) * h
    if right - left < 40 or bottom - top < 40:
        return None
    found = picture.crop((round(left), round(top), round(right), round(bottom))).convert("RGB")
    scale = FIND_SIZE / max(found.size)
    found = found.resize((max(1, round(found.width * scale)), max(1, round(found.height * scale))))
    region = found.convert("L")
    rw, rh = region.size
    pixels = list(region.getdata())
    cut = _otsu(region.histogram())
    rgb = list(found.getdata())
    patch = [
        rgb[y * rw + x]
        for y in range(max(0, rh // 2 - 5), min(rh, rh // 2 + 6))
        for x in range(max(0, rw // 2 - 5), min(rw, rw // 2 + 6))
    ]
    # The paper's colour: in the middle, or (a card with a photo printed in the
    # middle) in a ring between the middle and the edge of the search area.
    ring = [
        rgb[y * rw + x]
        for y in range(0, rh, 2)
        for x in range(0, rw, 2)
        if 0.25 <= max(abs(x - rw / 2) / rw, abs(y - rh / 2) / rh) <= 0.33
    ]
    colours = [
        [sorted(c[i] for c in near)[len(near) // 2] for i in range(3)] for near in (patch, ring)
    ]
    # Light-against-dark first; then only what's the paper's own colour, so a
    # hand or a pale wall touching the card doesn't count as part of it, and a
    # dark or coloured card still stands out from a table of another colour.
    masks = [([v > cut for v in pixels], False)] + [
        ([sum((a - b) ** 2 for a, b in zip(c, colour, strict=True)) <= tol**2 for c in rgb], True)
        for colour in colours
        for tol in PAPER_TOLERANCES
    ]
    quad = next((q for m, dark in masks if (q := _sheet(found, pixels, m, dark)) is not None), None)
    if quad is None:
        box = (
            (near.x * w - left) * scale,
            (near.y * h - top) * scale,
            ((near.x + near.w) * w - left) * scale,
            ((near.y + near.h) * h - top) * scale,
        )
        quad = _edges(found, box)
        if quad is not None and not _surrounded(found, quad):
            quad = None
    if quad is None:
        return None
    mx = sum(p[0] for p in quad) / 4
    my = sum(p[1] for p in quad) / 4
    corners = [
        (left + (x + (mx - x) * INSET) / scale, top + (y + (my - y) * INSET) / scale)
        for x, y in quad
    ]

    def length(a: tuple[float, float], b: tuple[float, float]) -> float:
        return float(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5)

    c_tl, c_tr, c_br, c_bl = corners
    out_w = round((length(c_tl, c_tr) + length(c_bl, c_br)) / 2)
    out_h = round((length(c_tl, c_bl) + length(c_tr, c_br)) / 2)
    if out_w < 40 or out_h < 40:
        return None
    try:
        warp = _perspective(
            [(0, 0), (out_w, 0), (out_w, out_h), (0, out_h)], [c_tl, c_tr, c_br, c_bl]
        )
    except ValueError:
        return None
    return picture.transform(
        (out_w, out_h),
        Image.Transform.PERSPECTIVE,
        warp,
        resample=Image.Resampling.BICUBIC,
    )


class InMemoryPictureStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(
        self, business_id: UUID, picture_id: UUID, name: str, content: bytes, media_type: str
    ) -> None:
        self.objects[picture_key(business_id, picture_id, name)] = content

    async def get(self, business_id: UUID, picture_id: UUID, name: str) -> bytes:
        try:
            return self.objects[picture_key(business_id, picture_id, name)]
        except KeyError as error:
            raise PictureError("No such picture.") from error

    async def delete(self, business_id: UUID, picture_id: UUID, names: Sequence[str]) -> None:
        for name in names:
            self.objects.pop(picture_key(business_id, picture_id, name), None)


# 40 megapixels; carriers send far smaller. Checked before decoding.
MAX_PIXELS = 40_000_000


def _upright(image: bytes) -> Image.Image:
    try:
        opened = Image.open(io.BytesIO(image))
        if opened.width * opened.height > MAX_PIXELS:
            raise PictureError("That picture is too big.")
        opened.draft("RGB", (2400, 2400))
        opened.load()
    except (OSError, Image.DecompressionBombError) as error:
        raise PictureError("That isn't a picture I can open.") from error
    return ImageOps.exif_transpose(opened).convert("RGB")


def _jpeg(picture: Image.Image, size: tuple[int, int]) -> tuple[bytes, int, int]:
    copy = picture.copy()
    copy.thumbnail(size, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    # Saved without exif/icc/xmp: no GPS, camera or date metadata survives.
    copy.save(out, format="JPEG", quality=80, optimize=True, progressive=True)
    return out.getvalue(), copy.width, copy.height


#: A sticker's longest side once cut out.
STICKER_SIDE = 600
# The board's copy of a sticker: its long side, and the room left on every side
# (a share of each side) for the outline and shadow drawn on it.
BOARD_STICKER_SIDE = 480
BOARD_STICKER_MARGIN = 0.18
#: The sticker picker's copy: the board's, this small, so a tab of Ours loads fast.
THUMB_STICKER_SIDE = 160
#: How far (brightness) from the plain background a pixel may be and still be background.
PLAIN_NEAR = 18
#: Along the edges: how near the background colour counts, the share of the edge
#: a colour other than black or white must cover, and how little it may vary
#: (a subject in one colour along an edge, like a blue shirt, never covers it all).
RING_NEAR = 24
RING_SHARE = 0.9
RING_SPREAD = 12


def _opened(image: bytes) -> Image.Image:
    try:
        opened = Image.open(io.BytesIO(image))
        if opened.width * opened.height > MAX_PIXELS:
            raise PictureError("That picture is too big.")
        opened.load()
    except (OSError, Image.DecompressionBombError) as error:
        raise PictureError("That isn't a picture I can open.") from error
    return ImageOps.exif_transpose(opened)


def _median(colours: Sequence[tuple[int, int, int]]) -> tuple[int, int, int]:
    return cast(
        tuple[int, int, int],
        tuple(sorted(c[i] for c in colours)[len(colours) // 2] for i in range(3)),
    )


def _apart(c: tuple[int, int, int], d: tuple[int, int, int]) -> int:
    return max(abs(a - b) for a, b in zip(c, d, strict=True))


def _checkerboard(
    sides: list[list[tuple[int, int, int]]], fine: list[list[tuple[int, int, int]]]
) -> list[tuple[int, int, int]] | None:
    """Two greys taking turns in even steps along the edges (a fake see-through
    grid), from samples every few pixels and every pixel (fine)."""

    colours = [c for side in sides for c in side]
    greys = [c for c in colours if max(c) - min(c) <= 16]
    if len(greys) < RING_SHARE * len(colours):
        return None
    shade = sorted(sum(c) for c in greys)
    middle = (shade[0] + shade[-1]) / 2
    pair = [[c for c in greys if sum(c) < middle], [c for c in greys if sum(c) >= middle]]
    if min(len(g) for g in pair) < 0.2 * len(colours):
        return None
    tiles = [_median(g) for g in pair]
    if _apart(tiles[0], tiles[1]) <= PLAIN_NEAR or any(
        sum(_apart(c, t) <= RING_NEAR for c in g) < 0.75 * len(g)
        for g, t in zip(pair, tiles, strict=True)
    ):
        return None
    # Tiles take turns in even steps; a grey subject touching a white edge doesn't.
    # The runs at each side's ends are cut by the crop, and a pixel or two is a seam.
    runs: list[int] = []
    for side in fine:
        steps = [len(list(run)) for _, run in itertools.groupby(sum(c) < middle for c in side)]
        runs += [n for n in steps[1:-1] if n > 2]
    if len(runs) < 6:
        return None
    # Most runs a tile long; a subject crossing an edge is one long run.
    tile = sorted(runs)[len(runs) // 2]
    even = sum(tile / 1.5 - 1 <= n <= tile * 1.5 + 1 for n in runs)
    return tiles if even >= 0.75 * len(runs) else None


def _edge_backgrounds(
    sides: list[list[tuple[int, int, int]]], fine: list[list[tuple[int, int, int]]]
) -> list[tuple[int, int, int]] | None:
    """The background colour(s) along a picture's edges: two greys taking turns (a
    fake checkerboard); black or white on most of the edge (a phone's flattened
    cut-out); or any one flat colour on nearly all of it (charcoal, grey, tan).
    None when the edge is the subject or too busy to tell."""

    tiles = _checkerboard(sides, fine)
    if tiles is not None:
        return tiles
    colours = [c for side in sides for c in side]
    plain = _median(colours)
    near = [c for c in colours if _apart(c, plain) <= RING_NEAR]
    if max(plain) <= 40 or min(plain) >= 215:
        return [plain] if len(near) >= 0.6 * len(colours) else None
    if len(near) >= RING_SHARE * len(colours) and all(
        pstdev(c[i] for c in near) <= RING_SPREAD for i in range(3)
    ):
        return [plain]
    return None


def _plain_background(picture: Image.Image) -> Image.Image | None:
    """Where the picture is its plain background reaching in from its edges (a
    cut-out whose transparency was lost, or an AI picture on one flat colour):
    255 there. Only what joins the edges goes, so dark eyes or windows stay."""

    w, h = picture.size
    sides = [[(x, y) for x in range(0, w, 4)] for y in (0, h - 1)]
    sides += [[(x, y) for y in range(0, h, 4)] for x in (0, w - 1)]
    edge = [xy for side in sides for xy in side]
    rows = [[(x, y) for x in range(w)] for y in (0, h - 1)]
    rows += [[(x, y) for y in range(h)] for x in (0, w - 1)]
    backgrounds = _edge_backgrounds(
        [[cast(tuple[int, int, int], picture.getpixel(xy)) for xy in side] for side in sides],
        [[cast(tuple[int, int, int], picture.getpixel(xy)) for xy in side] for side in rows],
    )
    if backgrounds is None:
        return None
    plain = backgrounds[0]
    wide = len(backgrounds) > 1 or 40 < max(plain) and min(plain) < 215
    far: Image.Image | None = None
    for colour in backgrounds:
        # The largest channel difference, so a navy or dark red subject on black stays.
        dr, dg, db = ImageChops.difference(picture, Image.new("RGB", picture.size, colour)).split()
        apart = ImageChops.lighter(ImageChops.lighter(dr, dg), db)
        far = apart if far is None else ImageChops.darker(far, apart)
    assert far is not None
    flat = far.point(lambda v: 255 if v <= PLAIN_NEAR else 0)
    if len(backgrounds) == 2:
        # A blend of the two tiles where a resize softened their seams: grey,
        # between the two shades, and right beside a tile (so a grey subject stays).
        r, g, b = picture.split()
        lo, hi = (tuple(f(t[i] for t in backgrounds) for i in range(3)) for f in (min, max))
        bands = [
            band.point(lambda v, a=a, z=z: 255 if a - PLAIN_NEAR <= v <= z + PLAIN_NEAR else 0)
            for band, a, z in zip((r, g, b), lo, hi, strict=True)
        ]
        tint = ImageChops.difference(
            ImageChops.lighter(ImageChops.lighter(r, g), b),
            ImageChops.darker(ImageChops.darker(r, g), b),
        ).point(lambda v: 255 if v <= PLAIN_NEAR else 0)
        seam = ImageChops.darker(
            ImageChops.darker(bands[0], bands[1]), ImageChops.darker(bands[2], tint)
        )
        seam = ImageChops.darker(seam, flat.filter(ImageFilter.MaxFilter(5)))
        flat = ImageChops.lighter(flat, seam)
    for xy in edge:
        if flat.getpixel(xy) == 255:
            ImageDraw.floodfill(flat, xy, 128)
    outside = flat.point(lambda v: 255 if v == 128 else 0)
    share = outside.histogram()[255] / (w * h)
    if not 0.05 <= share <= 0.95:
        return None
    if not wide:
        return outside
    # Only on the wider lift, so stickers already in Ours still match exactly.
    return ImageOps.invert(_without_specks(ImageOps.invert(outside)))


def _without_specks(alpha: Image.Image) -> Image.Image:
    """Drops tiny islands left after lifting a background (a maker's sparkle mark
    in a corner), so the sticker is cut to its subject."""

    scale = 96 / max(alpha.size)
    w, h = max(1, round(alpha.width * scale)), max(1, round(alpha.height * scale))
    small = alpha.resize((w, h), Image.Resampling.BOX).point(lambda a: 255 if a >= 32 else 0)
    seen = bytearray(w * h)
    pixels = small.tobytes()
    islands: list[list[int]] = []
    for start in range(w * h):
        if seen[start] or not pixels[start]:
            continue
        seen[start] = 1
        island, todo = [], [start]
        while todo:
            at = todo.pop()
            island.append(at)
            x, y = at % w, at // w
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                n = ny * w + nx
                if 0 <= nx < w and 0 <= ny < h and not seen[n] and pixels[n]:
                    seen[n] = 1
                    todo.append(n)
        islands.append(island)
    total = sum(len(i) for i in islands)
    specks = [i for i in islands if len(i) < 0.01 * total]
    if not specks or len(specks) == len(islands):
        return alpha
    drop = bytearray(w * h)
    for island in specks:
        for at in island:
            drop[at] = 255
    mask = Image.frombytes("L", (w, h), bytes(drop)).resize(alpha.size, Image.Resampling.NEAREST)
    return ImageChops.subtract(alpha, mask.filter(ImageFilter.MaxFilter(5)))


def _sticker_outline(alpha: Image.Image, radius: int) -> Image.Image:
    """Take the square maximum as two line maxima to avoid ranking a square per pixel."""
    w, h = alpha.size
    horizontal = alpha
    for dx in range(-radius, radius + 1):
        if dx:
            horizontal = ImageChops.lighter(horizontal, alpha.crop((dx, 0, w + dx, h)))
    outline = horizontal
    for dy in range(-radius, radius + 1):
        if dy:
            outline = ImageChops.lighter(outline, horizontal.crop((0, dy, w, h + dy)))
    return outline


class PillowPictureCleaner:
    def thumb_sticker(self, board: bytes) -> bytes:
        small = _opened(board).convert("RGBA")
        small.thumbnail((THUMB_STICKER_SIDE, THUMB_STICKER_SIDE), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        small.save(out, "WEBP", quality=80, method=4)
        return out.getvalue()

    def board_sticker(self, png: bytes) -> bytes:
        subject = _opened(png).convert("RGBA")
        subject.thumbnail((BOARD_STICKER_SIDE, BOARD_STICKER_SIDE), Image.Resampling.LANCZOS)
        w, h = subject.size
        side = max(w, h)
        mx, my = round(w * BOARD_STICKER_MARGIN), round(h * BOARD_STICKER_MARGIN)
        size = (w + 2 * mx, h + 2 * my)
        alpha = Image.new("L", size, 0)
        alpha.paste(subject.getchannel("A"), (mx, my))
        # Sized to the sticker, so they look the same at any size on the board.
        radius = max(2, round(side * 0.012))
        outline = _sticker_outline(alpha, radius).filter(ImageFilter.GaussianBlur(0.8))
        shadow = Image.new("L", size, 0)
        shadow.paste(outline, (0, round(side * 0.03)))
        shadow = shadow.filter(ImageFilter.GaussianBlur(side * 0.02)).point(lambda v: v * 35 // 100)
        board = Image.new("RGBA", size, (0, 0, 0, 0))
        board.paste((0, 0, 0, 255), (0, 0), shadow)
        white = Image.new("RGBA", size, "white")
        white.putalpha(outline)
        board = Image.alpha_composite(board, white)
        placed = Image.new("RGBA", size, (0, 0, 0, 0))
        placed.paste(subject, (mx, my))
        board = Image.alpha_composite(board, placed)
        out = io.BytesIO()
        board.save(out, "WEBP", quality=82, method=4)
        return out.getvalue()

    def cut_out(self, image: bytes, *, plain: bool) -> CutOut | None:
        picture = _opened(image).convert("RGBA")
        alpha = picture.getchannel("A")
        clear = sum(alpha.histogram()[:16]) / (picture.width * picture.height)
        if clear < 0.02:
            if not plain:
                return None
            outside = _plain_background(picture.convert("RGB"))
            if outside is None:
                return None
            # A pixel in from the edge, softened, so no dark rim is left round the subject.
            alpha = ImageOps.invert(outside).filter(ImageFilter.MinFilter(3))
            picture.putalpha(alpha.filter(ImageFilter.GaussianBlur(0.8)))
        box = picture.getchannel("A").point(lambda a: 255 if a >= 16 else 0).getbbox()
        if box is None:
            return None
        picture = picture.crop(box)
        picture.thumbnail((STICKER_SIDE, STICKER_SIDE), Image.Resampling.LANCZOS)
        # Its exact pixels: only the same picture (resent, or re-saved without a change
        # to a pixel) is the same sticker; anything edited, however slightly, is its own.
        digest = hashlib.sha256(
            f"{picture.width}x{picture.height}:".encode() + picture.tobytes()
        ).hexdigest()
        out = io.BytesIO()
        picture.save(out, format="PNG", optimize=True)
        return CutOut(out.getvalue(), picture.width, picture.height, digest)

    def clean(self, image: bytes, cover: Sequence[Box], crop: Box | None = None) -> CleanedPicture:
        picture = _upright(image)
        if cover:
            draw = ImageDraw.Draw(picture)
            w, h = picture.size
            for box in cover:
                x0 = max(0.0, box.x - COVER_PAD) * w
                y0 = max(0.0, box.y - COVER_PAD) * h
                x1 = min(1.0, box.x + box.w + COVER_PAD) * w
                y1 = min(1.0, box.y + box.h + COVER_PAD) * h
                if x1 > x0 and y1 > y0:
                    draw.rectangle((x0, y0, x1, y1), fill=(20, 20, 20))
        flat = _flatten(picture, crop) if crop is not None else None
        if flat is not None:
            picture = flat
        small, _, _ = _jpeg(picture, SMALL)
        large, width, height = _jpeg(picture, LARGE)
        return CleanedPicture(
            small=small, large=large, width=width, height=height, paper=flat is not None
        )


READER_PROMPT = """You look at one picture texted to a family's kitchen cork board.
Return JSON only.
- kind: "photo" (an ordinary photo of people, pets or places), "invite"
  (an invitation, flyer or announcement with a date), "mail" (a letter, bill
  or notice) or "doc" (any other document).
- title: 2 to 5 plain words naming it, like "Maya's birthday party",
  "Dentist letter", "Biscuit at the beach". No private details, and never the
  place or address (that goes in place). For an invite, always the first
  names of the people it's for or hosting and what it is, like "Shelby and
  Kyle's wedding" or "Maya's 7th birthday"; never a generic title like
  "Wedding celebration" or "Birthday party".
- about: which of these people it is for or about, exactly as written, or ""
  if unclear or the whole family: {people}. The caption, if any, wins.
- event: only for an invite with a readable date. day as YYYY-MM-DD (today is
  {today}; pick the next such date), start and end as HH:MM 24-hour or "",
  place as the full street address as printed (like "45 Oak Street,
  Springfield"), else the place's name, or "". rsvp is the RSVP, reply-by or
  sign-up deadline as YYYY-MM-DD, or "". end is the printed end time; if
  none is printed but dinner, a reception or a party follows, a sensible end
  (a wedding or celebration with dinner: 5 hours after start; a dinner: 3
  hours), else "". notes is one short line of what follows or what to bring
  as printed, like "Dinner and dancing to follow", or "". Otherwise all six
  are "".
- card: when the picture shows a card, invitation, flyer, letter or document
  held in a hand or lying on something, the box of its edges as fractions of
  the upright picture (x, y from the top left; w, h). All 0 for photos, or if
  the paper fills the picture (a saved or screenshotted card whose own printed
  border runs to the edges; never box a panel or frame printed on the card)
  or you can't see all its edges.
- cover: always empty. Nothing on any picture is ever covered.
- unsure: always false.
- summary: one short line for a text-only card, like "Dentist: cleaning
  Tue Jan 6, 9 AM". No private details.
- category: the one of these sticker categories it fits best, exactly as
  written: {categories}. The family's dog is Biscuit. "Other" when none
  fits."""

_TEXT = {"type": "string"}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "kind",
        "title",
        "about",
        "event",
        "card",
        "cover",
        "unsure",
        "summary",
        "category",
    ],
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "title": _TEXT,
        "about": _TEXT,
        "event": {
            "type": "object",
            "additionalProperties": False,
            "required": ["day", "start", "end", "place", "rsvp", "notes"],
            "properties": {k: _TEXT for k in ("day", "start", "end", "place", "rsvp", "notes")},
        },
        "card": {
            "type": "object",
            "additionalProperties": False,
            "required": ["x", "y", "w", "h"],
            "properties": {k: {"type": "number"} for k in ("x", "y", "w", "h")},
        },
        "cover": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["x", "y", "w", "h"],
                "properties": {k: {"type": "number"} for k in ("x", "y", "w", "h")},
            },
        },
        "unsure": {"type": "boolean"},
        "summary": _TEXT,
        "category": _TEXT,
    },
}


def _clock_time(text: str) -> time | None:
    try:
        return time.fromisoformat(text) if text else None
    except ValueError:
        return None


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def reading_of(payload: dict[str, Any]) -> PictureReading:
    kind = str(payload.get("kind") or "photo")
    event_data = payload.get("event") or {}
    event = None
    try:
        day = date.fromisoformat(str(event_data.get("day") or ""))
    except ValueError:
        day = None
    if day is not None:
        event = PictureEvent(
            day=day,
            start=_clock_time(str(event_data.get("start") or "")),
            end=_clock_time(str(event_data.get("end") or "")),
            place=" ".join(str(event_data.get("place") or "").split())[:120],
            rsvp=_day(str(event_data.get("rsvp") or "")),
            notes=" ".join(str(event_data.get("notes") or "").split())[:200],
        )
    cover = []
    for raw in payload.get("cover") or []:
        try:
            box = Box(*(min(1.0, max(0.0, float(raw[k]))) for k in ("x", "y", "w", "h")))
        except (KeyError, TypeError, ValueError):
            continue
        if box.w > 0 and box.h > 0:
            cover.append(box)
    return PictureReading(
        kind=kind if kind in KINDS else "photo",
        title=str(payload.get("title") or ""),
        about=str(payload.get("about") or ""),
        event=event,
        cover=tuple(cover),
        unsure=bool(payload.get("unsure")),
        summary=str(payload.get("summary") or ""),
        crop=_box(payload.get("card")),
        category=" ".join(str(payload.get("category") or "").split())[:40],
    )


def _box(raw: Any) -> Box | None:
    try:
        x, y, w, h = (min(1.0, max(0.0, float(raw[k]))) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    return Box(x, y, w, h) if w > 0 and h > 0 else None


class OpenAIPictureReader:
    def __init__(
        self, settings: OpenAISettings, client: httpx.AsyncClient, *, prompt: str = READER_PROMPT
    ) -> None:
        self._settings = settings
        self._client = client
        self._prompt = prompt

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
    ) -> PictureReading:
        picture = await asyncio.to_thread(_jpeg, _upright(image), READ_SIZE)
        data = base64.b64encode(picture[0]).decode()
        prompt = (
            (self._prompt if say is None else say(self._prompt))
            .replace("{people}", ", ".join(people) or "none")
            .replace("{today}", today.isoformat())
            .replace("{categories}", ", ".join(f'"{c}"' for c in categories))
        )
        body = {
            "model": self._settings.review_model,
            "messages": [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"Caption: {caption.strip() or '(none)'}"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{data}",
                                "detail": "high",
                            },
                        },
                    ],
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "picture_card", "strict": True, "schema": SCHEMA},
            },
        }
        try:
            response = await self._client.post(
                f"{self._settings.api_base_url}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {self._settings.api_key}"},
                timeout=self._settings.timeout_seconds,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            return reading_of(json.loads(content))
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            raise PictureError("Couldn't read the picture.") from error
