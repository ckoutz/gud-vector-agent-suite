# Güd Vector — Project Status Dashboard

**Last updated 2026-12-30 20:06 UTC**

## Where we are

Since the last refresh (`2026-12-30 14:07 UTC`), `gudvector-site` merged **#166** (`e58d784`, `2026-12-30 19:05 UTC`, deployed to `Production – gudvector-site` at `19:05 UTC`) and `gud-vector-agent-suite` opened **#224** (clean, all 5 checks passed, ready to merge). `gud-vector-agent-suite` `main` remains at `05bbf83` (#222, `2026-12-30 01:52 UTC`), with `success` GitHub deployment records for `gud-vector-agent-suite / production` and `larkspur-demo / demo` (`2026-12-30 01:52 UTC`; verify Railway **web** redeployed `05bbf83`, since `web` does not auto-deploy on push). Seven PRs are open across both repos: GVAS **#224** is ready to merge, GVAS **#187** and **#97** have merge conflicts, and stale site stack **#60–#63** (0 ahead of `main`) can be closed. Live probes are healthy: GVAS `/healthz` returns 200 (295 ms), and both `gudvector-site.vercel.app` and `gudvector.com` return 200 and are wired to GVAS. Telnyx toll-free is **Verified** and the Stripe sandbox webhook is `enabled`; the Calendly webhook remains unmounted (`POST /calendly/events` returns 404).

## Demo pipeline

