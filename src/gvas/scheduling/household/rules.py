"""The one place that says which all-day events are blocks. The display
reads titles with ``block_kind``; anything that later creates events by text
writes them with ``block_title`` so the two always agree."""

VACATION = "vacation"
WORKING = "working"
_PREFIXES = {VACATION: "Vacation", WORKING: "Working"}


def block_kind(title: str, *, all_day: bool, work_blocks: bool) -> str | None:
    """``vacation`` for an all-day event whose title starts with "Vacation",
    ``working`` for one starting with "Working" on a member who has work
    blocks, else None (a plain label). Case doesn't matter."""

    if not all_day:
        return None
    folded = title.strip().casefold()
    if folded.startswith(VACATION):
        return VACATION
    if work_blocks and folded.startswith(WORKING):
        return WORKING
    return None


def block_title(kind: str, detail: str = "") -> str:
    """The title that ``block_kind`` reads back as ``kind``."""

    prefix = _PREFIXES[kind]
    detail = detail.strip()
    return f"{prefix}: {detail}" if detail else prefix
