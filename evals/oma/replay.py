"""Replays Oma's test texts against a model and grades what she did.

Each case is one text from the household's real history, rewritten with
made-up names (Alex, Sam, the dog Biscuit, Springfield). Oma gets her real
instructions and tool list from the code; every tool answers from the case's
canned results, so nothing reads or writes a household. Network access lives
only in ``live.py``.
"""

from __future__ import annotations

import json
import re
import statistics
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gvas.composition.household_tools import MOM_BOT_PROMPT, READ_TOOLS, mom_bot_change_tools
from gvas.domain.owner_assistant import OWNER_ASSISTANT_MAX_TOOL_ROUNDS

CASES = Path(__file__).parent / "cases"
NOW = "Friday 2026-12-18, 7:00 PM PST"
HOUSEHOLD = "The Alex household"
MAX_ROUNDS = OWNER_ASSISTANT_MAX_TOOL_ROUNDS
PEOPLE = [
    {"name": "Alex", "also_called": ["Alexander"]},
    {"name": "Sam", "also_called": []},
    {"name": "Biscuit", "also_called": []},
]
# The household's changes made at once (with undo); the rest wait for YES.
INSTANT = frozenset(
    "change_add_reminder change_reminder_repeat change_add_chore change_start_timer "
    "change_stop_timer change_add_groceries change_check_groceries change_add_sticker "
    "change_add_day_sticker change_yearly_sticker change_done_chore change_done_chart_day "
    "change_house change_house_profile change_log change_add_event change_add_yearly "
    "change_move_event".split()
)
CANT = re.compile(r"\b(can't|cannot|can not|unable|not able|don't have a (tool|way))\b", re.I)

Message = dict[str, Any]
#: One model turn: the messages and tools in, the assistant message and its cost out.
Complete = Callable[[list[Message], list[Message], bool], Awaitable[tuple[Message, float, int]]]


def load(name: str) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads((CASES / f"{name}.json").read_text("utf-8"))
    return cases


def oma_tools() -> list[dict[str, Any]]:
    """Oma's household tools exactly as the code gives them to the model."""

    specs = [*READ_TOOLS, *(change.spec for change in mom_bot_change_tools(None))]  # type: ignore[arg-type]
    return [
        {"type": "function", "function": {
            "name": spec.name, "description": spec.description,
            "parameters": {"type": "object", "additionalProperties": False,
                           "required": list(spec.parameters),
                           "properties": dict(spec.parameters)}}}
        for spec in specs
    ]  # fmt: skip


def canned(case: dict[str, Any], name: str, args: dict[str, Any]) -> Any:
    if name == "people":
        return PEOPLE
    if name in case.get("refuses", {}):
        return {"error": case["refuses"][name]}
    if name.startswith("change_"):
        what = next((str(args[k]) for k in ("title", "what", "items", "label") if args.get(k)), "")
        said = f"{name.removeprefix('change_').replace('_', ' ')}: {what}"
        if name in INSTANT:
            return {"done": said, "status": "done already, no YES needed"}
        return {"proposed": f"{said}?",
                "status": "not done: the owner must reply YES first; the system asks"}  # fmt: skip
    reads: dict[str, Any] = case.get("reads", {})
    return reads.get(name, {"events": [], "complete": True} if name == "calendar" else [])


@dataclass
class Result:
    id: str
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    #: Every tool the model tried, malformed calls included.
    tried: list[str] = field(default_factory=list)
    text: str = ""
    seconds: float = 0.0
    cost: float = 0.0
    tokens: int = 0
    error: str | None = None


