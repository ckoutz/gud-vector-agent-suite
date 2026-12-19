"""Oma for the friends' pilot: the same assistant without the household's
words (no example names, no house jobs, no flight).

Only a deployment with ``GVAS_PILOT_ENABLED`` uses any of this; with it off
(the household's own service) Oma gets the household's own prompt and tools,
the very same objects as before.
"""

import logging
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.composition.household_tools import ASK_YES_ON_PILOT, MOM_BOT_PROMPT, READ_TOOLS
from gvas.domain.identifiers import BusinessId
from gvas.domain.intents import UNMATCHED_MESSAGE_INTENT, IntentResolution
from gvas.domain.messages import NormalizedOwnerMessage
from gvas.domain.owner_assistant import (
    OwnerAnswering,
    OwnerAssistantAlertPort,
    OwnerAssistantTool,
    OwnerChangePlan,
    OwnerChangeRefusedError,
    OwnerChangeTool,
)
from gvas.domain.ports import IntentResolutionPort
from gvas.domain.repositories import BusinessRecord
from gvas.domain.usage import UsageKind, UsageLedgerPort, usage_month
from gvas.infrastructure.household_pictures import READER_PROMPT
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.pictures import CATEGORIES
from gvas.scheduling.household.words import Words

logger = logging.getLogger(__name__)

#: Whole sentences first, then the household's names in examples.
_PHRASES = (
    ("Pets (Biscuit is the dog) never get", "Pets never get"),
    (" The family's dog is Biscuit.", ""),
    ("Biscuit and pets", "Pets"),
    ("Say whose sticky it goes on (like Alex).", "Say whose sticky it goes on."),
    ("Say Alex, Sam or Family instead.", "Say a person or Family instead."),
    ("Say who does it (like Alex, or Sam if he's working).", "Say who does it."),
    ("Say who goes by that name (like Sam).", "Say who goes by that name."),
)

