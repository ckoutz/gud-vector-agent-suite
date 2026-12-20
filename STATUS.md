# Güd Vector — Project Status Dashboard

**Last updated 2026-12-20 14:07 UTC**

## Where we are

One PR merged since the last refresh (`2026-12-19 20:07 UTC`): `gudvector-site` **#165** (`6554dbb`, `2026-12-19 22:44 UTC`, Pinboard screen saver full-screen layout), which deployed to Vercel production (`success` at `2026-12-19 22:45 UTC`). GVAS `main` stays at `1933343` (#218, `2026-12-19 07:27 UTC`) with `success` GitHub deployment records at `2026-12-19 07:28 UTC` (verify Railway **web** redeployed `1933343`, since `web` does not auto-deploy on push). Six PRs remain open across both repos: GVAS **#187** and **#97** both have merge conflicts, and stale site stack **#60–#63** (0 ahead of `main`) can be closed. Live probes are healthy: GVAS `/healthz` returns 200 (401 ms), and both `gudvector-site.vercel.app` and `gudvector.com` return 200 and are wired to GVAS. Telnyx toll-free is **Verified** and the Stripe sandbox webhook is `enabled`; the Calendly webhook remains unmounted (`POST /calendly/events` returns 404).

## Demo pipeline

Statuses come from public GET/POST probes, provider APIs and GitHub deployment records. This pass was read-only: it did not book, send, sign in or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. `POST /calendly/events` returns 404 because the webhook is not mounted. |
| Quote drafting | LIVE | The Slack and Telnyx owner flows are deployed (`1933343`; verify Railway **web** redeploy). |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are in #97, which has merge conflicts. |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 "couldn't find" on `gudvector-site.vercel.app` and `gudvector.com`. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. The pilot Payment Link (GVAS #194, site #160) is merged and deployed. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel and `gudvector.com`. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed, and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#187](https://github.com/ckoutz/gud-vector-agent-suite/pull/187) | Speed up GET /v1/household/display by deduplicating queries and bounding concurrency | `main` | **Conflicts** (`dirty`). 1 ahead / 31 behind. | 5 checks passed (`ruff`, `mypy`, `pytest`, `alembic`, Devin Review; last run 2026-12-10) | 9d 20h | **1.** Rebase on `main`, resolve conflicts, re-run CI, then merge. |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | **Conflicts** (`dirty`). 5 ahead / 315 behind. | 5 checks passed (last run 2026-10-22) | 59d 10h | **2.** Rebase on `main`, resolve conflicts and re-run CI, or close. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `devin/1796452698-ipad-todos` (stacked; that branch merged as #59) | Mergeable (`unstable`) | 3 Vercel previews failed (rate limited); Devin Review passed | 15d 7h | **Close.** 0 ahead / 166 behind `main`. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `devin/1796453209-ipad-events` (stacked on #60) | Mergeable (`unstable`) | 3 Vercel previews failed (rate limited); Devin Review passed | 15d 7h | **Close.** 0 ahead / 157 behind `main`. |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | `devin/1796453976-board-pictures` (stacked on #61) | Mergeable (`unstable`) | `gudvector-sitev2` preview and Devin Review passed; 2 previews failed (rate limited) | 15d 6h | **Close.** 0 ahead / 156 behind `main`. |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets (and #58's chores column merged in) | `devin/1796457972-oma-name` (stacked on #62) | Mergeable (`unstable`) | `gudvector-sitev2` preview and Devin Review passed; 2 previews failed (rate limited) | 15d 5h | **Close.** 0 ahead / 150 behind `main`. |

