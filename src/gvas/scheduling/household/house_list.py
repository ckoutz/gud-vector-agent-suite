"""A household's own house list, kept in its settings rather than in the code:
the jobs (with each one's how, cost and who), the group names, the old-house
note, the first weekly text's opening and the cost note. Loaded once with
``gvas-household-setup house-list``; ``house_list_raw`` and ``house_list_of``
turn it into JSON and back without losing anything."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from gvas.scheduling.household.house_details import DETAILS, DIY, EITHER, PRO, ROUGH, TRADES
from gvas.scheduling.household.house_jobs import (
    FIX,
    GROUP_NAMES,
    GROUPS,
    ITEMS,
    OLD_HOUSE_NOTE,
    REPEAT,
    Detail,
    HouseItem,
)

VERSION = 1
_ITEM = {"key", "name", "group", "every", "low", "high", "reason", "source", "kind", "season",
         "ask", "hint", "on", "ends", "detail", "report"}  # fmt: skip
_DETAIL = {"how", "diy", "hired", "who", "trade", "lead"}
#: As ``household_house_items.key`` keeps it.
KEY_MOST = 40
_LIST = {"version", "items", "groups", "old_house", "intro", "rough"}


class HouseListError(ValueError):
    """The house list can't be used as given."""


@dataclass(frozen=True)
class HouseList:
    #: Each with its ``detail``.
    items: tuple[HouseItem, ...]
    #: Each group's heading, for every key in ``GROUPS``.
    groups: Mapping[str, str]
    old_house: str
    #: How the first weekly text opens.
    intro: str
    #: What the costs are, e.g. "Rough 2026 estimates, not quotes.".
    rough: str

    @property
    def by_key(self) -> dict[str, HouseItem]:
        return {item.key: item for item in self.items}


def house_list_raw(house: HouseList) -> dict[str, Any]:
    items = []
    for item in house.items:
        d = item.detail
        if d is None:
            raise HouseListError(f"job {item.key} has no detail")
        items.append({
            "key": item.key, "name": item.name, "group": item.group, "every": item.every,
            "low": item.low, "high": item.high, "reason": item.reason, "source": item.source,
            "kind": item.kind, "season": list(item.season), "ask": item.ask, "hint": item.hint,
            "on": item.on, "ends": list(item.ends), "report": item.report,
            "detail": {"how": d.how, "diy": d.diy, "hired": d.hired, "who": d.who,
                       "trade": d.trade, "lead": d.lead},
        })  # fmt: skip
    return {
        "version": VERSION, "items": items, "groups": dict(house.groups),
        "old_house": house.old_house, "intro": house.intro, "rough": house.rough,
    }  # fmt: skip


def _text(raw: Mapping[str, Any], key: str, *, needed: bool = True) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str) or (needed and not value.strip()):
        raise HouseListError(f"{key!r} must be text")
    return value


def _months(raw: Mapping[str, Any], key: str) -> int:
    value = raw.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 240:
        raise HouseListError(f"{key!r} must be 1 to 240 months")
    return value


def _item(raw: Any) -> HouseItem:
    if not isinstance(raw, Mapping):
        raise HouseListError("each job must be an object")
    key = _text(raw, "key")
    if len(key) > KEY_MOST:
        raise HouseListError(f"job keys are at most {KEY_MOST} characters")
    try:
        if set(raw) - _ITEM:
            raise HouseListError(f"unknown {', '.join(sorted(set(raw) - _ITEM))}")
        group, kind = _text(raw, "group"), _text(raw, "kind")
        if group not in GROUPS or kind not in (REPEAT, FIX):
            raise HouseListError(f"{key}: unknown group or kind")
        season, ends = raw.get("season", []), raw.get("ends", [])
        on, report = raw.get("on", True), raw.get("report", False)
        if not isinstance(season, list) or not all(
            isinstance(m, int) and not isinstance(m, bool) and 1 <= m <= 12 for m in season
        ):
            raise HouseListError("'season' must be months 1 to 12")
        if not isinstance(ends, list) or not all(isinstance(k, str) for k in ends):
            raise HouseListError("'ends' must be job keys")
        if not isinstance(on, bool) or not isinstance(report, bool):
            raise HouseListError("'on' and 'report' must be true or false")
        d = raw.get("detail")
        if not isinstance(d, Mapping) or set(d) - _DETAIL:
            raise HouseListError(
                "'detail' must be an object with only " + ", ".join(sorted(_DETAIL))
            )
        who, trade, lead = _text(d, "who"), _text(d, "trade", needed=False), d.get("lead")
        if who not in (DIY, EITHER, PRO) or (trade and trade not in TRADES):
            raise HouseListError("unknown 'who' or 'trade'")
        if who != DIY and not trade:
            raise HouseListError("a job for a pro needs its trade")
        if not isinstance(lead, bool):
            raise HouseListError("'lead' must be true or false")
        detail = Detail(_text(d, "how"), _text(d, "diy", needed=False),
                        _text(d, "hired", needed=False), who, trade, lead)  # fmt: skip
        item = HouseItem(
            key, _text(raw, "name"), group, _months(raw, "every"), _months(raw, "low"),
            _months(raw, "high"), _text(raw, "reason"), _text(raw, "source"), kind,
            tuple(season), _text(raw, "ask", needed=False), _text(raw, "hint", needed=False),
            on, tuple(ends), detail, report,
        )  # fmt: skip
    except HouseListError as error:
        raise HouseListError(f"job {key}: {error}") from None
    if kind == FIX and not item.ask:
        raise HouseListError(f"job {key}: a one-time fix needs its question")
    return item


def house_list_of(raw: Any) -> HouseList:
    """The list in ``raw``; raises ``HouseListError`` rather than guess."""

    if not isinstance(raw, Mapping) or raw.get("version") != VERSION:
        raise HouseListError(f"not a version {VERSION} house list")
    if set(raw) - _LIST:
        raise HouseListError(f"unknown {', '.join(sorted(set(raw) - _LIST))}")
    jobs = raw.get("items")
    if not isinstance(jobs, list) or not jobs:
        raise HouseListError("'items' must list the jobs")
    items = tuple(_item(job) for job in jobs)
    keys = [item.key for item in items]
    if len(set(keys)) != len(keys):
        raise HouseListError("two jobs share a key")
    if any(end not in keys for item in items for end in item.ends):
        raise HouseListError("'ends' names a job that isn't on the list")
    groups = raw.get("groups")
    if not isinstance(groups, Mapping) or set(groups) != set(GROUPS):
        raise HouseListError(f"'groups' must name each of {', '.join(GROUPS)}")
    if not all(isinstance(name, str) and name.strip() for name in groups.values()):
        raise HouseListError("each group needs a name")
    return HouseList(
        items=items, groups={g: str(groups[g]) for g in GROUPS}, old_house=_text(raw, "old_house"),
        intro=_text(raw, "intro"), rough=_text(raw, "rough"),
    )  # fmt: skip


#: For a household that hasn't loaded its own list.
STARTER = HouseList(
    items=tuple(replace(item, detail=DETAILS[item.key]) for item in ITEMS),
    groups=GROUP_NAMES, old_house=OLD_HOUSE_NOTE,
    intro="Oma's house jobs: one or two a week, safety first.", rough=ROUGH,
)  # fmt: skip


def kept_house_list(raw: Any) -> HouseList:
    """The household's own list as kept in its settings, or ``STARTER``."""

    return STARTER if raw is None else house_list_of(raw)
