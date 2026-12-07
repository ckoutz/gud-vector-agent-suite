"""Oma's three dinner ideas a night, from the model, within everyone's notes."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date

import httpx

from gvas.config import OpenAISettings
from gvas.scheduling.household.dinner import Idea, Prefs

PROMPT = """You suggest family dinners. Give exactly three ideas for tonight.
Two should come from the favourites below when there are any; one must be a new
idea they haven't had (mark it "new": true). Keep every idea within everyone's
diet rules and away from their dislikes, and doable in about {minutes} minutes
by {cook}. Don't repeat anything eaten in the last two weeks or just turned
down. Ingredients: short shopping-list names, main ones only, no pantry basics."""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["ideas"],
    "properties": {"ideas": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["title", "minutes", "ingredients", "new"],
        "properties": {
            "title": {"type": "string"}, "minutes": {"type": "integer"},
            "ingredients": {"type": "array", "items": {"type": "string"}},
            "new": {"type": "boolean"},
        },
    }}},
}  # fmt: skip


class DinnerIdeasUnavailableError(Exception):
    pass


class OpenAIDinnerIdeas:
    def __init__(self, settings: OpenAISettings, client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = client

    async def suggest(
        self, *, people: Sequence[Prefs], cook: str | None, minutes: int,
        recent: Sequence[str], turned_down: Sequence[str], today: date,
    ) -> list[Idea]:  # fmt: skip
        notes = {
            "today": f"{today:%A}", "people": [
                {"name": p.name, "diet": p.diet, "dislikes": p.dislikes,
                 "favourites": p.favourites} for p in people
            ],
            "eaten_lately": list(recent), "turned_down_lately": list(turned_down),
        }  # fmt: skip
        body = {
            "model": self._settings.review_model,
            "messages": [
                {"role": "system", "content": PROMPT.format(minutes=minutes,
                                                            cook=cook or "whoever cooks")},
                {"role": "user", "content": json.dumps(notes)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "dinner_ideas", "strict": True, "schema": SCHEMA},
            },
        }  # fmt: skip
        try:
            response = await self._client.post(
                f"{self._settings.api_base_url}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {self._settings.api_key}"},
                timeout=self._settings.timeout_seconds,
            )
            response.raise_for_status()
            ideas = json.loads(response.json()["choices"][0]["message"]["content"])["ideas"]
            return [
                Idea(str(i["title"])[:80], max(5, min(240, int(i["minutes"]))),
                     tuple(str(x)[:60] for x in i["ingredients"][:15]), bool(i["new"]))
                for i in ideas[:3]
            ]  # fmt: skip
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            raise DinnerIdeasUnavailableError("Couldn't get dinner ideas.") from error
