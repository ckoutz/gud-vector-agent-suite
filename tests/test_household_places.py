"""Oma looks up a business's address and phone by name and city (read-only)."""

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from gvas.composition.household_tools import READ_TOOLS, MomBotReadTools
from gvas.composition.pilot import PILOT_PROMPT, PILOT_READ_TOOLS
from gvas.config import OpenAISettings
from gvas.infrastructure.places import OpenAIPlaceFinder
from gvas.scheduling.household.places import Place, PlaceLookupError

BUSINESS: Any = SimpleNamespace(business_id="00000000-0000-0000-0000-000000000001")
DENTIST = Place("Dentists of Walnut Creek", "1234 Main St, Walnut Creek, CA 94596",
                "(925) 555-0142", "https://example.com")  # fmt: skip


@pytest.mark.asyncio
async def test_the_finder_reads_the_web_search_answer_and_keeps_nothing() -> None:
    seen: list[dict[str, Any]] = []
    answer = {"places": [
        {"name": DENTIST.name, "address": DENTIST.address, "phone": DENTIST.phone,
         "website": DENTIST.website},
        {"name": "No address", "address": "", "phone": "", "website": ""},
    ]}  # fmt: skip

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"output": [
            {"type": "web_search_call"},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer)}]},
        ]})  # fmt: skip

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        finder = OpenAIPlaceFinder(OpenAISettings(api_key="k"), client)
        assert await finder("dr Cynthia Stephenson dentist", "Walnut Creek") == [DENTIST]
    [body] = seen
    assert body["store"] is False and body["tools"] == [{"type": "web_search"}]
    assert body["input"][1]["content"] == "dr Cynthia Stephenson dentist, Walnut Creek"


@pytest.mark.asyncio
async def test_an_answer_without_a_web_search_is_not_used() -> None:
    answer = {"places": [{"name": DENTIST.name, "address": DENTIST.address, "phone": "",
                          "website": ""}]}  # fmt: skip
    reply = {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": json.dumps(answer)}]}]}  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply))
    ) as client:
        assert await OpenAIPlaceFinder(OpenAISettings(api_key="k"), client)("D", "X") == []


@pytest.mark.asyncio
async def test_a_failed_lookup_says_so() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(500))
    ) as client:
        with pytest.raises(PlaceLookupError, match="Couldn't look that up"):
            await OpenAIPlaceFinder(OpenAISettings(api_key="k"), client)("Dentist", "Concord")


@pytest.mark.asyncio
async def test_oma_reads_the_address_without_contacting_anyone() -> None:
    asked: list[tuple[str, str]] = []

    async def finder(name: str, city: str) -> list[Place]:
        asked.append((name, city))
        return [DENTIST]

    tools = MomBotReadTools(None, places=finder)  # type: ignore[arg-type]
    found = await tools.run(BUSINESS, "find_place", {"name": "Dentists of Walnut Creek",
                                                     "city": "Walnut Creek"})  # fmt: skip
    assert found["found"] == [{"name": DENTIST.name, "address": DENTIST.address,
                               "phone": DENTIST.phone, "website": DENTIST.website}]  # fmt: skip
    assert "nobody was contacted" in found["from"]
    assert asked == [("Dentists of Walnut Creek", "Walnut Creek")]
    assert "city" in (await tools.run(BUSINESS, "find_place", {"name": "Dentist"}))["error"]
    unset = MomBotReadTools(None)  # type: ignore[arg-type]
    assert "isn't set up" in (await unset.run(BUSINESS, "find_place", {}))["error"]


def test_only_the_household_has_the_lookup() -> None:
    assert "find_place" in [tool.name for tool in READ_TOOLS]
    assert "find_place" not in [tool.name for tool in PILOT_READ_TOOLS]
    assert "find_place" not in PILOT_PROMPT
