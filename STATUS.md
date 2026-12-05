# Güd Vector — Project Status Dashboard

**Last updated 2026-12-05 02:06 UTC**

## Where we are

Seven GVAS PRs (#99–#105: the full scheduling engine V1a–V1e and household counter calendar A–B) and one site PR (#49: `/display` iPad screen) merged on 2026-12-05. GitHub recorded successful Railway deployments of GVAS main `4bfe819` on both production and demo, and Vercel production deployed site main `9058574`. Because Railway's web service does not auto-deploy on push (worker does), confirm or trigger a manual web deploy for the recent backend merges. GVAS `/healthz` (200) and both `gudvector-site.vercel.app` and `gudvector.com` (200, quote portal wired) are live; `POST /calendly/events` still returns 404. Telnyx toll-free verification is **Verified**, and the Stripe sandbox webhook is `enabled` with 7 events. Three independent PRs are open and clean with green CI: GVAS #97, GVAS #106, and site #50. The Devin git proxy returned HTTP 403, so PR state, CI, and this commit went through the GitHub API.

## Demo pipeline

Status reflects public GET/POST probes, provider API results, and GitHub deployment records. This pass was read-only, so it did not book, send messages, sign in, or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. Deployed contact form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are live; scheduling engine V1a–V1e (#99, #102–#105) is now merged (Calendly remains default). Optional `POST /calendly/events` webhook still returns 404. |
| Quote drafting | LIVE / MERGED-NOT-DEPLOYED | Existing Slack and Telnyx owner flows are live; confirm Railway web deploy covers #96/#98 and the Dec 5 backend merges (`4bfe819`). |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are in GVAS #97 (PR OPEN). |
| Email/SMS delivery | LIVE | Resend is wired and Telnyx toll-free verification is **Verified**. Customer SMS requires recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 with "couldn't find" on both `gudvector-site.vercel.app` and `gudvector.com`. |
| Stripe payment | LIVE (sandbox) | Production webhook `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` in Stripe test mode with 7 events. |
| Customer portal | LIVE | `/portal` and `/display` return 200 on Vercel (`9058574`). |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | Clean, mergeable | 4/4 CI passed (`ruff`, `mypy`, `pytest`, `alembic`) + Devin Review passed on `287143e` | 43d 23h (opened Oct 22 03:23 UTC) | **1.** Independent; merge before next web deploy. |
| gud-vector-agent-suite | [#106](https://github.com/ckoutz/gud-vector-agent-suite/pull/106) | Mom Bot step 2: reminders and logs by text, adding events to the Family calendar, quiet hours | `main` | Clean, mergeable | 4/4 CI passed (`ruff`, `mypy`, `pytest`, `alembic`) + Devin Review passed on `cc55539` | <1h (opened Dec 5 01:29 UTC) | **2.** Independent; merge before next web deploy. |
| gudvector-site | [#50](https://github.com/ckoutz/gudvector-site/pull/50) | Household counter calendar: Cork board view with handwritten per-person stickies (tick, then vanish) and made-up cards (step 3 preview) | `main` | Clean, mergeable | All Vercel previews + Devin Review passed on `87a5aa8` | <1h (opened Dec 5 01:17 UTC) | **3.** Independent; auto-deploys to Vercel on merge. |

None of the open PRs are stacked; all three target `main` independently and can merge in any order.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `4bfe819` (#101), 2026-12-05 00:56 UTC. Main CI 4/4 passed (`alembic`, `mypy`, `ruff`, `pytest`). |
| GVAS Railway production | Latest GitHub deployment `4bfe819`, 2026-12-05 00:57 UTC, `success`. Note: web service requires manual deploy after backend merges (worker auto-deploys). |
| GVAS Railway HTTP probes | `GET /health` **404** (385 ms), fallback `GET /` **404** (350 ms), `GET /healthz` **200** `{ "status": "ok" }` (399 ms). |
| Larkspur demo on Railway | Latest GitHub deployment `4bfe819`, 2026-12-05 00:57 UTC, `success`. |
| gudvector-site main & Vercel production | Main `9058574` (#49), 2026-12-05 01:03 UTC. `Production – gudvector-site` deployed `9058574` at 01:05 UTC (`success`). |
| gudvector-site.vercel.app | `/` **200** (322 ms), `/q/nonexistent-token` **200** with "couldn't find" (429 ms), `/portal` **200** (254 ms), `/display` **200** (192 ms). |
| gudvector.com | Resolves to `216.198.79.1` (Vercel). `/` **200** (380 ms), `/q/nonexistent-token` **200** with "couldn't find" (338 ms), `www.gudvector.com` redirects **308** to `https://gudvector.com/`. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking. `POST /calendly/events` returned **404** (393 ms; webhook not mounted). |
| Resend | Wired for contact forms, quote links, magic links and owner email. Live delivery status unknown (read-only pass). |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08 16:01 UTC). Separate campaign text status is unknown. |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is **`enabled`** with **7 events**. Demo endpoint `web-demo-5831.up.railway.app/webhooks/stripe` is also `enabled` with 7 events. |
| Slack | `/slack/events` is wired on GVAS. Live Slack status unknown (read-only pass). |
| OpenAI | Wired for review, free-text quotes, intake and owner texts. Runtime status unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is configured. Runtime status unknown. |

## Owner to-do

- [ ] **Merge open PRs:** GVAS [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) (natural yeses), GVAS [#106](https://github.com/ckoutz/gud-vector-agent-suite/pull/106) (Mom Bot step 2), and gudvector-site [#50](https://github.com/ckoutz/gudvector-site/pull/50) (Cork board view). All three are independent, clean, and have green CI.
- [ ] **Trigger Railway web service deploy** after backend merges (web does not auto-deploy on push; worker does). Confirm web is running `4bfe819` (and #97/#106 once merged) with latest migrations applied.
- [x] Scheduling engine V1a–V1e (GVAS #99, #102–#105) and household counter calendar A–C (GVAS #100–#101, site #49) are merged.
- [x] GVAS #96 and #98 and site #46 and #48 are merged.
- [ ] Decide on site branches `devin/1792644805-owner-calendar-views` → `devin/1792677187-team-calendars` (Google Calendar connect, team view) now that GVAS scheduling V1a–V1e is merged.
- [ ] Confirm whether the updated Telnyx campaign text (matching site #35 consent wording) was approved or submitted.
- [ ] Set `GVAS_CALENDLY_WEBHOOK_SIGNING_KEY` and register the Calendly webhook (`/calendly/events` still returns 404).
- [x] Namecheap: registrant WHOIS verification is done; `gudvector.com` resolves to Vercel and returns 200.
- [ ] Swap `site_url`/CORS/Telnyx URLs in the GVAS business config from `gudvector-site.vercel.app` to `gudvector.com` (public checks cannot confirm).
- [x] Telnyx: toll-free verification is **Verified** (2026-10-08). Customer SMS stays consent-gated.
- [ ] Fix intake threat-model finding **M1** before building more on the intake path.
- [ ] Update `docs/roadmap.md` (last updated 2026-10-12; does not reflect owner-texts #78–#98, scheduling engine #99/#102–#105, or household counter calendar #100–#101).
- [ ] Remove or disable the unused `web-demo-5831.up.railway.app` Stripe webhook endpoint if no longer needed.
- [ ] Revoke temporary tokens given to Devin (Railway, Stripe test key, Calendly, Cloudflare R2, Telnyx, OpenRouter, Cursor, Vercel).
- [ ] Stripe: switch to live keys at production cutover; Stripe Connect for multi-tenant payouts is deferred.

## Roadmap

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) last changed on 2026-10-12 (`2348d85`).

- **Done:** Text and voice field notes, evidence review, DOCX publishing and email, worker logging, R2 storage and plan custody, cost ceilings, Calendly lookup, Slack/Telnyx quotes, hosted quotes and Stripe Checkout, customer portal and recurring quotes, AI booking and per-business intake, owner notifications and dashboard, SMS consent, and reschedule/cancel with signed decision links.
- **In progress:** September 2026 audit follow-ups (all four items listed as landed: #23, #25, #26, #28).
- **Next (ordered):** (1) Per-business letterhead DOCX templates, (2) Office manager assistant over Slack/SMS with confirmed writes (prerequisite: intake threat-model M1), (3) Retention and redaction of transcripts, media, and reports.
- **Open decisions:** Who supplies DOCX templates and where the binding manifest lives; D1–D6 in [docs/office_manager.md](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Follow-ups not built:** Stripe Connect multi-tenant payouts, business-key contact form API, per-business Calendly timezone, customer-editable phone in portal.

## Recent changes (last 7 days)

- **GVAS** [#101](https://github.com/ckoutz/gud-vector-agent-suite/pull/101) — Household counter calendar B: read-only display keys and display endpoint (2026-12-05 00:56 UTC)
- **GVAS** [#100](https://github.com/ckoutz/gud-vector-agent-suite/pull/100) — Household counter calendar A: read-only copy of the family's Google calendars (2026-12-05 00:42 UTC)
- **GVAS** [#105](https://github.com/ckoutz/gud-vector-agent-suite/pull/105) — Scheduling engine V1e: team calendars (employees as resources, assignment, per-person limits) (2026-12-05 00:40 UTC)
- **GVAS** [#104](https://github.com/ckoutz/gud-vector-agent-suite/pull/104) — Scheduling engine V1d: owner connects Google, change notices, and add/move/cancel engine visits (2026-12-05 00:32 UTC)
- **GVAS** [#103](https://github.com/ckoutz/gud-vector-agent-suite/pull/103) — Scheduling engine V1c: outside calendars (busy-time mirror, sealed Google tokens, push confirmed visits) (2026-12-05 00:23 UTC)
- **GVAS** [#102](https://github.com/ckoutz/gud-vector-agent-suite/pull/102) — Scheduling engine V1b: visit confirmations, reminders and a one-visit change link (2026-12-05 00:19 UTC)
- **GVAS** [#99](https://github.com/ckoutz/gud-vector-agent-suite/pull/99) — Scheduling engine V1a: the engine, a database no-overlap guarantee, and a per-business switch (Calendly by default) (2026-12-05 00:08 UTC)
- **gudvector-site** [#49](https://github.com/ckoutz/gudvector-site/pull/49) — Household counter calendar C: /display iPad screen (Day, Week, Month, stacked rings, night mode) (2026-12-05 01:03 UTC)
