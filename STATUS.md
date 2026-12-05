# Güd Vector — Project Status Dashboard

**Last updated 2026-12-05 08:05 UTC**

## Where we are

A big day of merges: GVAS merged #99–#115 (scheduling engine V1a–V1e, household counter calendar / Mom Bot, chores, counter-screen to-dos and events) and the site merged #49–#57 (the `/display` household screen and cork board). GVAS main `b81f395` (#115) passed CI. The production web service serves the #115 route (`/v1/household/display/events/{event_id}/undo` is in `/openapi.json`), so the backend appears current. **Vercel production is behind:** it is on `7ae89bd`, while site main `5210e43` (#57 plus three commits) failed to deploy with "Deployment rate limited — retry in 24 hours". The same rate limit is why every open site PR shows failing checks. GVAS `/healthz` returns 200, `/health` returns 404, and both site domains reach GVAS through `/q/<token>`. gudvector.com is up. Telnyx toll-free is **Verified** and the Stripe sandbox webhook is enabled with 7 events. Six PRs are open: GVAS #116 and #97, and site #58–#61 (#59→#60→#61 are stacked). The Devin git proxy still returns HTTP 403, so PR state, CI and this commit went through the GitHub API.

## Demo pipeline

Status comes from public GET probes, provider APIs and GitHub deployment records. This pass was read-only: it did not book, send messages, sign in, or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. Scheduling engine V1a–V1e (#99–#105) is merged and deployed, with Calendly as the per-business default. The optional `/calendly/events` webhook still returns 404. |
| Quote drafting | LIVE | Slack and Telnyx owner flows run on `b81f395`. |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural "yea"-style yeses are in GVAS #97 (PR OPEN, clean). |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 with "couldn't find" on both domains. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. |
| Customer portal | LIVE | Served from Vercel prod `7ae89bd`. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed and the site chat widget is live. |

Household display (new track): the GVAS side is LIVE through #115. Site `/display` is LIVE through #54/#56. Site #57 is **MERGED-NOT-DEPLOYED** because of the Vercel rate limit. Chores column (#58), iPad to-dos (#59), iPad events (#60) and picture cards (#61 + GVAS #116) are **PR OPEN**.

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#116](https://github.com/ckoutz/gud-vector-agent-suite/pull/116) | Cork board pictures: texted pictures become cards (photos, invitations, mail), pins, shelf, delete with 24-hour undo | `main` | Mergeable (state still computing) | 5/5 passed | 1h 6m | **1.** Merge before site #61 (its backend), then deploy web. |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | Clean | 5/5 passed | 44d 4h | **2.** Independent. Bundle it into the same web deploy as #116. |
| gudvector-site | [#58](https://github.com/ckoutz/gudvector-site/pull/58) | Display: Today's chores (recurring) in the side column, between Coming up and Mom Bot | `main` | Mergeable (unstable) | Vercel rate-limited (`gudvector-site`, `larkspur-dashboard`); `gudvector-sitev2` passed; Devin Review passed | 1h 39m | **3.** Independent. Its backend (#113) is merged. |
| gudvector-site | [#59](https://github.com/ckoutz/gudvector-site/pull/59) | Cork board: add one-time to-dos from the iPad (+ on each sticky and the board), delete ones added here | `main` | Mergeable (unstable) | All 3 Vercel checks rate-limited; Devin Review passed | 1h 22m | **4.** Stack base. Its backend (#114) is merged. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `#59` branch (stacked) | Mergeable (unstable) | All 3 Vercel checks rate-limited; Devin Review passed | 1h 16m | **5.** Merge after #59. Its backend (#115) is merged. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `#60` branch (stacked) | Mergeable (unstable) | All 3 Vercel checks rate-limited; Devin Review passed | 1h 0m | **6.** Merge after #60 and after GVAS #116 is deployed. |

The site CI failures are Vercel deploy rate limits, not build errors. Site merges will not reach production until the limit clears.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `b81f395` (#115), 2026-12-05 07:57 UTC. CI passed 4/4 (ruff, mypy, pytest, alembic). |
| GVAS Railway production | The GitHub deployment record for `b81f395` is `success`. The live `/openapi.json` (58 paths) includes the #115 undo route, so web is running #115. |
| GVAS HTTP probes | `/health` **404** (397 ms), fallback `/` **404** (391 ms). The app's `/healthz` returns **200** `{"status":"ok"}` (344 ms). |
| Larkspur demo on Railway | GitHub deployment record for `b81f395` is `success`. The demo host was not probed. |
| gudvector-site main | `5210e43` (#57), 2026-12-05 06:25 UTC. Its Vercel status is **failure: "Deployment rate limited — retry in 24 hours"**. |
| Vercel production | Latest `Production – gudvector-site` deployment is `7ae89bd` (06:09 UTC, success). That is **4 commits behind main**: #57's work-trip wording, wrapped Coming up titles and the wider side-column fetch. |
| gudvector-site.vercel.app | `/` **200** (690 ms). `/q/nonexistent-token` **200** with "couldn't find" (1411 ms), so it is wired to GVAS. |
| gudvector.com | Resolves to `216.198.79.1`. `/` **200** (324 ms) with the Güd Vector title. `www` redirects with **308**. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking, and it is the default scheduler under the engine's per-business switch. `POST /calendly/events` returns **404** (webhook not mounted). Provider runtime is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner e-mail. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08 16:01 UTC). Campaign text status is unknown. |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**. The second endpoint `web-demo-5831.up.railway.app/webhooks/stripe` is also `enabled` with 7 events. |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, free-text quotes, intake, owner texts and Mom Bot. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [ ] Merge open PRs in dependency order: GVAS #116 → GVAS #97 → site #58 → site #59 → #60 → #61 (stacked; merge #61 only after GVAS #116 is deployed).
- [ ] **Vercel rate limit:** site main `5210e43` (#57) is not on production. Redeploy once the 24-hour limit clears (or upgrade the plan), and expect site merges to wait on the same limit.
- [ ] Trigger the Railway web deploy after merging GVAS #116/#97. Web does not auto-deploy on push; the worker does. Web currently serves #115.
- [x] GVAS #96, #98 and the scheduling engine #99–#105 are merged and deployed.
- [ ] Set `GVAS_CALENDLY_WEBHOOK_SIGNING_KEY` and register the Calendly webhook. `/calendly/events` still returns 404.
- [x] Namecheap: registrant WHOIS verification is done. gudvector.com resolves and returns 200.
- [x] gudvector.com DNS points at Vercel.
- [ ] Swap site_url/CORS/Telnyx URLs in the GVAS business config from gudvector-site.vercel.app to gudvector.com. Public checks can't confirm this.
- [x] Telnyx: toll-free verification is **Verified** (2026-10-08). Customer SMS stays consent-gated.
- [ ] Confirm whether the new Telnyx campaign text (matching the #35 consent wording) was approved. This dashboard can't check it.
- [ ] Fix intake threat-model finding **M1** before building more on the intake path.
- [ ] Update `docs/roadmap.md`. It last changed 2026-10-12 and doesn't list owner texts (#78–#98), the scheduling engine (#99–#105) or the household calendar/Mom Bot (#100–#116).
- [ ] Remove or disable the second Stripe webhook endpoint (`web-demo-5831.up.railway.app`). It is still enabled.
- [ ] Revoke temporary tokens given to Devin (Railway, Stripe test key, Calendly, Cloudflare R2, Telnyx, OpenRouter, Cursor, Vercel).
- [ ] Stripe: switch to live keys at production cutover. Stripe Connect for multi-tenant payouts is deferred.

## Roadmap

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) last changed on 2026-10-12 (`2348d85`), so it is stale.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and e-mail, worker logging, R2 storage and plan custody, cost ceilings, Calendly lookup, Slack/Telnyx quotes, hosted quotes and Stripe Checkout, customer portal and recurring quotes, AI booking and per-business intake, owner notifications and dashboard, SMS consent, reschedule/cancel with signed decision links, and channel-agnostic owner understanding (used by e-mail only).
- **In progress.** The September audit follow-ups, all four landed (#23, #25, #26, #28).
- **Next in order.** (1) Business-specific DOCX letterhead templates. (2) An office manager over Slack/SMS with owner-confirmed writes (design review pending; intake finding M1 is a prerequisite). (3) Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, a business-key contact form API, per-business timezone, and a customer-editable phone in the portal.

## Recent changes (merged, last 7 days)

**gud-vector-agent-suite** (all 2026-12-05 UTC)

- #115 Counter screen adds calendar events (add only), Undo within 5 minutes, logged, rate limited (07:57)
- #114 Counter screen adds one-time to-dos (and deletes only its own); person texted once an hour if they said yes (07:53)
- #113 Recurring chores: rules (fixed, first person home, turns), decided once a day, side column + Mom Bot (06:33)
- #112 Mom Bot: "Add dentist Tuesday at 2 PM for Cam" goes on Cam's calendar (06:29)
- #111 Household weather: home place, Open-Meteo forecast cached 30 min (05:58)
- #110 Household member aliases (05:55)
- #109 Mom Bot: short follow-ups use the thread (05:11)
- #108 Counter screen pairing code (04:30)
- #107 Household chores: stickies on the counter screen (04:36)
- #106 Mom Bot step 2: reminders and logs by text, Family calendar events, quiet hours (04:04)
- #105 Scheduling engine V1e: team calendars (00:40)
- #104 Scheduling engine V1d: owner connects Google, change notices, add/move/cancel visits (00:32)
- #103 Scheduling engine V1c: outside calendars (00:23)
- #102 Scheduling engine V1b: visit confirmations, reminders, one-visit change link (00:19)
- #101 Household counter calendar B: read-only display keys and endpoint (00:56)
- #100 Household counter calendar A: read-only copy of the family's Google calendars (00:42)
- #99 Scheduling engine V1a: engine, no-overlap guarantee, per-business switch (00:08)

**gudvector-site** (all 2026-12-05 UTC)

- #57 Display: work-trip wording; no vacation text in Coming up or Mom Bot (06:25, **not deployed**: Vercel rate limit)
- #56 Display weather: Day view strip and Week high/low (06:01)
- #55 Household display: full-screen "Mom Bot" home-screen app (05:58)
- #54 Cork board: stickies and cards shrink to fit; tap to enlarge (06:08)
- #53 Display: multi-day all-day events in Coming up and Mom Bot (06:00)
- #52 Household display: tap a name for one person's calendar (06:04)
- #51 Household display works with no client JS (Safari 16.2) (04:32)
- #50 Cork board with sticky piles and saved chore cross-offs (04:08)
- #49 Household counter calendar C: /display iPad screen (01:03)
