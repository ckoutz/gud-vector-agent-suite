"""Tap to talk on the counter screen.

The screen records only while its mic button is held, posts the clip, and
gets Oma's answer back as text and speech. The clip is held in memory just
long enough to turn it into text; it is never stored.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

SAMPLE = "Hi, I'm Oma. Did you eat today? Take a jacket, it's cold out."
MAX_AUDIO_BYTES = 2 * 1024 * 1024
ASKS_PER_HOUR = 60


class SpeechPort(Protocol):
    async def transcribe(self, audio: bytes, mime: str) -> str: ...

    async def speak(self, text: str) -> bytes: ...


#: (household, what was said, conversation ref) -> Oma's reply.
Answer = Callable[[UUID, str, str], Awaitable[str]]


@dataclass(frozen=True)
class HouseholdVoice:
    speech: SpeechPort
    answer: Answer