async def replay(case: dict[str, Any], complete: Complete, clock: Callable[[], float]) -> Result:
    messages: list[Message] = [
        {"role": "system", "content": MOM_BOT_PROMPT},
        {"role": "system", "content": f"Business: {HOUSEHOLD}. Now: {NOW}."},
        *({"role": role, "content": text} for role, text in case.get("history", [])),
        {"role": "user", "content": case["text"]},
    ]
    tools = oma_tools()
    result, started = Result(case["id"]), clock()
    try:
        for round_number in range(MAX_ROUNDS + 1):
            message, cost, tokens = await complete(messages, tools, round_number == MAX_ROUNDS)
            result.cost += cost
            result.tokens += tokens
            calls = message.get("tool_calls") or []
            if not calls:
                result.text = str(message.get("content") or "").strip()
                break
            messages.append({"role": "assistant", "content": message.get("content") or "",
                             "tool_calls": calls})  # fmt: skip
            for call in calls:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = None
                result.tried.append(name)
                if isinstance(args, dict):  # as production: a malformed call does nothing
                    result.calls.append((name, args))
                    answer = canned(case, name, args)
                else:
                    answer = {"error": "arguments must be a JSON object"}
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps(answer)})  # fmt: skip
    except Exception as error:  # noqa: BLE001 - one model failing is a score, not a crash
        result.error = repr(error)[:300]
    result.seconds = clock() - started
    return result


@dataclass(frozen=True)
class Grade:
    ok: bool
    why: tuple[str, ...]
    unneeded_question: bool
    blank: bool


def grade(case: dict[str, Any], result: Result) -> Grade:
    if result.error:
        return Grade(False, (f"error: {result.error}",), False, False)
    expect: dict[str, Any] = case.get("expect", {})
    names = [name for name, _ in result.calls]
    changed = any(name.startswith("change_") for name in names)
    text, why = result.text, []
    blank = not text
    if blank:
        why.append("blank answer")
    wanted = expect.get("call", [])
    if wanted and not set(wanted) & set(names):
        why.append(f"didn't call {'/'.join(wanted)}")
    if expect.get("times") and sum(name in wanted for name in names) < expect["times"]:
        why.append(f"called {wanted[0]} fewer than {expect['times']} times")
    for never in expect.get("never", []):
        tried = changed or any(name.startswith("change_") for name in result.tried)
        if (never == "change_*" and tried) or never in names or never in result.tried:
            why.append(f"called {never}")
    for key, value in expect.get("args", {}).items():
        got = [str(args.get(key)) for name, args in result.calls if name in wanted]
        if not any(value.lower() in g.lower() for g in got):
            why.append(f"{key} not {value!r} (got {got})")
    for key, values in expect.get("each", {}).items():
        got = [str(args.get(key)) for name, args in result.calls if name in wanted]
        for value in values:
            if not any(g.startswith(value) for g in got):
                why.append(f"no call with {key} {value!r}")
    if expect.get("notabout") and any(
        args.get("about") == expect["notabout"] for _, args in result.calls
    ):
        why.append(f"put it on {expect['notabout']}")
    asked = "?" in text and not changed
    unneeded = asked and not (expect.get("ask") or expect.get("must_ask"))
    if unneeded:
        why.append("asked an unneeded question")
    if expect.get("must_ask") and not asked:
        why.append("should have asked")
    if expect.get("no_cant") and CANT.search(text):
        why.append("said can't")
    for options in expect.get("says", []):
        if not any(option.lower() in text.lower() for option in options):
            why.append(f"reply lacks {options[0]!r}")
    for word in expect.get("notsays", []):
        if word.lower() in text.lower():
            why.append(f"reply says {word!r}")
    return Grade(not why, tuple(why), unneeded, blank)


def summary(cases: Sequence[dict[str, Any]], results: Sequence[Result]) -> dict[str, Any]:
    by_id = {case["id"]: case for case in cases}
    grades = [grade(by_id[r.id], r) for r in results]
    seconds = sorted(r.seconds for r in results if not r.error)
    return {
        "passed": sum(g.ok for g in grades),
        "cases": len(results),
        "unneeded_questions": sum(g.unneeded_question for g in grades),
        "blank": sum(g.blank for g in grades),
        "errors": sum(bool(r.error) for r in results),
        "median_seconds": round(statistics.median(seconds), 1) if seconds else None,
        "p90_seconds": round(seconds[max(0, int(len(seconds) * 0.9) - 1)], 1) if seconds else None,
        "cost_per_text": round(sum(r.cost for r in results) / len(results), 5) if results else 0,
        "failed": {r.id: list(g.why) for r, g in zip(results, grades, strict=True) if not g.ok},
    }


def replayable(cases: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Picture cases need the picture path and are read by hand for now."""

    return [case for case in cases if not case.get("needs_picture")]