#: The household's own tools, kept only for its own service.
HOUSE_ONLY_TOOLS = frozenset(
    {
        "house",
        "house_pros",
        "find_place",
        "change_house",
        "change_house_profile",
        "change_set_flight",
        "change_done_chart_day",
        "change_reminder_repeat",
        "change_repeat_after_log",
    }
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


#: The pilot's events live in Oma's own calendar, so her words never say Google.
#: Fixed wording only (prompt and tool descriptions), never a family's titles.
_OWN_CALENDAR = tuple(
    (re.compile(said), says)
    for said, says in (
        (r"\(copied from Google\)\s*", ""),
        (r"typed into Google", "typed in"),
        (r"\bGoogle calendar", "calendar"),
        (r"\s+(?:from|to|in) Google\b", ""),
    )
)
#: Oma's fixed calendar lines around a family's titles, matched whole so a
#: title like "Pickup from Google" is shown as it is.
_OWN_REPLIES = tuple(
    (re.compile(said), says)
    for said, says in (
        (r"\s*Google keeps deleted events in its Trash.*?if you need one back\.", ""),
        (r"^(Adding events|Deleting events) (?:to|in) Google isn't", r"\1 isn't"),
        (r"^Google didn't take it(?: back)?\.$", "That didn't go through; try again."),
        (r"^(Second check: really delete all \d+) from Google\?", r"\1?"),
        (r"^(Delete these \d+) from Google:", r"\1:"),
        (r"^(Delete .*) from Google\?$", r"\1?"),
    )
)


def own_calendar(text: str) -> str:
    """Oma's fixed calendar wording on the pilot, where she keeps the events."""

    for said, says in _OWN_CALENDAR:
        text = said.sub(says, text)
    return text


def _own_reply(text: str) -> str:
    for said, says in _OWN_REPLIES:
        text = said.sub(says, text, count=1)
    return text


def pilot_text(text: str) -> str:
    """Fixed wording without the household's sentences or Google."""

    return own_calendar(_phrased(text))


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
        found = getattr(self._tool, name)
        if name == "instant" and self._tool.spec.name in ASK_YES_ON_PILOT:

            async def instant(*args: Any, **kwargs: Any) -> bool:
                return False

            return instant
        if name == "apply":

            async def apply(*args: Any, **kwargs: Any) -> str:
                return _own_reply(await _refusing(found(*args, **kwargs)))

            return apply
        if name == "apply_now":

            async def apply_now(*args: Any, **kwargs: Any) -> tuple[str, Any]:
                said, undo = await _refusing(found(*args, **kwargs))
                return _own_reply(said), undo

            return apply_now
        return found

    async def prepare(self, business: BusinessRecord, args: Mapping[str, Any]) -> OwnerChangePlan:
        plan: OwnerChangePlan = await _refusing(self._tool.prepare(business, args))
        return replace(plan, summary=_own_reply(plan.summary))


async def _refusing(call: Awaitable[Any]) -> Any:
    try:
        return await call
    except OwnerChangeRefusedError as refused:
        # Only the fixed examples change: a family member may well be a Cam.
        raise OwnerChangeRefusedError(_own_reply(_phrased(str(refused)))) from refused


#: A household's own words (see ``words.HouseholdWords.of``).
WordsOf = Callable[[UUID], Awaitable[Words]]


class _HouseholdWords:
    """A change tool whose fixed sentences (refusals, the flight question)
    name the household's own people; everything else is the tool's own."""

    def __init__(self, tool: OwnerChangeTool, words: WordsOf) -> None:
        self._tool = tool
        self._words = words
        self.spec = tool.spec

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._tool, name)
        if name == "apply":

            async def apply(business: BusinessRecord, *args: Any, **kwargs: Any) -> str:
                words = await self._of(business)
                return words.replied(await _saying(words, found(business, *args, **kwargs)))

            return apply
        if name == "apply_now":

            async def apply_now(
                business: BusinessRecord, *args: Any, **kwargs: Any
            ) -> tuple[str, Any]:
                words = await self._of(business)
                said, undo = await _saying(words, found(business, *args, **kwargs))
                return words.replied(said), undo

            return apply_now
        return found

    async def _of(self, business: BusinessRecord) -> Words:
        return await self._words(UUID(str(business.business_id)))

    async def prepare(self, business: BusinessRecord, args: Mapping[str, Any]) -> OwnerChangePlan:
        words = await self._of(business)
        plan: OwnerChangePlan = await _saying(words, self._tool.prepare(business, args))
        return replace(plan, summary=words.replied(plan.summary))


async def _saying(words: Words, call: Awaitable[Any]) -> Any:
    try:
        return await call
    except OwnerChangeRefusedError as refused:
        raise OwnerChangeRefusedError(words.replied(str(refused))) from refused


@dataclass(frozen=True)
class OmaWords:
    prompt: str
    read_tools: tuple[OwnerAssistantTool, ...]
    #: The household's own words, for its own service.
    words: WordsOf | None = None

    def changes(self, tools: Sequence[OwnerChangeTool]) -> tuple[OwnerChangeTool, ...]:
        if self.prompt is MOM_BOT_PROMPT:
            if self.words is None:
                return tuple(tools)
            return tuple(_HouseholdWords(tool, self.words) for tool in tools)
        return tuple(_PilotWords(tool) for tool in tools if tool.spec.name not in HOUSE_ONLY_TOOLS)

    async def say(self, business: BusinessRecord) -> Callable[[str], str]:
        """Oma's fixed wording as this household's."""

        if self.words is None:
            return str
        return (await self.words(UUID(str(business.business_id)))).fixed


HOUSEHOLD_WORDS = OmaWords(MOM_BOT_PROMPT, READ_TOOLS)
PILOT_WORDS = OmaWords(PILOT_PROMPT, PILOT_READ_TOOLS)


def oma_words(pilot: bool, words: WordsOf | None = None) -> OmaWords:
    if pilot:
        return PILOT_WORDS
    return HOUSEHOLD_WORDS if words is None else replace(HOUSEHOLD_WORDS, words=words)


