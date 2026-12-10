"""Oma for the friends' pilot: the same assistant without Cam and Emily's
household in her words (no names, no Concord house jobs, no flight).

Only a deployment with ``GVAS_PILOT_ENABLED`` uses any of this; with it off
(Cameron's household service) Oma gets the household's own prompt and tools,
the very same objects as before.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from gvas.composition.household_tools import MOM_BOT_PROMPT, READ_TOOLS
from gvas.domain.owner_assistant import (
    OwnerAssistantTool,
    OwnerChangePlan,
    OwnerChangeRefusedError,
    OwnerChangeTool,
)
from gvas.domain.repositories import BusinessRecord
from gvas.infrastructure.household_pictures import READER_PROMPT
from gvas.scheduling.household.pictures import CATEGORIES

#: Whole sentences first, then the household's names in examples.
_PHRASES = (
    ("Pets (Murphy is the dog) never get", "Pets never get"),
    (" The family's dog is Murphy.", ""),
    ("Murphy and pets", "Pets"),
    ("Say whose sticky it goes on (like Cam).", "Say whose sticky it goes on."),
    ("Say Cam, Emily or Family instead.", "Say a person or Family instead."),
    ("Say who does it (like Cam, or Emily if he's working).", "Say who does it."),
    ("Say who goes by that name (like Emily).", "Say who goes by that name."),
)
_NAMES = {
    "Cameron": "Alexander",
    "Cam": "Alex",
    "Emily": "Sam",
    "Murphy": "Biscuit",
    "Concord": "Springfield",
}
_NAMED = re.compile(r"\b(" + "|".join(_NAMES) + r")\b")

#: The household's own words, kept only for Cameron's house.
HOUSE_ONLY_TOOLS = frozenset(
    {"house", "house_pros", "change_house", "change_house_profile", "change_set_flight"}
)
_HOUSE_START = "- House jobs (upkeep"
_HOUSE_END = '- Never say "Got it"'


_PHRASED = tuple(
    (re.compile(r"\s+".join(map(re.escape, said.split(" ")))), says) for said, says in _PHRASES
)


def _phrased(text: str) -> str:
    """The phrases even where the prompt's wrapping breaks them across lines."""

    for said, says in _PHRASED:
        text = said.sub(says, text)
    return text


def pilot_text(text: str) -> str:
    """Fixed wording with the household's names swapped for made-up ones."""

    return _NAMED.sub(lambda found: _NAMES[found.group(1)], _phrased(text))


def _pilot_json(value: Any) -> Any:
    if isinstance(value, str):
        return pilot_text(value)
    if isinstance(value, Mapping):
        return {key: _pilot_json(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_pilot_json(item) for item in value]
    return value


def _without_house(prompt: str) -> str:
    start, end = prompt.index(_HOUSE_START), prompt.index(_HOUSE_END)
    return prompt[:start] + prompt[end:]


def _tool(spec: OwnerAssistantTool) -> OwnerAssistantTool:
    return OwnerAssistantTool(
        spec.name, pilot_text(spec.description), _pilot_json(dict(spec.parameters))
    )


PILOT_PROMPT = pilot_text(_without_house(MOM_BOT_PROMPT))
PILOT_READ_TOOLS: tuple[OwnerAssistantTool, ...] = tuple(
    _tool(spec) for spec in READ_TOOLS if spec.name not in HOUSE_ONLY_TOOLS
)
PILOT_READER_PROMPT = pilot_text(READER_PROMPT)
PILOT_CATEGORIES: tuple[str, ...] = tuple(pilot_text(name) for name in CATEGORIES)


class _PilotWords:
    """A change tool whose fixed wording has no household names; everything
    else (instant adds, undo, follow-ups) is the tool's own."""

    def __init__(self, tool: OwnerChangeTool) -> None:
        self._tool = tool
        self.spec = _tool(tool.spec)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tool, name)

    async def prepare(self, business: BusinessRecord, args: Mapping[str, Any]) -> OwnerChangePlan:
        try:
            return await self._tool.prepare(business, args)
        except OwnerChangeRefusedError as refused:
            # Only the fixed examples change: a family member may well be a Cam.
            raise OwnerChangeRefusedError(_phrased(str(refused))) from refused


@dataclass(frozen=True)
class OmaWords:
    prompt: str
    read_tools: tuple[OwnerAssistantTool, ...]

    def changes(self, tools: Sequence[OwnerChangeTool]) -> tuple[OwnerChangeTool, ...]:
        if self.prompt is MOM_BOT_PROMPT:
            return tuple(tools)
        return tuple(_PilotWords(tool) for tool in tools if tool.spec.name not in HOUSE_ONLY_TOOLS)


HOUSEHOLD_WORDS = OmaWords(MOM_BOT_PROMPT, READ_TOOLS)
PILOT_WORDS = OmaWords(PILOT_PROMPT, PILOT_READ_TOOLS)


def oma_words(pilot: bool) -> OmaWords:
    return PILOT_WORDS if pilot else HOUSEHOLD_WORDS
