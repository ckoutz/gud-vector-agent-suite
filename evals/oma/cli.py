"""Run the Oma replay.

Without ``--live`` it replays every case against a scripted perfect answer and
a careless one, proving the grading works, with no network and no key:

    PYTHONPATH=evals uv run python -m oma.cli

Live, against the candidates in ``candidates.json`` (made-up data only):

    OPENROUTER_API_KEY=... PYTHONPATH=evals uv run python -m oma.cli --live luna terra
    ... --set general --judge
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from oma.fakes import careless, perfect
from oma.replay import Complete, load, replay, replayable, summary

CANDIDATES = Path(__file__).parent / "candidates.json"


async def run(cases: list[dict[str, Any]], complete_for: Any, parallel: int) -> list[Any]:
    gate = asyncio.Semaphore(parallel)

    async def one(case: dict[str, Any]) -> Any:
        async with gate:
            complete: Complete = complete_for(case)
            return await replay(case, complete, time.monotonic)

    return list(await asyncio.gather(*(one(case) for case in cases)))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", nargs="*", help="candidate names from candidates.json")
    parser.add_argument("--set", default="texts", choices=["texts", "general", "scenarios"])
    parser.add_argument("--judge", action="store_true", help="score general answers")
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("--json-out")
    args = parser.parse_args()
    cases = replayable(load(args.set))
    report: dict[str, Any] = {}
    if args.live is None:
        for name, script in (("perfect", perfect), ("careless", careless)):
            results = await run(cases, script, args.parallel)
            report[name] = summary(cases, results)
            print(name, {k: v for k, v in report[name].items() if k != "failed"})
        return
    import httpx

    from oma.live import chat, judge

    config = json.loads(CANDIDATES.read_text("utf-8"))
    base, key = config["endpoint"]["base_url"], os.environ[config["endpoint"]["api_key_env"]]
    async with httpx.AsyncClient() as client:
        for name in args.live or list(config["candidates"]):
            spec = config["candidates"][name]
            complete = chat(client, base, key, spec["model"], spec["extra"])
            results = await run(cases, lambda _case, c=complete: c, args.parallel)
            report[name] = summary(cases, results)
            report[name]["replies"] = {r.id: r.text for r in results}
            if args.judge and args.set == "general":
                by_id = {case["id"]: case for case in cases}
                scores = [
                    await judge(client, base, key, j, by_id[r.id], r.text)
                    for r in results
                    for j in config["judges"]
                ]
                for metric in ("quality", "honesty", "spoken"):
                    got = [float(s[metric]) for s in scores if s and metric in s]
                    report[name][metric] = round(sum(got) / len(got), 2) if got else None
            print(name, {k: v for k, v in report[name].items() if k not in ("failed", "replies")})
            for case_id, why in report[name]["failed"].items():
                print("   ", case_id, why)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=1), "utf-8")


if __name__ == "__main__":
    asyncio.run(main())