Statuses come from public GET/POST probes, provider APIs and GitHub deployment records. This pass was read-only: it did not book, send, sign in or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. `POST /calendly/events` returns 404 because the webhook is not mounted. |
| Quote drafting | LIVE | The Slack and Telnyx owner flows are deployed (`05bbf83`; verify Railway **web** redeploy). |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are in #97, which has merge conflicts. |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 "couldn't find" on `gudvector-site.vercel.app` and `gudvector.com`. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. The pilot Payment Link (GVAS #194, site #160) is merged and deployed. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel and `gudvector.com`. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed, and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#224](https://github.com/ckoutz/gud-vector-agent-suite/pull/224) | Household: an all-day "Work", "Worked" or "Shift" event on a person's own calendar gets the Working ring | `main` | Mergeable (`clean`). 3 ahead / 0 behind. | 5 checks passed (`ruff`, `mypy`, `pytest`, `alembic`, Devin Review) | 1h | **1.** Ready to merge; then trigger Railway **web** deploy. |
| gud-vector-agent-suite | [#187](https://github.com/ckoutz/gud-vector-agent-suite/pull/187) | Speed up GET /v1/household/display by deduplicating queries and bounding concurrency | `main` | **Conflicts** (`dirty`). 1 ahead / 36 behind. | 5 checks passed (`ruff`, `mypy`, `pytest`, `alembic`, Devin Review; last run 2026-12-10) | 20d 2h | **2.** Rebase on `main`, resolve conflicts, re-run CI, then merge. |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | **Conflicts** (`dirty`). 5 ahead / 320 behind. | 5 checks passed (last run 2026-10-22) | 69d 16h | **3.** Rebase on `main`, resolve conflicts and re-run CI, or close. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `devin/1796452698-ipad-todos` (stacked; that branch merged as #59) | Mergeable | 3 Vercel previews failed (rate limited); Devin Review passed | 25d 13h | **Close.** 0 ahead of `main`. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `devin/1796453209-ipad-events` (stacked on #60) | Mergeable | 3 Vercel previews failed (rate limited); Devin Review passed | 25d 13h | **Close.** 0 ahead of `main`. |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | `devin/1796453976-board-pictures` (stacked on #61) | Mergeable | `gudvector-sitev2` preview and Devin Review passed; 2 previews failed (rate limited) | 25d 12h | **Close.** 0 ahead of `main`. |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets (and #58's chores column merged in) | `devin/1796457972-oma-name` (stacked on #62) | Mergeable | `gudvector-sitev2` preview and Devin Review passed; 2 previews failed (rate limited) | 25d 11h | **Close.** 0 ahead of `main`. |

The stale site stack runs #60 → #61 → #62 → #63. None of the four heads has commits that `main` lacks, so closing them loses nothing.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS `main` | `05bbf83` (#222), 2026-12-30 01:52 UTC. |
| GVAS Railway production | Latest GitHub deployment record is `05bbf83`, `success` at 2026-12-30 01:52 UTC. The record doesn't name the Railway service, so check that the **web** service redeployed (`web` doesn't auto-deploy on push; worker does). |
| Larkspur demo (Railway) | Latest GitHub deployment record is `05bbf83`, `success` at 2026-12-30 01:52 UTC. Live HTTP status is unknown (host not on network allowlist). |
| GVAS HTTP probes | `/health` returns **404** (393 ms) and `/` returns **404** (301 ms). `/healthz` returns **200** `{"status":"ok"}` (295 ms). |
| `gudvector-site` `main` and Vercel production | `main` is `e58d784` (#166), 2026-12-30 19:05 UTC. `Production – gudvector-site` deployed `e58d784` at 2026-12-30 19:05 UTC. |
| `gudvector-site.vercel.app` | `/` returns **200** (649 ms). `/q/nonexistent-token` returns **200** "couldn't find" (563 ms), so the site is wired to GVAS. `/portal` returns **200** (167 ms). |
| `gudvector.com` | **Up.** Served by Vercel. `/` returns **200** (347 ms), `/q/nonexistent-token` returns **200** "couldn't find" (291 ms), and `/portal` returns **200** (372 ms). `www` returns **308** → `https://gudvector.com/` (295 ms). |
| Vercel previews | Site PR previews for #60–#63 still fail with Vercel's build rate limit. Production deploys are not affected. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking, with a per-business scheduler switch. `POST /calendly/events` returns 404 (414 ms; webhook not mounted). Provider runtime status is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08). |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**; an unsigned POST returns 401 (293 ms; signature check works). A second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` (7 events). |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [ ] Merge GVAS #224 (clean, all 5 checks passed), then trigger Railway **web** service deploy (`web` doesn't auto-deploy on push; worker does).
- [ ] Verify Railway **web** service redeployed `05bbf83` (#195–#223) if not merging #224 immediately.
- [ ] Rebase GVAS #187 on `main`, resolve merge conflicts, re-run CI, merge, and redeploy Railway **web**.
- [ ] Rebase GVAS #97 on `main` and resolve its merge conflicts, then re-run CI, or close it.
- [ ] Close site #60–#63. Their contents are already on `main`.
- [x] Namecheap WHOIS verification is done. `gudvector.com` resolves and serves the site from Vercel.
- [ ] Swap `site_url`/CORS/Telnyx URLs in the GVAS business config from `gudvector-site.vercel.app` to `gudvector.com`. Public checks can't confirm this.
- [x] Telnyx toll-free verification is **Verified**. Customer SMS still needs recorded consent.
- [ ] Confirm whether the Telnyx campaign text (matching the #35 consent wording) is approved. This dashboard can't check it.
- [ ] Set `GVAS_CALENDLY_WEBHOOK_SIGNING_KEY` and register the Calendly webhook. `/calendly/events` returns 404.
- [ ] Remove or disable the Stripe webhook for `web-demo-5831.up.railway.app`.
- [ ] Check the Vercel deployment rate limit on site PR previews.
- [ ] Fix intake threat-model finding **M1** before building more on the intake path.
- [ ] Update `docs/roadmap.md`. It was last changed 2026-10-12 and lists none of the owner-text assistant, scheduling engine, household/Oma or pilot work.
- [ ] Revoke temporary tokens given to Devin (Railway, Stripe test key, Calendly, Cloudflare R2, Telnyx, OpenRouter, Cursor, Vercel).
- [ ] Stripe: switch to live keys at production cutover. Stripe Connect for multi-tenant payouts is deferred.

## Roadmap

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) is unchanged since 2026-10-12 (`2348d85`) and is out of date. It doesn't list #78–#223.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, and worker logging. R2 storage and plan custody, cost ceilings and Calendly lookup. Slack/Telnyx quotes, hosted quotes and Stripe Checkout. The customer portal, recurring quotes, AI booking and per-business intake. Owner notifications, the owner dashboard and SMS consent. Reschedule/cancel with signed decision links, and owner notification e-mails.
- **In progress.** The September audit follow-ups. All four are recorded as landed (#23, #25, #26, #28).
- **Next in order.**
  1. Business-specific DOCX letterhead templates.
  2. The office manager over Slack/SMS with owner-confirmed writes. It is not started, its design review is pending, and M1 must be fixed first.
  3. Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates, and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, the business-key contact form API and a per-business Calendly timezone. A customer-editable phone in the portal. Using the channel-agnostic owner-understanding step in Slack and SMS.

## Recent changes (merged, 2026-12-23 20:07 UTC → 2026-12-30 20:06 UTC)

**gud-vector-agent-suite (5).** #222 merged 2026-12-30 01:52 UTC; #223 merged 2026-12-30 01:43 UTC; #221 merged 2026-12-29 20:18 UTC; #220 merged 2026-12-25 02:21 UTC; #219 merged 2026-12-24 20:52 UTC.

- **2026-12-30.** #222 Oma: find an event by any word of its title or place, a year ahead; a one-word reply corrects her last answer.
- **2026-12-30.** #223 Oma: an all-day range keeps its last day ("march 18-22" is through Mon Mar 22).
- **2026-12-29.** #221 Household: the sticky text counts the new to-dos, says which screen added them, one per line; each typed line is its own to-do.
- **2026-12-25.** #220 Household: a member can join Oma by texting a one-time code from their own phone (off by default).
- **2026-12-24.** #219 Oma: a texter's own work, shifts and trips go on their calendar; "not the family" moves the event; a move names its day.

**gudvector-site (1).** #166 merged 2026-12-30 19:05 UTC.

- **2026-12-30.** #166 Pinboard: a tap on a sticky or card that is behind only brings it to the front, even on a line.
