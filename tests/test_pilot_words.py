"""The friends' pilot changes nothing for Cameron's household: with the pilot
off, Oma gets the household's own prompt, tools and Pinboard tabs, unchanged."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from composition_fakes import (
    CustomerDeliveryFake,
    OwnerReplyFake,
    QuoteDraftingFake,
    ReportGenerationFake,
    TranscriptionFake,
    application_ports,
)
from gvas.composition import ApplicationPorts, build_application
from gvas.composition.household_tools import MOM_BOT_PROMPT, READ_TOOLS, mom_bot_change_tools
from gvas.composition.pilot import (
    HOUSE_ONLY_TOOLS,
    PILOT_CATEGORIES,
    PILOT_PROMPT,
    PILOT_READ_TOOLS,
    PILOT_READER_PROMPT,
    oma_words,
)
from gvas.config import OpenAISettings, PilotSettings
from gvas.domain.owner_assistant import OwnerAssistantTool, OwnerChangeRefusedError
from gvas.infrastructure.household_pictures import READER_PROMPT, OpenAIPictureReader
from gvas.scheduling.household.pictures import CATEGORIES, HouseholdPictures
from scheduling_fixtures import seed_business

# The household's words; a new hash here is a deliberate change to them.
HOUSEHOLD_PROMPT = "be54957631ccb2b3c569c25e926f0c1df5b30fbf655bd1cfed47468b691b6516"
HOUSEHOLD_READER = "a08a549a72ee304f8d03247be6ef1aa1dba0de63274ceea499b82a8153c58a7a"
HOUSEHOLD_READ_TOOLS = "7e4fac39f6a71a894d86e9a55735c9bc08f6a9c1de033593732dcff60fcc5116"
OURS = re.compile(r"\b(Cam|Cameron|Emily|Murphy|Concord)\b")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_the_household_words_are_exactly_what_they_were() -> None:
    assert sha(MOM_BOT_PROMPT) == HOUSEHOLD_PROMPT
    assert sha(READER_PROMPT) == HOUSEHOLD_READER
    assert sha(repr(READ_TOOLS)) == HOUSEHOLD_READ_TOOLS
    assert CATEGORIES == (
        "Family",
        "Biscuit and pets",
        "Food",
        "Holidays",
        "Places",
        "Funny",
        "Other",
    )


def test_the_pilot_is_off_unless_its_own_deployment_turns_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GVAS_PILOT_ENABLED", raising=False)
    assert PilotSettings(_env_file=None).enabled is False
    assert ApplicationPorts.__dataclass_fields__["household_pilot"].default is False
    monkeypatch.setenv("GVAS_PILOT_ENABLED", "1")
    assert PilotSettings(_env_file=None).enabled is True


def test_with_the_pilot_off_oma_gets_the_household_objects_themselves() -> None:
    words = oma_words(False)
    assert words.prompt is MOM_BOT_PROMPT and words.read_tools is READ_TOOLS
    tools = tuple(mom_bot_change_tools(None))  # type: ignore[arg-type]
    kept = words.changes(tools)
    assert len(kept) == len(tools) and all(a is b for a, b in zip(kept, tools, strict=True))


def _ports(pilot: bool) -> ApplicationPorts:
    return replace(
        application_ports(
            owner_replies=OwnerReplyFake(),
            quote_drafting=QuoteDraftingFake(),
            quote_delivery=CustomerDeliveryFake(),
            transcription=TranscriptionFake({}),
            report_generation=ReportGenerationFake(),
        ),
        owner_assistant=object(),  # type: ignore[arg-type]
        household_pilot=pilot,
    )


def test_the_household_application_builds_oma_as_before(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    household = build_application(_ports(False), session_factory=session_factory)
    oma = household.mom_bot
    assert oma is not None
    assert oma._system_prompt is MOM_BOT_PROMPT and oma._read_specs is READ_TOOLS
    names = [name for name in oma._changes]
    assert {"change_set_flight", "change_house", "change_house_profile"} <= set(names)
    assert all(type(change._tool).__module__ == "gvas.composition.household_tools"  # type: ignore[attr-defined]
               for change in oma._changes.values())  # fmt: skip
    assert oma._words is not None

    pilot = build_application(_ports(True), session_factory=session_factory).mom_bot
    assert pilot is not None and pilot._system_prompt is PILOT_PROMPT
    assert [name for name in pilot._changes] == [n for n in names if n not in HOUSE_ONLY_TOOLS]


def _words(tools: tuple[OwnerAssistantTool, ...]) -> str:
    return " ".join(f"{t.name} {t.description} {t.parameters}" for t in tools)


def test_pilot_oma_has_no_household_names_house_jobs_or_flight() -> None:
    changes = oma_words(True).changes(tuple(mom_bot_change_tools(None)))  # type: ignore[arg-type]
    specs = tuple(change.spec for change in changes)
    every = " ".join(
        [
            PILOT_PROMPT,
            PILOT_READER_PROMPT,
            _words(PILOT_READ_TOOLS),
            _words(specs),
            *PILOT_CATEGORIES,
        ]
    )
    assert OURS.findall(every) == []
    assert not {t.name for t in (*PILOT_READ_TOOLS, *specs)} & HOUSE_ONLY_TOOLS
    assert "(Family, Pets, Food," in " ".join(PILOT_PROMPT.split())
    assert "House jobs" not in PILOT_PROMPT and "flight" not in PILOT_PROMPT.casefold()
    assert "You are Oma" in PILOT_PROMPT and "reach another" in PILOT_PROMPT
    assert PILOT_CATEGORIES == ("Family", "Pets", "Food", "Holidays", "Places", "Funny", "Other")


class Refuses:
    spec = OwnerAssistantTool("change_todo", "Propose a to-do (e.g. Alex).", {})
    sensitive = False

    def __init__(self, said: str) -> None:
        self.said = said

    async def instant(self, business: Any) -> bool:
        return True

    async def prepare(self, business: Any, args: Mapping[str, Any]) -> Any:
        raise OwnerChangeRefusedError(self.said)


@pytest.mark.asyncio
async def test_pilot_refusals_lose_our_examples_but_keep_the_familys_own_names() -> None:
    said = "Cam can't have to-dos. Say Alex, Sam or Family instead."
    (tool,) = oma_words(True).changes((Refuses(said),))  # type: ignore[arg-type]
    assert tool.spec.description == "Propose a to-do (e.g. Alex)."
    with pytest.raises(OwnerChangeRefusedError) as refused:
        await tool.prepare(None, {})  # type: ignore[arg-type]
    assert str(refused.value) == "Cam can't have to-dos. Say a person or Family instead."
    assert await tool.instant(None) is True  # type: ignore[attr-defined]


def test_the_picture_reader_keeps_the_household_prompt_unless_given_the_pilots() -> None:
    client = httpx.AsyncClient()
    assert OpenAIPictureReader(OpenAISettings(), client)._prompt is READER_PROMPT
    assert (
        OpenAIPictureReader(OpenAISettings(), client, prompt=PILOT_READER_PROMPT)._prompt
        is PILOT_READER_PROMPT
    )


@pytest.mark.asyncio
async def test_pinboard_tabs_start_as_the_households_unless_given_the_pilots(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    family = await seed_business(postgres_session_factory, "household")
    house = HouseholdPictures(postgres_session_factory, None, None, None)  # type: ignore[arg-type]
    pilot = HouseholdPictures(
        postgres_session_factory,
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        categories=PILOT_CATEGORIES,
    )
    assert await house.categories(family) == list(CATEGORIES)
    assert await pilot.categories(family) == list(PILOT_CATEGORIES)
