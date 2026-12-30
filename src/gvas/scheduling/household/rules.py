"""The one place that says which all-day events are blocks. The display
reads titles with ``block_kind``; anything that later creates events by text
writes them with ``block_title`` so the two always agree."""

import re

VACATION = "vacation"
WORKING = "working"
_PREFIXES = {VACATION: "Vacation", WORKING: "Working"}
# "Work", "Worked: nights", "Shift on Christmas" and "Work trip" count;
# "Workout", "Work dinner" and a project ("Work on the deck", "Worked on
# the deck") don't.
_WORK = re.compile(r"(?:shift|(?:worked|work)(?!\s+(?:dinner|on)\b))\b")


def is_work_title(title: str) -> bool:
    """A title that reads as time at work: it starts with "Working" (as
    always), or with the whole word work, worked or shift."""

    folded = title.strip().casefold()
    return folded.startswith(WORKING) or bool(_WORK.match(folded))


def block_kind(title: str, *, all_day: bool, work_blocks: bool) -> str | None:
    """``vacation`` for an all-day event whose title starts with "Vacation",
    ``working`` for a work title (``is_work_title``) on a member who has work
    blocks, else None (a plain label). Case doesn't matter."""

    if not all_day:
        return None
    folded = title.strip().casefold()
    if folded.startswith(VACATION):
        return VACATION
    if work_blocks and is_work_title(title):
        return WORKING
    return None


def block_title(kind: str, detail: str = "") -> str:
    """The title that ``block_kind`` reads back as ``kind``."""

    prefix = _PREFIXES[kind]
    detail = detail.strip()
    return f"{prefix}: {detail}" if detail else prefix
