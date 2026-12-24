"""Oma's instructions name the household's own people, from its member list,
house profile and privately kept words; the code keeps only made-up examples."""

import io
import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from composition_fakes import (
    CustomerDeliveryFake,
    OwnerReplyFake,
    QuoteDraftingFake,
    ReportGenerationFake,
    TranscriptionFake,
    application_ports,
)
from gvas.application.owner_assistant import _said_tool
from gvas.composition import build_application
from gvas.composition.household_tools import MOM_BOT_PROMPT, READ_TOOLS, mom_bot_change_tools
from gvas.config import OpenAISettings
from gvas.domain.owner_assistant import OwnerAssistantAnswer, OwnerAssistantTool
from gvas.infrastructure.household_pictures import READER_PROMPT, OpenAIPictureReader
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.pictures import (
    CATEGORIES,
    HouseholdPictures,
    PictureError,
    guess_category,
)
from gvas.scheduling.household.records import HouseholdSettingsRecord
from gvas.scheduling.household.reminders import HouseholdReminders
from gvas.scheduling.household.words import (
    HouseholdWords,
    Member,
    Words,
    WordsError,
    kept_words_of,
    words_of,
)
from scheduling_fixtures import seed_business

LA = "America/Los_Angeles"
OURS = re.compile(r"\b(Cam|Cameron|Emily|Murphy|Concord)\b")
FAMILY = (
    Member("Family", is_group=True),
    Member("Riley", ("Ri",)),
    Member("Jordan", ("Jordy", "Jordan")),
    Member("Pip", ("Pipster",), does_chores=False),
)
KEPT = (("dentist of Shelbyville", "dentist of Riverton"),)


def test_the_code_keeps_only_made_up_examples() -> None:
    specs = [*READ_TOOLS, *(tool.spec for tool in mom_bot_change_tools(None))]  # type: ignore[arg-type]
    every = " ".join(
        [MOM_BOT_PROMPT, READER_PROMPT, *CATEGORIES, json.dumps([repr(spec) for spec in specs])]
    )
    assert OURS.findall(every) == []
    assert "Pets (Biscuit is the dog)" in " ".join(MOM_BOT_PROMPT.split())


def test_the_examples_become_the_households_own_people() -> None:
    words = words_of(FAMILY, "Shelbyton", KEPT)
    said = " ".join(words.fixed(MOM_BOT_PROMPT).split())
    # Nobody here may be texted, so the first member who does chores leads.
    assert "Pets (Pip is the dog) never get chores" in said
    assert "(see `people`, like Ri for Riley)" in said
    assert "every Wednesday the trash is Riley's, Jordan if he's working" in said
    assert "dentist of Riverton" in said and "Shelbyville" not in said
    assert not re.search(r"\b(Alex|Alexander|Sam|Biscuit)\b", said)
    assert "Shelbyton" in words.fixed(READER_PROMPT)
    assert words.fixed("Biscuit and pets") == "Pip and pets"


def test_the_one_oma_texts_is_the_example_wherever_they_are_listed() -> None:
    words = words_of((FAMILY[1], Member("Cam", ("Cameron",)), FAMILY[3]))
    assert words.fixed("Alex, Alexander, Sam, Biscuit, Springfield") == (
        "Cam, Cameron, Riley, Pip, Springfield"
    )


def test_missing_people_keep_the_examples() -> None:
    assert words_of(()).fixed(MOM_BOT_PROMPT) == MOM_BOT_PROMPT
    assert Words().fixed(READER_PROMPT) == READER_PROMPT


def test_replies_change_only_omas_own_sentences() -> None:
    words = words_of(FAMILY)
    assert words.replied("Alex can't have to-dos. Say Alex, Sam or Family instead.") == (
        "Alex can't have to-dos. Say Riley, Jordan or Family instead."
    )
    assert words.replied("Add \"Sam's party\" to Alex's calendar?") == (
        "Add \"Sam's party\" to Alex's calendar?"
    )
    assert words.replied("Show flight EJA917 as Alex's flight today?") == (
        "Show flight EJA917 as Riley's flight today?"
    )


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"version": 1},
        {"version": 2, "swaps": []},
        {"version": 1, "swaps": [["", "x"]]},
        {"version": 1, "swaps": [["a", "b", "c"]]},
        {"version": 1, "swaps": [["a", 1]]},
        {"version": 1, "swaps": [["a", "b"], ["a", "c"]]},
        {"version": 1, "swaps": [["like Alex", "x"]]},
        {"version": 1, "swaps": [["a", "b"]] * 21},
        {"version": 1, "swaps": [], "extra": 1},
    ],
)
def test_kept_words_refuse_what_cant_be_used(raw: Any) -> None:
    with pytest.raises(WordsError):
        kept_words_of(raw)


async def _household(sf: async_sessionmaker[AsyncSession]) -> Any:
    business_id = await seed_business(sf, "household")
    calendar, reminders = HouseholdCalendar(sf), HouseholdReminders(sf)
    await calendar.add_member(business_id, name="Family", time_zone=LA, is_group=True)
    riley = await calendar.add_member(business_id, name="Riley", time_zone=LA)
    await calendar.add_member(business_id, name="Jordan", time_zone=LA)
    pip = await calendar.add_member(business_id, name="Pip", time_zone=LA)
    await reminders.set_aliases(business_id, riley, ["Ri"])
    await reminders.set_does_chores(business_id, pip, on=False)
    async with sf() as session, session.begin():
        session.add(
            HouseholdSettingsRecord(
                business_id=business_id,
                house_profile={"zip": "12345", "city": "Shelbyton", "state": "CA", "saved": True},
                updated_at=datetime.now(UTC),
            )
        )
    await HouseholdWords(sf).keep(business_id, KEPT)
    return business_id


