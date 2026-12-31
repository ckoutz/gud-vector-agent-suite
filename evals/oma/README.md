# Oma replay set

Texts from the household's real history since launch, each rewritten with made-up
names (Alex, Sam, the dog Biscuit, Springfield, Dr. Jordan Lee, Pawtrex), plus general
questions. Rerun it after every change to Oma's instructions or tools, and to compare
models. It reads and writes no household: every tool answers from the case's canned
results.

| Path | What |
| --- | --- |
| `cases/texts.json` | One case per real text: earlier texts, canned tool results (`results` overrides what a tool returns, such as a change's own reply or refusal), what Oma must and must not do, and where the miss came from (`from`). Cases marked `needs_picture` go through the picture path and are read by hand for now. |
| `cases/scenarios.json` | 230 made-up texts by category (calendar, chores, shopping, to-dos, repeats, dates and more), for a wider round than the replay set: `--set scenarios`. |
| `cases/general.json` | General questions, some mixed with a household action, some that should point to a professional. `rubric` says what a good answer covers. |
| `replay.py` | Oma's real instructions and tools from the code, the canned tool loop, and the grading. |
| `fakes.py` | A scripted right answer and a careless one, so the grading is tested without a model. |
| `live.py` | The only network code: an OpenAI-compatible endpoint (OpenRouter by default) and the judges. |
| `candidates.json` | Models to compare. Nothing here changes Oma's model in production. |

No network, no key (checks the grading):

```bash
PYTHONPATH=src:evals uv run python -m oma.cli
```

Live, made-up data only:

```bash
OPENROUTER_API_KEY=... PYTHONPATH=src:evals uv run python -m oma.cli --live luna terra
OPENROUTER_API_KEY=... PYTHONPATH=src:evals uv run python -m oma.cli --live --set general --judge
```

Graded per case: the right tool called (with key arguments), no forbidden tool, no
needless question, no blank answer, no "can't" where she can, and the key facts in the
reply. General answers are also scored 1 to 5 by two judge models for quality, honesty
about uncertainty, and how they would sound read aloud. Speed and cost per text come
from the endpoint.
