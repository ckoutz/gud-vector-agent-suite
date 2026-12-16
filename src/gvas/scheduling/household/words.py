"""Oma's fixed wording with the household's own people in it.

The code's instructions use made-up examples: Alex (also called Alexander),
the one Oma texts; Sam, another member; Biscuit the dog; and the town of
Springfield. Each household's member list and house profile put its own in
their place, and any other words of its own (kept privately in its settings
with ``gvas-household-setup oma-words``) replace the code's neutral ones.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.scheduling.core.records import SchedulingResourceRecord
from gvas.scheduling.household.house import profile_of
from gvas.scheduling.household.records import HouseholdMemberRecord, HouseholdSettingsRecord
from gvas.scheduling.household.reminders import fold_name, may_text

TEXTER = "Alex"
TEXTER_ALSO = "Alexander"
OTHER = "Sam"
PET = "Biscuit"
TOWN = "Springfield"
_EXAMPLE = re.compile(r"\b(" + "|".join((TEXTER_ALSO, TEXTER, OTHER, PET, TOWN)) + r")\b")
#: Oma's fixed sentences that can reach a reply (refusals and the flight
#: question). Only these change there, never a family's own words.
PHRASES = (
    "Say whose sticky it goes on (like Alex).",
    "Say Alex, Sam or Family instead.",
    "Say who does it (like Alex, or Sam if he's working).",
    "Say who goes by that name (like Sam).",
    "as Alex's flight today",
)
VERSION = 1
KEPT_MOST = 20


class WordsError(ValueError):
    """Kept words that can't be used as given."""


@dataclass(frozen=True)
class Member:
    name: str
    aliases: tuple[str, ...] = ()
    is_group: bool = False
    does_chores: bool = True


@dataclass(frozen=True)
class Words:
    #: Each example name and the household's own.
    names: tuple[tuple[str, str], ...] = ()
    #: The household's other words: each neutral text and what it says instead.
    kept: tuple[tuple[str, str], ...] = ()

    def fixed(self, text: str) -> str:
        """Oma's fixed wording (instructions, tool descriptions) as the household's."""

        if self.names:
            names = dict(self.names)
            text = _EXAMPLE.sub(lambda found: names.get(found.group(1), found.group(1)), text)
        for said, says in self.kept:
            text = text.replace(said, says)
        return text

    def replied(self, text: str) -> str:
        """A reply with only Oma's fixed sentences (``PHRASES``) as the household's."""

        for phrase in PHRASES:
            if phrase in text:
                text = text.replace(phrase, self.fixed(phrase))
        return text


def words_of(
    members: Sequence[Member], town: str = "", kept: tuple[tuple[str, str], ...] = ()
) -> Words:
    """The examples as this household's: the one Oma texts (and their other
    name), another member who does chores, the pet, and the house's town."""

    people = [member for member in members if not member.is_group]
    texter = next((m for m in people if may_text(m.name)), None) or next(
        (m for m in people if m.does_chores), None
    )
    other = next((m for m in people if m is not texter and m.does_chores), None)
    pet = next((m for m in people if not m.does_chores), None)
    names: dict[str, str] = {}
    if texter is not None:
        names[TEXTER] = texter.name
        also = next((a for a in texter.aliases if fold_name(a) != fold_name(texter.name)), "")
        if also:
            names[TEXTER_ALSO] = also
    if other is not None:
        names[OTHER] = other.name
    if pet is not None:
        names[PET] = pet.name
    if town:
        names[TOWN] = town
    return Words(tuple(names.items()), kept)


def kept_words_of(raw: Any) -> tuple[tuple[str, str], ...]:
    """The household's kept words from its settings (or a file to load)."""

    if raw is None:
        return ()
    if not isinstance(raw, Mapping) or set(raw) != {"version", "swaps"}:
        raise WordsError("kept words need exactly 'version' and 'swaps'")
    if raw["version"] != VERSION:
        raise WordsError(f"kept words version {raw['version']!r} isn't {VERSION}")
    swaps = raw["swaps"]
    if not isinstance(swaps, list) or len(swaps) > KEPT_MOST:
        raise WordsError(f"'swaps' is a list of at most {KEPT_MOST}")
    kept: list[tuple[str, str]] = []
    for swap in swaps:
        if not (
            isinstance(swap, list)
            and len(swap) == 2
            and all(isinstance(part, str) for part in swap)
            and swap[0].strip()
        ):
            raise WordsError("each swap is [the code's words, the household's words]")
        if _EXAMPLE.search(swap[0]):
            raise WordsError("a swap can't start from an example name")
        if any(swap[0] == said for said, _ in kept):
            raise WordsError(f"{swap[0]!r} is swapped twice")
        kept.append((swap[0], swap[1]))
    return tuple(kept)


def kept_words_raw(kept: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    return {"version": VERSION, "swaps": [[said, says] for said, says in kept]}


class HouseholdWords:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._clock = clock

    async def of(self, business_id: UUID) -> Words:
        """The household's words, from its members, house profile and kept words."""

        async with self._sessions() as session:
            rows = await session.execute(
                select(
                    SchedulingResourceRecord.name,
                    HouseholdMemberRecord.aliases,
                    HouseholdMemberRecord.is_group,
                    HouseholdMemberRecord.does_chores,
                )
                .join(
                    HouseholdMemberRecord,
                    HouseholdMemberRecord.resource_id == SchedulingResourceRecord.id,
                )
                .where(HouseholdMemberRecord.business_id == business_id)
                .order_by(HouseholdMemberRecord.position)
            )
            members = [
                Member(row.name, _aliases(row.aliases), row.is_group, row.does_chores)
                for row in rows
            ]
            settings = await session.get(HouseholdSettingsRecord, business_id)
        town = profile_of(settings.house_profile if settings is not None else None).city
        kept = kept_words_of(settings.oma_words if settings is not None else None)
        return words_of(members, town, kept)

    async def keep(self, business_id: UUID, kept: tuple[tuple[str, str], ...]) -> None:
        """Keeps the household's own words in its settings."""

        raw = kept_words_raw(kept)
        if kept_words_of(raw) != kept:
            raise WordsError("Those words don't keep as given.")
        async with self._sessions() as session, session.begin():
            row = await session.get(HouseholdSettingsRecord, business_id, with_for_update=True)
            if row is None:
                raise WordsError("That household has no settings yet.")
            row.oma_words = raw
            row.updated_at = self._clock()


def _aliases(saved: str) -> tuple[str, ...]:
    return tuple(alias.strip() for alias in saved.split(",") if alias.strip())