The stale site stack runs #60 → #61 → #62 → #63. None of the four heads has commits that `main` lacks, so closing them loses nothing.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS `main` | `1933343` (#218), 2026-12-19 07:27 UTC. |
| GVAS Railway production | Latest GitHub deployment record is `1933343`, `success` at 2026-12-19 07:28 UTC. The record doesn't name the Railway service, so check that the **web** service redeployed (`web` doesn't auto-deploy on push; worker does). |
| Larkspur demo (Railway) | Latest GitHub deployment record is `1933343`, `success` at 2026-12-19 07:28 UTC. Live HTTP status is unknown (host not on network allowlist). |
| GVAS HTTP probes | `/health` returns **404** (292 ms) and `/` returns **404** (328 ms). `/healthz` returns **200** `{"status":"ok"}` (401 ms). |
| `gudvector-site` `main` and Vercel production | `main` is `6554dbb` (#165), 2026-12-19 22:44 UTC. `Production – gudvector-site` deployed `6554dbb` with `success` at 2026-12-19 22:45 UTC. |
| `gudvector-site.vercel.app` | `/` returns **200** (264 ms). `/q/nonexistent-token` returns **200** "couldn't find" (1193 ms), so the site is wired to GVAS. `/portal` returns **200** (296 ms). |
| `gudvector.com` | **Up.** Served by Vercel. `/` returns **200** (296 ms), `/q/nonexistent-token` returns **200** "couldn't find" (300 ms), and `/portal` returns **200** (182 ms). `www` returns **308** → `https://gudvector.com/` (141 ms). |
| Vercel previews | Site PR previews for #60–#63 still fail with Vercel's build rate limit. Production deploys are not affected. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking, with a per-business scheduler switch. `POST /calendly/events` returns 404 (webhook not mounted). Provider runtime status is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08). |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**; an unsigned POST returns 401 (signature check works). A second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` (7 events). |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [x] Merge GVAS #208–#218 (#208–#210 merged 2026-12-17; #211–#218 merged 2026-12-19 03:28–07:27 UTC).
- [ ] Trigger Railway **web** service deploy for `1933343` (#195–#218); `web` doesn't auto-deploy on push (worker does).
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

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) is unchanged since 2026-10-12 (`2348d85`) and is out of date. It doesn't list #78–#218.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, and worker logging. R2 storage and plan custody, cost ceilings and Calendly lookup. Slack/Telnyx quotes, hosted quotes and Stripe Checkout. The customer portal, recurring quotes, AI booking and per-business intake. Owner notifications, the owner dashboard and SMS consent. Reschedule/cancel with signed decision links, and owner notification e-mails.
- **In progress.** The September audit follow-ups. All four are recorded as landed (#23, #25, #26, #28).
- **Next in order.**
  1. Business-specific DOCX letterhead templates.
  2. The office manager over Slack/SMS with owner-confirmed writes. It is not started, its design review is pending, and M1 must be fixed first.
  3. Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates, and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, the business-key contact form API and a per-business Calendly timezone. A customer-editable phone in the portal. Using the channel-agnostic owner-understanding step in Slack and SMS.

## Recent changes (merged, 2026-12-13 14:07 → 2026-12-20 14:07 UTC)

**gud-vector-agent-suite (24).** #194–#198, #200–#218, merged 2026-12-13 18:05 → 2026-12-19 07:27 UTC.

- **2026-12-19.** #211 Oma: log lookup by misspelling or person; "next dose" answers from last log and saved reminder only. #212 Oma: household replay set with made-up names, general questions and runner. #213 Oma: act on best guess for easy-to-undo changes, answer with what she knows, read follow-ups in context, no duplicate events. #214 Oma: "sticker" long after a picture means the last one still up, and reply names it. #215 Oma: find pros by text for a job not on the house list (by trade), read-only. #216 Oma: stated repeat goes on saved reminder exactly as said; reply names next date and repeat. #217 Oma: every confirmation names what was saved (when, whose, which calendar/list) and what wasn't done. #218 Oma: care reminder can repeat counted from each logged dose; late/early dose moves next date.
- **2026-12-17.** #208 Oma: a change she proposed still asks for its YES when the model then answers with nothing. #209 Oma: "done" after a reminder, crossing off a chore and checking off the shopping list happen at once with undo; pilot families still say YES. #210 Oma: a chore-chart day crossed off by text, and kitchen timers, happen at once with undo; pilot families unchanged.
- **2026-12-16.** #202 CI: pull `postgres:16` from Amazon's public mirror. #200 Pilot: a friend's Emily gets her own Oma calendar; household never-write-to-Emily rule unchanged. #201 Pilot: delete one family on a confirmed request (`pilot-remove`) and pilot texts after 90 days; household keeps every text. #197 Oma: "it's for Cam" moves an event in one step; texter's own appointment goes on their calendar; 1 hour default. #198 Oma: read-only web search for business address/phone by name and city. #203 Tests: fake phone numbers, ZIP, city and pill instead of the household's real ones. #204 Household: keep own house list in settings (`house-list` command); town and state on house profile. #205 Household: read house jobs from own list; neutral starting list and town from house profile. #206 Household: keep own words for Oma's instructions (`oma-words` command); nothing reads them yet. #207 Oma: instructions name household's own people from member list, town and kept words; code keeps made-up examples.
- **2026-12-15.** #195 Test: fixed clock for screen to-do due-day window. #196 Pilot: Oma's own calendar for families without Google (Telegram adds, screen edits, YES deletes, morning summary); behind `GVAS_PILOT_ENABLED`.
- **2026-12-13.** #194 Pilot: Stripe Payment Link per family, its own signed webhook for paid/unpaid/cancelled; test-mode link only before launch.

**gudvector-site (6).** #160–#165, merged 2026-12-13 18:05 → 2026-12-19 22:44 UTC.

- **2026-12-19.** #165 Display: the Pinboard screen saver fills the screen like Full screen (no title row, controls, hint or Shelf).
- **2026-12-16.** #164 Pilot privacy draft: messages deleted after 90 days; one-step family deletion.
- **2026-12-15.** #162 Pilot screen: calendar wording without Google (status removal, birthday labels). #163 Pilot privacy draft: say what Oma actually keeps, sends and deletes.
- **2026-12-13.** #160 Pilot setup: Pay on Stripe's hosted page, paid/unpaid/cancelled status, change card or cancel. #161 Pilot: draft terms and privacy pages (pilot deployment only, marked draft).
