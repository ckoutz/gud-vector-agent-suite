"""Scripted models for the no-network run: one does each case right, one asks
instead of acting. Both prove the grading, not Oma."""

from __future__ import annotations

import json
from typing import Any

from oma.replay import Complete, Message


def _calls(case: dict[str, Any]) -> list[Message]:
    expect = case.get("expect", {})
    wanted = expect.get("call", [])
    if not wanted:
        return []
    args = dict(expect.get("args", {}))
    each = (
        [
            dict(zip(expect["each"], row, strict=True))
            for row in zip(*expect["each"].values(), strict=True)
        ]
        if expect.get("each")
        else []
    )
    calls = [{**args, **extra} for extra in each] or [args] * expect.get("times", 1)
    return [
        {"id": f"call-{n}", "type": "function",
         "function": {"name": wanted[0], "arguments": json.dumps(one)}}
        for n, one in enumerate(calls)
    ]  # fmt: skip


def _text(case: dict[str, Any]) -> str:
    expect = case.get("expect", {})
    said = " ".join(options[0] for options in expect.get("says", []))
    if expect.get("must_ask"):
        said += " Which one do you mean?"
    return (said or "All set.").strip()


def perfect(case: dict[str, Any]) -> Complete:
    async def complete(
        messages: list[Message], tools: list[Message], final: bool
    ) -> tuple[Message, float, int]:
        if messages[-1]["role"] != "tool" and not final and _calls(case):
            return {"role": "assistant", "content": "", "tool_calls": _calls(case)}, 0.0, 0
        return {"role": "assistant", "content": _text(case)}, 0.0, 0

    return complete


def careless(case: dict[str, Any]) -> Complete:
    async def complete(
        messages: list[Message], tools: list[Message], final: bool
    ) -> tuple[Message, float, int]:
        return {"role": "assistant", "content": "Sorry, I can't do that. What do you mean?"}, 0.0, 0

    return complete
