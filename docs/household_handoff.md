# Household (Oma) handoff

State as of Dec 30, 2026, 8:50 PM PT. Switches were read from Railway (production
web and worker services); nothing was changed to write this.

## Standing limits

- **Public repository.** No keys, tokens, phone numbers or real household names in
  code, tests, docs or PRs. Tests and evals use made-up people (Alex, Sam, Biscuit)
  and made-up numbers (`+1925555xxxx`). `tests/test_pilot_words.py` fails if Oma's
  wording names the real household.
- **No real keys in chat.** Keys live in Railway variables and Devin secrets only.
  One-time codes (iPad pairing, Claude connector) go through a secure prompt.
- **Pilot not launched.** `GVAS_PILOT_ENABLED` and `GVAS_PILOT_PAYMENTS_LIVE` are off.
- **Texts go only to the owner and the second member, as set up.** The second member gets texts only because
  they joined with her own code and replied YES. No one else is texted. Testing never
  texts anyone.
- **Google:** Oma writes only the event adds, moves and cancels asked for by text.
  Never test on the real family calendars.
- **Güd Vector business:** code, pages, Calendly and Stripe pieces stay as they are.

## Switches

Railway variables. Changing one restarts that service by itself. "Default" means
the variable isn't set.

| Switch | What it does | Web | Worker | Turn off |
| --- | --- | --- | --- | --- |
| `GVAS_TELNYX_HOUSEHOLD_SELF_JOIN` | A member joins Oma by texting a one-time code from their own phone | **on** | **on** | `false` on web and worker |
| `GVAS_OPENAI_HOUSEHOLD_VOICE_STREAM` | Faster voice: Oma's answer plays as it's made | **on** | default (off, not used) | `false` on web; the iPad plays the whole reply as before |
| `GVAS_HOUSEHOLD_CONNECTOR_ENABLED` | Read-only Claude connector (shared chores and shopping) | **on** | default (off, not used) | `false` on web; its addresses answer "not found" |
| `GVAS_HOUSEHOLD_SCREEN_TIMER_TEXTS` | Kitchen timer texts the people it's for | off | off | already off; to turn on, `true` on **both** |
| `GVAS_HOUSEHOLD_SCREEN_CALENDAR_INDEX` | Calendar word-search index | off | off | already off |
| `GVAS_HOUSEHOLD_SCREEN_CALENDAR_DRIFT` | Nightly count of calendar copy vs Google (read only) | off | off | already off |
| `GVAS_PILOT_ENABLED`, `GVAS_PILOT_PAYMENTS_LIVE` | Pilot families and their payments | off | off | already off |
| `GVAS_DEMO_MODE` | Business demo mode | off | off | already off |

Connector, per household and per assistant (`gvas-household-setup`, see
`src/gvas/interfaces/household_setup.py`):

- Checklist: chores **on**, shopping **on**, nothing else exists yet.
  `connector-allow --household <uuid> --chores off --shopping off` turns them off.
- One assistant only: `connector-links` lists them, `connector-revoke --link <uuid>`
  cuts one off.
- Everything off: `GVAS_HOUSEHOLD_CONNECTOR_ENABLED=false`.

Texts to one person stop with `consent --member <name> --revoke`.

## Live

- **Counter iPad:** calendars with rings and day stickers, chores, stickies, the
  Pinboard (cards, pictures, screen saver), groceries, kitchen timers, flight, and
  Oma by voice.
- **Oma by text (the owner, and the second member since they joined):**
  - **Calendar:** add, move ("move it to Thursday", "make it 7") and cancel events,
    with undo.
  - **Lists and chores:** reminders, chores, to-dos on stickies, shopping, house
    memory and logs.
  - **Texts Oma sends:** the 7 AM morning text, and reminders that wait out quiet
    hours (9 PM to 7 AM).
  - **Recent fixes:** a bare "done" after a reminder marks that reminder done. A
    yearly date already saved isn't added twice. "Undo - reason" still undoes.

## Built but off

- **Timer texts:** the "Who is it for?" row on the timer, and the worker texts each
  person once when the timer ends.
  - Only people who said YES get a text, and it goes out in quiet hours too.
  - No text if the worker gets to it more than 10 minutes late.
  - At most 20 timer texts per person per day.
- **Calendar word-search index:** built, but Oma doesn't search it yet. Searching
  notes would change her answers.
- **Drift check:** tested on a made-up calendar only. No test Google calendar is
  connected.
- **Pilot service:** not launched.

## In progress

- **[#233](https://github.com/ckoutz/gud-vector-agent-suite/pull/233), long-reply
  fit:** a reply too long for one text is cut at a line and says how many more.
  Review, tests and the full local suite pass. Its CI database check failed because
  Postgres couldn't be downloaded. Waiting on the owner: merge or wait.
- **Connector stages 2 to 5:** a plan only, posted in Slack. Nothing gets built
  without the owner's go on each stage.
- **Older open PRs not touched this round:** #187 and #97 here, and gudvector-site
  #60 to #63. Check them before merging; parts may already be on main.

## Known open problems

- **Telnyx refusals:** 3 replies to the second member were refused with HTTP 403 and no
  reason stored. One 3,181-character reply was refused with HTTP 400; #233 fixes
  that kind.
- **Duplicates on the second member's list:** 4 birthdays that are already on Family, and extra
  cake stickers. Not cleaned up, pending their say.
- **Stickers:** Oma can't take a sticker off a day.
- **Pictures:** a picture of an invitation can't always become a calendar event.
- **Replay cases that fail every time, on main too:**
  - `house-list-old-reference` and `next-dose-no-repeat`.
  - `done-after-reminder`: since #232 a bare "done" is handled before Oma sees it,
    so this case is out of date.
- **CI:** GitHub Actions often can't pull `postgres:16` ("Data limit exceeded").
  Run the full suite locally.
- **Railway:** a temporary SSH key and a Railway token are still in place. Delete
  both when the queue is done.
- **OpenRouter test credit:** about $3.11 left. One replay run of 46 texts costs
  about $0.03, and one run of the 230 scenarios about $0.15. Production Oma doesn't
  use it.

## Tests

- **Unit and integration:** `uv run pytest`. The household tests need Postgres:
  `GVAS_TEST_DATABASE_URL=postgresql+asyncpg://...`.
- **Replay set** (46 real texts, rewritten with made-up names) and **scenarios**
  (230 made-up texts by category), in `evals/oma/` (see its README):

  ```bash
  PYTHONPATH=src:evals uv run python -m oma.cli                       # grading only, no key
  OPENROUTER_API_KEY=... PYTHONPATH=src:evals uv run python -m oma.cli --live luna
  OPENROUTER_API_KEY=... PYTHONPATH=src:evals uv run python -m oma.cli --live luna --set scenarios
  ```

  Keep `--parallel` at 3 or below; 4 or more at once hits OpenRouter's credit limit
  (402).
- **Rule for any change to Oma's wording or tools:**
  1. Update the prompt hash in `tests/test_pilot_words.py`.
  2. Run the replay set 3 times on main and 3 times on the branch.
  3. Merge only if the cases that fail are the same on both.
