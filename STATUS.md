# Güd Vector — Project Status Dashboard

**Last updated 2026-12-05 14:05 UTC**

## Where we are

Both repos had a big week. GVAS merged 21 PRs (#99–#119): scheduling engine V1a–V1e and the household counter calendar / Mom Bot ("Oma") work. gudvector-site merged 9 (#49–#57), all for the `/display` household screen. GVAS main is `a8c5d3a` (#119). GitHub's Railway deployment record for that commit is `success`, and `/healthz` returns 200. **gudvector-site is blocked on Vercel:** main `5210e43` (#57) failed with "Deployment rate limited — retry in 24 hours", so production still runs `7ae89bd` (#54). Every open site PR has failing Vercel checks for the same reason. gudvector.com is up (200) and serves the quote portal. Telnyx toll-free is **Verified** and the Stripe sandbox webhook is enabled with seven events. Five GVAS PRs and six site PRs are open. #121 adds migration `0054` and two new dependencies. The Devin git proxy still returns HTTP 403, so PR state, CI data and this commit went through the GitHub API.

## Demo pipeline

Status comes from public GET probes, provider API results and GitHub deployment records. This pass was read-only: it did not book, send messages, sign in or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The contact form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. The scheduling engine (V1a–V1e, #99–#105) is merged, with Calendly as the per-business default. `POST /calendly/events` still returns 404 (webhook not mounted). |
| Quote drafting | LIVE | Slack and Telnyx owner flows are on `a8c5d3a`. |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are still PR OPEN in #97 (open since Oct 22). |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 with "couldn't find" on both gudvector-site.vercel.app and gudvector.com. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with seven events. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#120](https://github.com/ckoutz/gud-vector-agent-suite/pull/120) | Oma: one-time to-dos say "to-do", not "chore", in confirms and replies | `main` | Clean | All passed | 4h 33m | **1** |
| gud-vector-agent-suite | [#121](https://github.com/ckoutz/gud-vector-agent-suite/pull/121) | Household approvals: approve private requests on your own phone (number match, Web Push, texted YES 47) | `main` | Clean | All passed | 4h 26m | **2.** Adds migration `0054_household_approvals` and deps `py-vapid` and `http-ece`. |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | Clean | All passed on `287143e` (Oct 22) | 44d 10h | **3.** Stale: CI predates 22 merges, so re-run CI before merging. |
| gudvector-site | [#58](https://github.com/ckoutz/gudvector-site/pull/58) | Display: Today's chores (recurring) in the side column, between Coming up and Mom Bot | `main` | Unstable | Vercel failed (rate limit) on gudvector-site and larkspur-dashboard | 7h 39m | **1.** #63 also merges it in. |
| gudvector-site | [#59](https://github.com/ckoutz/gudvector-site/pull/59) | Cork board: add one-time to-dos from the iPad (+ on each sticky and the board), delete ones added here | `main` | Unstable | All 3 Vercel checks failed | 7h 22m | **2.** Base of the stack. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | #59 branch | Unstable | All 3 Vercel checks failed | 7h 16m | **3** (stacked on #59) |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | #60 branch | Unstable | All 3 Vercel checks failed | 7h 0m | **4** (stacked on #60) |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | #61 branch | Unstable | Vercel failed on gudvector-site and larkspur-dashboard | 5h 58m | **5** (stacked on #61) |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets (and #58's chores column merged in) | #62 branch | Unstable | Vercel failed on gudvector-site and larkspur-dashboard | 5h 22m | **6** (stacked on #62) |

Site stack: #59 → #60 → #61 → #62 → #63 (merge each base first), with #58 merged before or alongside it. The site PRs pair with GVAS #114–#119 (merged) and #120/#121 (open). Vercel checks fail because of the deploy rate limit, not build errors (see the main status below). Re-run them after the limit resets.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `a8c5d3a` (#119), 2026-12-05 09:25 UTC. Main CI passed (ruff, mypy, alembic, pytest). |
| GVAS Railway production | The latest GitHub deployment is `a8c5d3a`, 09:25 UTC, `success`. The live OpenAPI lists the `/v1/household/display/pictures/*` routes from #116. Whether the web service has #117–#119 can't be confirmed from public probes. |
| GVAS Railway HTTP probes | `/health` **404** (467 ms) and fallback `/` **404** (351 ms). The app's `/healthz` returns **200** `{"status":"ok"}` (392 ms). |
| Larkspur demo on Railway | The latest GitHub deployment is `a8c5d3a`, `success`. |
| gudvector-site main | `5210e43` (#57), 2026-12-05 06:25 UTC. **Vercel failed: "Deployment rate limited — retry in 24 hours"** on gudvector-site, gudvector-sitev2 and larkspur-dashboard. |
| gudvector-site Vercel production | The latest successful production deploy is `7ae89bd` (#54) at 06:09 UTC. **#57 is merged but not deployed.** |
| gudvector-site.vercel.app | `/` **200** (266 ms). `/q/nonexistent-token` **200** with "couldn't find" (1167 ms), so it reaches GVAS. `/portal` **200**. |
| gudvector.com | Resolves to `216.198.79.1` (Vercel). `/` **200** (262 ms) and `/q/nonexistent-token` **200** with "couldn't find" (387 ms). |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking. Runtime status is unknown. `POST /calendly/events` returns 404 (webhook not mounted). |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08 16:01 UTC). Campaign text status is unknown. |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**. The second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` with 7 events, but its host does not resolve in DNS. |
| Slack | `/slack/events` is wired on GVAS. Runtime status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Mom Bot/Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is configured. Runtime status is unknown. |

## Owner to-do

- [ ] **Vercel: deploy gudvector-site main `5210e43` (#57) after the deploy rate limit resets (~06:25 UTC Dec 6).** Production is on `7ae89bd`. Consider reducing the projects linked to this repo (gudvector-site, gudvector-sitev2, larkspur-dashboard all build every push).
- [ ] Merge GVAS #120, then #121 (migration `0054`, new deps). Re-run CI on #97 before merging it.
- [ ] Merge site #58, then the stack #59 → #60 → #61 → #62 → #63, once Vercel checks pass.
- [ ] Trigger the Railway web service deploy after backend merges, and confirm the web service runs `a8c5d3a` (#117–#119). Web does not auto-deploy on push; the worker does.
- [x] GVAS #99–#119 and site #49–#57 are merged.
- [x] Namecheap: WHOIS verification is done, gudvector.com resolves and returns 200.
- [x] gudvector.com DNS points at Vercel.
- [ ] Swap site_url/CORS/Telnyx URLs in the GVAS business config from gudvector-site.vercel.app to gudvector.com. Public checks can't confirm this.
- [x] Telnyx: toll-free verification is **Verified** (2026-10-08). Customer SMS stays consent-gated.
- [ ] Set `GVAS_CALENDLY_WEBHOOK_SIGNING_KEY` and register the Calendly webhook. `/calendly/events` returns 404.
- [ ] Fix intake threat-model finding **M1** before building more on the intake path.
- [ ] Update `docs/roadmap.md`. It was last changed 2026-10-12 and omits the owner-texts assistant, scheduling engine and household work.
- [ ] Remove or disable the dead Stripe webhook endpoint (`web-demo-5831.up.railway.app`).
- [ ] Revoke temporary tokens given to Devin (Railway, Stripe test key, Calendly, Cloudflare R2, Telnyx, OpenRouter, Cursor, Vercel).
- [ ] Stripe: switch to live keys at production cutover. Stripe Connect for multi-tenant payouts is deferred.

## Roadmap

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) last changed on 2026-10-12 (`2348d85`). It predates the owner-texts, scheduling engine and household work.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, worker logging, R2 storage and plan custody, cost ceilings, Calendly lookup, Slack/Telnyx quotes, hosted quotes and Stripe Checkout, customer portal and recurring quotes, AI booking and per-business intake, owner notifications and dashboard, SMS consent, booked-mode intake.
- **In progress.** The September audit follow-ups. All four are recorded as landed (#23, #25, #26, #28).
- **Next in order.** (1) Business-specific DOCX letterhead templates. (2) Office manager over Slack/SMS with owner-confirmed writes. Its design review is pending and intake finding M1 is a prerequisite. (3) Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies DOCX templates and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Channel-agnostic owner understanding for Slack/SMS, Stripe Connect payouts, business-key contact form API, per-business Calendly timezone, customer-editable phone in the portal.

## Recent changes (merged, last 7 days)

**gud-vector-agent-suite** (all 2026-12-05 UTC)

- #119 Household: Family can have to-dos; pets get no chores, to-dos or turns (09:25)
- #118 Flyers: clean title, address in Location; RSVP date offers a to-do due that day (08:51)
- #117 Oma: the household assistant's name in texts; "Oma," / "Hey Oma" prefixes are aliases (08:33)
- #116 Cork board pictures: texted pictures become cards, pins, shelf, delete with 24-hour undo (08:05)
- #115 Counter screen adds calendar events (add only), Undo within 5 minutes (07:57)
- #114 Counter screen adds one-time to-dos (and deletes only its own) (07:53)
- #113 Recurring chores: rules (fixed, first person home, turns), decided once a day (06:33)
- #112 Mom Bot: "Add dentist Tuesday at 2 PM for Cam" goes on Cam's calendar (06:29)
- #111 Household weather: Open-Meteo forecast cached 30 min (05:58)
- #110 Household member aliases (05:55)
- #109 Mom Bot: short follow-ups use the thread (05:11)
- #108 Counter screen pairing code (04:30)
- #107 Household chores: stickies on the counter screen, crossed off by display link or text (04:36)
- #106 Mom Bot step 2: reminders and logs by text, Family calendar events, quiet hours (04:04)
- #105 Scheduling engine V1e: team calendars (00:40)
- #104 Scheduling engine V1d: owner connects Google, change notices, add/move/cancel visits (00:32)
- #103 Scheduling engine V1c: outside calendars (busy-time mirror, sealed Google tokens) (00:23)
- #102 Scheduling engine V1b: visit confirmations, reminders, one-visit change link (00:19)
- #101 Household counter calendar B: read-only display keys and endpoint (00:56)
- #100 Household counter calendar A: read-only copy of the family's Google calendars (00:42)
- #99 Scheduling engine V1a: engine, no-overlap guarantee, per-business switch (00:08)

**gudvector-site** (all 2026-12-05 UTC)

- #57 Display: work-trip wording; no vacation text in Coming up or Mom Bot (06:25). **Not deployed (Vercel rate limit).**
- #54 Cork board: stickies and cards shrink to fit; tap to enlarge (06:08)
- #52 Household display: tap a name to show one person's calendar (06:04)
- #56 Display weather: Day view strip and Week high/low (06:01)
- #53 Display: multi-day all-day events in Coming up and Mom Bot (06:00)
- #55 Household display: full-screen "Mom Bot" home-screen app (05:58)
- #51 Household display: works with no client JS (Safari 16.2) (04:32)
- #50 Household counter calendar: Cork board with sticky piles and saved chore cross-offs (04:08)
- #49 Household counter calendar C: /display iPad screen (01:03)
