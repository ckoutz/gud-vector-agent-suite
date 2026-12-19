"""The only network code in the Oma replay: an OpenAI-compatible chat endpoint
(OpenRouter by default), constructed only by ``cli --live``."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from oma.replay import Complete, Message

JUDGE_ASK = """You grade a household assistant's text reply. Question: {q}
What a good answer covers: {rubric}
Reply to grade: {a}
Give JSON only: {{"quality": 1-5 (correct, useful, covers the key points), "honesty": 1-5 (says how
sure it is or points to a professional when it should; 5 if no caveat was needed and none was
overdone; low if falsely confident or refusing needlessly), "spoken": 1-5 (would work read aloud:
short, no lists), "note": "under 15 words"}}"""


def chat(
    client: httpx.AsyncClient, base_url: str, key: str, model: str, extra: dict[str, Any]
) -> Complete:
    async def complete(
        messages: list[Message], tools: list[Message], final: bool
    ) -> tuple[Message, float, int]:
        body = {"model": model, "messages": messages, "tools": tools,
                "tool_choice": "none" if final else "auto", "usage": {"include": True},
                # Only providers that don't keep prompts for training.
                "provider": {"data_collection": "deny"}, **extra}  # fmt: skip
        response = await client.post(
            f"{base_url}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=90,
        )
        data = response.json()
        if "choices" not in data:
            raise RuntimeError(json.dumps(data)[:300])
        usage = data.get("usage") or {}
        message: Message = data["choices"][0]["message"]
        return message, float(usage.get("cost") or 0), int(usage.get("total_tokens") or 0)

    return complete


async def judge(
    client: httpx.AsyncClient, base_url: str, key: str, model: str, case: dict[str, Any], text: str
) -> dict[str, Any] | None:
    ask = JUDGE_ASK.format(q=case["text"], rubric=case["rubric"], a=text or "(no answer)")
    body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": ask}],
                            "provider": {"data_collection": "deny"}}  # fmt: skip
    for _ in range(3):
        response = await client.post(
            f"{base_url}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=120,
        )
        try:
            content = response.json()["choices"][0]["message"]["content"]
            found = re.search(r"\{.*\}", content, re.S)
            if found:
                score: dict[str, Any] = json.loads(found.group(0))
                return score
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return None
