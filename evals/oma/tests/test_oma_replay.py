"""The Oma replay set stays runnable and honest: every case names tools Oma has,
uses only made-up people, and the grading tells a right answer from a careless one."""

from __future__ import annotations

import ast
import asyncio
import time
from pathlib import Path

from oma.fakes import careless, perfect
from oma.replay import load, oma_tools, replay, replayable, summary

OMA = Path(__file__).resolve().parents[1]
MADE_UP = {"Alex", "Sam", "Biscuit", "Pat", None, "Family", "family"}


def test_every_case_names_tools_oma_has_and_only_made_up_people() -> None:
    tools = {tool["function"]["name"] for tool in oma_tools()}
    for name in ("texts", "general"):
        cases = load(name)
        assert len({case["id"] for case in cases}) == len(cases)
        for case in cases:
            expect = case.get("expect", {})
            for tool in [*expect.get("call", []), *expect.get("never", [])]:
                assert tool == "change_*" or tool in tools, (case["id"], tool)
            for tool in case.get("reads", {}):
                assert tool in tools, (case["id"], tool)
            assert expect.get("args", {}).get("about") in MADE_UP, case["id"]


def test_the_set_holds_the_household_texts_and_the_general_questions() -> None:
    assert len(load("texts")) >= 35
    assert len(load("general")) >= 10
    assert all(case.get("rubric") for case in load("general"))


def test_a_right_answer_passes_every_case_and_a_careless_one_fails_them() -> None:
    for name in ("texts", "general"):
        cases = replayable(load(name))
        right = summary(cases, [asyncio.run(replay(c, perfect(c), time.monotonic)) for c in cases])
        wrong = summary(cases, [asyncio.run(replay(c, careless(c), time.monotonic)) for c in cases])
        assert right["failed"] == {}, right["failed"]
        assert wrong["passed"] < len(cases) // 4, wrong["passed"]


def test_only_live_speaks_to_the_network() -> None:
    for path in sorted(OMA.rglob("*.py")):
        if path.name in ("live.py", "cli.py"):
            continue
        tree = ast.parse(path.read_text("utf-8"))
        roots = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                 for a in n.names}  # fmt: skip
        roots |= {n.module.split(".")[0] for n in ast.walk(tree)
                  if isinstance(n, ast.ImportFrom) and n.module}  # fmt: skip
        assert not roots & {"httpx", "requests", "urllib", "socket", "openai"}, path
