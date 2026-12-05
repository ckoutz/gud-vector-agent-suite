"""Storage, reading and cleaning for the household cork board pictures.

Picture bytes stay in the tenant's private object storage; nothing here logs
a picture's content, its storage key or the carrier's link to it.
"""

import asyncio
import base64
import io
import json
from collections.abc import Sequence
from datetime import date, time
from typing import Any
from uuid import UUID

import httpx
from PIL import Image, ImageDraw, ImageOps

from gvas.config import OpenAISettings
from gvas.infrastructure.object_storage import R2PictureStore, picture_key
from gvas.scheduling.household.pictures import (
    KINDS,
    Box,
    CleanedPicture,
    PictureError,
    PictureEvent,
    PictureReading,
)

__all__ = ["R2PictureStore", "picture_key"]

SMALL = (480, 720)
LARGE = (1200, 1600)
READ_SIZE = (1600, 1600)
COVER_PAD = 0.01
CROP_PAD = 0.02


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


class PillowPictureCleaner:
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
        if crop is not None:
            w, h = picture.size
            edges = (
                round(max(0.0, crop.x - CROP_PAD) * w),
                round(max(0.0, crop.y - CROP_PAD) * h),
                round(min(1.0, crop.x + crop.w + CROP_PAD) * w),
                round(min(1.0, crop.y + crop.h + CROP_PAD) * h),
            )
            if edges[2] - edges[0] > 1 and edges[3] - edges[1] > 1:
                picture = picture.crop(edges)
        small, _, _ = _jpeg(picture, SMALL)
        large, width, height = _jpeg(picture, LARGE)
        return CleanedPicture(small=small, large=large, width=width, height=height)


READER_PROMPT = """You look at one picture texted to a family's kitchen cork board.
Return JSON only.
- kind: "photo" (an ordinary photo of people, pets or places), "invite"
  (an invitation, flyer or announcement with a date), "mail" (a letter, bill
  or notice) or "doc" (any other document).
- title: 2 to 5 plain words naming it, like "Maya's birthday party",
  "Dentist letter", "Murphy at the beach". No private details, and never the
  place or address (that goes in place). For an invite, always the first
  names of the people it's for or hosting and what it is, like "Shelby and
  Kyle's wedding" or "Maya's 7th birthday"; never a generic title like
  "Wedding celebration" or "Birthday party".
- about: which of these people it is for or about, exactly as written, or ""
  if unclear or the whole family: {people}. The caption, if any, wins.
- event: only for an invite with a readable date. day as YYYY-MM-DD (today is
  {today}; pick the next such date), start and end as HH:MM 24-hour or "",
  place as the full street address as printed (like "45 Oak Street,
  Concord"), else the place's name, or "". rsvp is the RSVP, reply-by or
  sign-up deadline as YYYY-MM-DD, or "". end is the printed end time; if
  none is printed but dinner, a reception or a party follows, a sensible end
  (a wedding or celebration with dinner: 5 hours after start; a dinner: 3
  hours), else "". notes is one short line of what follows or what to bring
  as printed, like "Dinner and dancing to follow", or "". Otherwise all six
  are "".
- card: when the picture shows a card, invitation, flyer, letter or document
  held in a hand or lying on something, the box of its edges as fractions of
  the upright picture (x, y from the top left; w, h). All 0 for photos, or if
  the paper fills the picture or you can't see all its edges.
- cover: for mail and documents, boxes over every account or policy number,
  street address, barcode, QR code, phone number, email, ID or member number,
  signature and amount owed, as fractions of the upright picture (x, y from
  the top left; w, h). Always empty for photos and invites: on an invite the
  date, time, place and address must stay readable.
- unsure: true if it is mail or a document and you can't box every private
  detail with confidence.
- summary: one short line for a text-only card, like "Dentist: cleaning
  Tue Jan 6, 9 AM". No private details."""

_TEXT = {"type": "string"}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "title", "about", "event", "card", "cover", "unsure", "summary"],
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
    )


def _box(raw: Any) -> Box | None:
    try:
        x, y, w, h = (min(1.0, max(0.0, float(raw[k]))) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    return Box(x, y, w, h) if w > 0 and h > 0 else None


class OpenAIPictureReader:
    def __init__(self, settings: OpenAISettings, client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = client

    async def read(
        self, image: bytes, media_type: str, *, caption: str, people: Sequence[str], today: date
    ) -> PictureReading:
        picture = await asyncio.to_thread(_jpeg, _upright(image), READ_SIZE)
        data = base64.b64encode(picture[0]).decode()
        prompt = READER_PROMPT.replace("{people}", ", ".join(people) or "none").replace(
            "{today}", today.isoformat()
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