@pytest.mark.asyncio
async def test_a_household_s_words_come_from_its_members_profile_and_kept_words(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    business_id = await _household(session_factory)
    words = await HouseholdWords(session_factory).of(business_id)
    assert words == Words(
        (("Alex", "Riley"), ("Alexander", "Ri"), ("Sam", "Jordan"), ("Biscuit", "Pip"),
         ("Springfield", "Shelbyton")),
        KEPT,
    )  # fmt: skip
    other = await seed_business(session_factory, "household")
    with pytest.raises(WordsError, match="no settings"):
        await HouseholdWords(session_factory).keep(other, KEPT)
    assert await HouseholdWords(session_factory).of(other) == Words()


class Model:
    def __init__(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        self.calls = calls
        self.requests: list[Any] = []
        self.results: list[Any] = []

    async def answer(self, request: Any, run_tool: Any) -> OwnerAssistantAnswer:
        self.requests.append(request)
        name, args = self.calls.pop(0)
        self.results.append(await run_tool(name, args))
        return OwnerAssistantAnswer(text="ok", tools_called=(name,))


@pytest.mark.asyncio
async def test_oma_gets_the_households_words_in_her_instructions_and_refusals(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    business_id = await _household(session_factory)
    chore = {"what": "walk", "due": None, "private": False}
    model = Model([("change_add_chore", {**chore, "about": "Pip"})])
    ports = replace(
        application_ports(
            owner_replies=OwnerReplyFake(),
            quote_drafting=QuoteDraftingFake(),
            quote_delivery=CustomerDeliveryFake(),
            transcription=TranscriptionFake({}),
            report_generation=ReportGenerationFake(),
        ),
        owner_assistant=model,
    )
    oma = build_application(ports, session_factory=session_factory).mom_bot
    assert oma is not None
    await oma.answer(business_id, "Pip walks")
    [request] = model.requests
    words = await HouseholdWords(session_factory).of(business_id)
    assert request.system_prompt == words.fixed(MOM_BOT_PROMPT)
    logs = next(tool for tool in request.tools if tool.name == "logs")
    assert "when Pip last had" in logs.description
    moving = next(tool for tool in request.tools if tool.name == "change_move_event")
    assert moving.parameters["to"]["description"] == (
        "Whose calendar (e.g. Riley), me for the texter's own, or family."
    )
    assert model.results == [
        {"error": "Pip can't have to-dos. Say Riley, Jordan or Family instead."}
    ]


@pytest.mark.asyncio
async def test_the_pinboard_tabs_and_picture_reader_use_the_households_words(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    business_id = await _household(session_factory)
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"][0]["content"])
        return httpx.Response(500)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    reader = OpenAIPictureReader(OpenAISettings(api_key="k"), client)
    words = HouseholdWords(session_factory).of
    pictures = HouseholdPictures(session_factory, None, reader, None, words=words)  # type: ignore[arg-type]
    tabs = await pictures.categories(business_id)
    assert tabs[1] == "Pip and pets"
    say = (await words(business_id)).fixed
    assert guess_category("Pip at the park", tabs, say) == "Pip and pets"
    assert guess_category("Biscuit", tabs, say) == "Other"
    png = io.BytesIO()
    Image.new("RGB", (8, 8)).save(png, "PNG")
    with pytest.raises(PictureError):
        await pictures._read(
            business_id,
            png.getvalue(),
            "image/png",
            caption="",
            people=(),
            today=date(2026, 12, 18),
        )
    [prompt] = sent
    assert '"Pip and pets"' in prompt and "The family's dog is Pip." in prompt
    assert "Shelbyton" in prompt and not re.search(r"\b(Biscuit|Springfield)\b", prompt)
    plain = HouseholdPictures(session_factory, None, None, None)  # type: ignore[arg-type]
    assert await plain.categories(business_id) == list(CATEGORIES)


def test_a_pet_with_a_two_word_name_finds_its_tab() -> None:
    words = words_of((Member("Family", is_group=True), Member("Mr. Pickles", does_chores=False)))
    categories = [words.fixed(tab) for tab in CATEGORIES]
    assert guess_category("Mr. Pickles at the park", categories, words.fixed) == (
        "Mr. Pickles and pets"
    )
    assert guess_category("Mr. Smith", categories, words.fixed) == "Other"


def test_kept_words_change_only_a_tools_notes() -> None:
    words = words_of((), kept=(("job", "task"),))
    tool = OwnerAssistantTool(
        "change_job",
        "Change a job.",
        {
            "type": "object",
            "properties": {"job": {"type": "string", "description": "The job", "enum": ["job"]}},
            "required": ["job"],
        },
    )
    said = _said_tool(tool, words.fixed)
    assert said.description == "Change a task."
    assert said.parameters == {
        "type": "object",
        "properties": {"job": {"type": "string", "description": "The task", "enum": ["job"]}},
        "required": ["job"],
    }
