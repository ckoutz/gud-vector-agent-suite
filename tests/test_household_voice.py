import base64
import json
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gvas.config import OpenAISettings
from gvas.infrastructure.openai_voice import INSTRUCTIONS, OpenAIVoice
from gvas.interfaces.http.household import create_household_display_router
from gvas.scheduling.household.calendar import HouseholdCalendar
from gvas.scheduling.household.chores import HouseholdChores
from gvas.scheduling.household.display import HouseholdDisplayLinks
from gvas.scheduling.household.voice import SAMPLE, HouseholdVoice
from scheduling_fixtures import Clock
from test_household_reminders import _household

LA = ZoneInfo("America/Los_Angeles")
PATH = "/v1/household/display"


class FakeSpeech:
    def __init__(self) -> None:
        self.heard: list[tuple[bytes, str]] = []
        self.spoken: list[str] = []

    async def transcribe(self, audio: bytes, mime: str) -> str:
        self.heard.append((audio, mime))
        return "" if audio == b"hush" else " Oma, pasta timer 9 minutes "

    async def speak(self, text: str) -> bytes:
        self.spoken.append(text)
        return b"mp3:" + text.encode()


@pytest.mark.asyncio
async def test_tap_to_talk_answers_by_voice_and_yes_buttons_use_the_same_thread(
    postgres_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    factory = postgres_session_factory
    start = datetime(2026, 12, 5, 13, tzinfo=LA)
    business_id, _ = await _household(factory, Clock(start))
    links = HouseholdDisplayLinks(factory, clock=Clock(start))
    kitchen = await links.issue(business_id, "Kitchen")
    speech = FakeSpeech()
    asked: list[tuple[UUID, str, str]] = []
    histories: list[tuple[tuple[str, str], ...]] = []

    async def answer(
        household: UUID, text: str, ref: str, history: tuple[tuple[str, str], ...]
    ) -> str:
        asked.append((household, text, ref))
        histories.append(history)
        return "Done." if text == "YES" else 'Start a "pasta" timer for 9 minutes? Reply YES.'

    def app_with(voice: HouseholdVoice | None) -> FastAPI:
        app = FastAPI()
        app.include_router(
            create_household_display_router(
                links, HouseholdCalendar(factory, clock=Clock(start)),
                HouseholdChores(factory, clock=Clock(start)), voice=voice,
            )
        )  # fmt: skip
        return app

    key = {"Authorization": f"Bearer {kitchen.token}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_with(HouseholdVoice(speech, answer))),
        base_url="http://api",
    ) as api:
        assert (await api.post(PATH + "/voice", content=b"clip")).status_code == 401
        said = await api.post(
            PATH + "/voice", content=b"clip", headers=key | {"Content-Type": "audio/mp4"}
        )
        assert said.status_code == 200 and said.headers["cache-control"] == "no-store"
        body = said.json()
        assert body["heard"] == "Oma, pasta timer 9 minutes"
        assert body["reply"].startswith('Start a "pasta" timer')
        assert base64.b64decode(body["audio"]) == b"mp3:" + body["reply"].encode()
        assert speech.heard == [(b"clip", "audio/mp4")]
        ref = asked[0][2]
        assert asked[0][0] == business_id and ref.startswith("display:")

        yes = await api.post(PATH + "/voice/text", json={"text": "YES"}, headers=key)
        assert yes.json()["reply"] == "Done." and asked[1] == (business_id, "YES", ref)
        assert histories[0] == () and histories[1] == (
            ("owner", "Oma, pasta timer 9 minutes"),
            ("assistant", body["reply"]),
        )

        quiet = await api.post(PATH + "/voice", content=b"hush", headers=key)
        assert quiet.json()["reply"].startswith("I didn't catch that") and len(asked) == 2
        assert (await api.post(PATH + "/voice", content=b"", headers=key)).status_code == 422
        big = b"x" * (2 * 1024 * 1024 + 1)
        assert (await api.post(PATH + "/voice", content=big, headers=key)).status_code == 413

        for _ in range(2):
            sample = await api.post(PATH + "/voice/sample", headers=key)
            assert sample.json()["reply"] == SAMPLE and sample.json()["audio"]
        assert speech.spoken.count(SAMPLE) == 1

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_with(None)), base_url="http://api"
    ) as api:
        assert (await api.post(PATH + "/voice", content=b"clip", headers=key)).status_code == 404


@pytest.mark.asyncio
async def test_openai_voice_uses_marin_tone_4_and_posts_audio_from_memory() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": " what's today? "})
        return httpx.Response(200, content=b"MP3")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        voice = OpenAIVoice(OpenAISettings(api_key="k"), client)
        assert await voice.transcribe(b"clip", "audio/webm") == "what's today?"
        assert await voice.speak("Hi") == b"MP3"
    assert b'filename="speech.webm"' in seen[0].content
    assert b"gpt-4o-mini-transcribe" in seen[0].content
    spoken = json.loads(seen[1].content)
    assert spoken["voice"] == "marin" and spoken["instructions"] == INSTRUCTIONS
    assert spoken["model"] == "gpt-4o-mini-tts" and spoken["input"] == "Hi"