PAUSED_REPLY = "Oma is paused for your family right now. Ask Cameron to turn her back on."
CAP_REPLY = "Your family has used this month's Oma texts. She'll answer again on the 1st."
#: Cameron hears once when a family has used this share of its month.
WARN_AT = 0.8


#: Whether a business is a family (has household members), not a Gus business.
IsFamily = Callable[[UUID], Awaitable[bool]]


class PilotIntents:
    """On the pilot every family text goes to Oma, so the pause and the cap
    see all of them; a business's texts keep the usual workflows."""

    def __init__(self, resolver: IntentResolutionPort, is_family: IsFamily) -> None:
        self._resolver = resolver
        self._is_family = is_family

    async def resolve(self, message: NormalizedOwnerMessage) -> IntentResolution:
        if await self._is_family(UUID(str(message.business_id))):
            return IntentResolution(intent=UNMATCHED_MESSAGE_INTENT, confidence=1)
        return await self._resolver.resolve(message)


class PilotGate:
    """A pilot family's texts: a paused family gets only the paused note, and
    past the month's cap only the cap note; neither reaches the AI. Only
    families are capped; a business's texts (Gus) are never counted."""

    def __init__(
        self,
        answering: OwnerAnswering,
        ledger: UsageLedgerPort,
        *,
        is_family: IsFamily,
        paused: frozenset[UUID],
        per_month: int,
        alerts: OwnerAssistantAlertPort | None,
        now: Callable[[], datetime],
    ) -> None:
        self._answering = answering
        self._ledger = ledger
        self._is_family = is_family
        self._paused = paused
        self._per_month = per_month
        self._alerts = alerts
        self._now = now

    async def answer(
        self,
        business_id: BusinessId,
        text: str,
        history: tuple[tuple[str, str], ...] = (),
        *,
        conversation_ref: str = "",
    ) -> str:
        if UUID(str(business_id)) in self._paused:
            return PAUSED_REPLY
        if (
            self._per_month
            and await self._is_family(UUID(str(business_id)))
            and not await self._counted(business_id)
        ):
            return CAP_REPLY
        return await self._answering.answer(
            business_id, text, history, conversation_ref=conversation_ref
        )

    async def _counted(self, business_id: BusinessId) -> bool:
        """Counts this text unless the month's are used up."""

        at = self._now()
        kind = UsageKind.PILOT_MESSAGES
        used = await self._ledger.total(business_id, kind, month=usage_month(at))
        if used >= self._per_month:
            return False
        await self._ledger.record(business_id, kind, 1, at=at)
        if used + 1 == math.ceil(self._per_month * WARN_AT):
            await self._warn(business_id, used + 1, at)
        return True

    async def _warn(self, business_id: BusinessId, used: int, at: datetime) -> None:
        detail = f"Pilot family has used {used} of its {self._per_month} Oma texts this month."
        logger.warning("%s (%s)", detail, business_id)
        if self._alerts is None:
            return
        try:
            await self._alerts.setup_problem(business_id, "Oma pilot family", detail, at)
        except Exception:
            logger.exception("pilot cap warning not sent")


def pilot_gate(
    answering: OwnerAnswering,
    ledger: UsageLedgerPort,
    *,
    pilot: bool,
    is_family: IsFamily,
    paused: frozenset[UUID],
    per_month: int,
    alerts: OwnerAssistantAlertPort | None,
    now: Callable[[], datetime],
) -> OwnerAnswering:
    """The household's own answering when not the pilot, untouched."""

    if not pilot:
        return answering
    return PilotGate(
        answering,
        ledger,
        is_family=is_family,
        paused=paused,
        per_month=per_month,
        alerts=alerts,
        now=now,
    )


class PausedLinks(HouseholdDisplayLinks):
    """Screen keys of paused pilot families open nothing until unpaused."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], paused: frozenset[UUID], **kwargs: Any
    ) -> None:
        super().__init__(sessions, **kwargs)
        self._paused = paused

    async def screen(self, token: str) -> tuple[UUID, str, UUID] | None:
        found = await super().screen(token)
        return None if found is None or found[0] in self._paused else found
