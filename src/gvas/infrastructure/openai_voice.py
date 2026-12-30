"""OpenAI speech for Oma's tap-to-talk: speech to text, and her voice back.

Audio is posted from memory and never written anywhere.
"""

from collections.abc import AsyncIterator
from typing import Final

import httpx

from gvas.config import OpenAISettings

STT_MODEL: Final = "gpt-4o-mini-transcribe"
TTS_MODEL: Final = "gpt-4o-mini-tts"
VOICE: Final = "marin"
#: Cameron's pick ("Marin, tone 4").
INSTRUCTIONS: Final = "Playfully bossy but loving, a smile in the voice."
_EXTENSIONS: Final = {"audio/mp4": "m4a", "audio/webm": "webm", "audio/ogg": "ogg",
                      "audio/wav": "wav", "audio/mpeg": "mp3"}  # fmt: skip


class OpenAIVoiceError(RuntimeError):
    pass


class OpenAIVoice:
    def __init__(self, settings: OpenAISettings, client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._settings.api_key}"}

    async def transcribe(self, audio: bytes, mime: str) -> str:
        name = "speech." + _EXTENSIONS.get(mime, "m4a")
        try:
            response = await self._client.post(
                f"{self._settings.api_base_url}/audio/transcriptions",
                data={"model": STT_MODEL, "response_format": "json"},
                files={"file": (name, audio, mime or "audio/mp4")},
                headers=self._headers(),
                timeout=30.0,
            )
            response.raise_for_status()
            text = response.json().get("text", "")
        except (httpx.HTTPError, ValueError) as error:
            raise OpenAIVoiceError("transcription failed") from error
        return str(text).strip()

    async def speak(self, text: str) -> bytes:
        try:
            response = await self._client.post(
                f"{self._settings.api_base_url}/audio/speech",
                json={"model": TTS_MODEL, "voice": VOICE, "input": text[:4096],
                      "instructions": INSTRUCTIONS, "response_format": "mp3"},
                headers=self._headers(),
                timeout=30.0,
            )  # fmt: skip
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise OpenAIVoiceError("speech failed") from error
        return response.content

    async def speak_stream(self, text: str) -> AsyncIterator[bytes]:
        """The same voice as ``speak``, as raw 24 kHz 16-bit mono PCM, passed
        on piece by piece as OpenAI makes it."""

        try:
            async with self._client.stream(
                "POST",
                f"{self._settings.api_base_url}/audio/speech",
                json={"model": TTS_MODEL, "voice": VOICE, "input": text[:4096],
                      "instructions": INSTRUCTIONS, "response_format": "pcm"},
                headers=self._headers(),
                timeout=30.0,
            ) as response:  # fmt: skip
                response.raise_for_status()
                async for piece in response.aiter_bytes():
                    yield piece
        except httpx.HTTPError as error:
            raise OpenAIVoiceError("speech failed") from error
