# Güd Vector — Project Status Dashboard

**Last updated 2026-12-14 02:25 UTC**

## Where we are

No PRs opened, merged or closed since the last refresh (`2026-12-13 20:06 UTC`). GVAS `main` stays at `d49afa5` (#194) and `gudvector-site` `main` stays at `d686d1e` (#161), both with `success` GitHub deployment records from `2026-12-13` 18:06–18:07 UTC. Nine PRs remain open across both repos: GVAS **#195** and **#187** are clean with all 5 checks green, GVAS **#196** (pilot Oma calendar without Google) still has **`pytest` failing**, site **#162** is clean (waits on #196), GVAS **#97** has merge conflicts, and stale site stack **#60–#63** can be closed. Live probes are healthy: GVAS `/healthz` returns 200 (268 ms), and both `gudvector-site.vercel.app` and `gudvector.com` return 200 and are wired to GVAS. Telnyx toll-free stays **Verified** and the Stripe sandbox webhook is `enabled`; the Calendly webhook remains unmounted (`POST /calendly/events` returns 404).

## Demo pipeline

Statuses come from public GET/POST probes, provider APIs and GitHub deployment records. This pass was read-only: it did not book, send, sign in or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. `POST /calendly/events` returns 404 because the webhook is not mounted. |
| Quote drafting | LIVE | The Slack and Telnyx owner flows are deployed (`d49afa5`). |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are in #97, which has merge conflicts. |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 "couldn't find" on gudvector-site.vercel.app and gudvector.com. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. The pilot Payment Link (GVAS #194, site #160) is merged and deployed. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed, and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#195](https://github.com/ckoutz/gud-vector-agent-suite/pull/195) | Test: the screen's to-do test uses its fixed clock for the due-day window | `main` | Mergeable (clean). 1 ahead / 1 behind. | 5 checks passed (`ruff`, `mypy`, `pytest`, `alembic`, Devin Review) | 8h 13m | **1.** Ready to merge to `main`. |
| gud-vector-agent-suite | [#187](https://github.com/ckoutz/gud-vector-agent-suite/pull/187) | Speed up GET /v1/household/display by deduplicating queries and bounding concurrency | `main` | Mergeable (clean). 1 ahead / 7 behind. | 5 checks passed | 3d 9h | **2.** Ready to merge to `main`. |
| gud-vector-agent-suite | [#196](https://github.com/ckoutz/gud-vector-agent-suite/pull/196) | Pilot: Oma's own calendar for families without Google (Telegram adds, screen edits, YES deletes, morning summary); behind GVAS_PILOT_ENABLED | `main` | Mergeable (unstable). 2 ahead / 0 behind. | **`pytest` failed**; `ruff`, `mypy`, `alembic` passed; Devin Review: 2 findings to triage | 8h 0m | **3.** After #195: re-run CI, fix `pytest` and triage the review findings. The cause of the failure was not checked; #195 fixes a date-dependent test, so it may be the cause. |
| gudvector-site | [#162](https://github.com/ckoutz/gudvector-site/pull/162) | Pilot screen: calendar wording without Google (status removal, birthday labels) | `main` | Mergeable (clean). 1 ahead / 0 behind. | Devin Review passed | 8h 0m | **4.** Merge after GVAS #196 deploys (frontend for the pilot calendar). |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | **Conflicts** (dirty). 5 ahead / 291 behind. | 5 checks passed (last run 2026-10-22) | 52d 23h | **5.** Rebase on main, resolve conflicts and re-run CI, or close. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `devin/1796452698-ipad-todos` (stacked; that branch merged as #59) | Mergeable (unstable) | 3 Vercel previews failed (rate limited); Devin Review passed | 8d 20h | **Close.** 0 ahead / 162 behind main. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `devin/1796453209-ipad-events` (stacked on #60) | Mergeable (unstable) | 3 Vercel previews failed (rate limited); Devin Review passed | 8d 19h | **Close.** 0 ahead / 153 behind main. |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | `devin/1796453976-board-pictures` (stacked on #61) | Mergeable (unstable) | gudvector-sitev2 preview and Devin Review passed; 2 previews failed (rate limited) | 8d 18h | **Close.** 0 ahead / 152 behind main. |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets (and #58's chores column merged in) | `devin/1796457972-oma-name` (stacked on #62) | Mergeable (unstable) | gudvector-sitev2 preview and Devin Review passed; 2 previews failed (rate limited) | 8d 18h | **Close.** 0 ahead / 146 behind main. |

The stale site stack runs #60 → #61 → #62 → #63. None of the four heads has commits that main lacks, so closing them loses nothing.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `d49afa5` (#194), 2026-12-13 18:05 UTC. |
| GVAS Railway production | Latest GitHub deployment record is `d49afa5`, `success` at 2026-12-13 18:06 UTC. The record doesn't name the Railway service, so check that the **web** service redeployed; web doesn't auto-deploy. |
| Larkspur demo (Railway) | Latest GitHub deployment record is `d49afa5`, `success` at 2026-12-13 18:06 UTC. Live HTTP status is unknown (host not on network allowlist). |
| GVAS HTTP probes | `/health` returns **404** (366 ms) and the fallback `/` returns **404** (354 ms). The app's `/healthz` returns **200** `{"status":"ok"}` (268 ms). |
| gudvector-site main and Vercel production | Main is `d686d1e` (#161), 2026-12-13 18:05 UTC. `Production – gudvector-site` deployed the same commit with `success` at 18:07 UTC. |
| gudvector-site.vercel.app | `/` returns **200** (409 ms). `/q/nonexistent-token` returns **200** "couldn't find" (1203 ms), so the site is wired to GVAS. `/portal` returns **200** (298 ms). |
| gudvector.com | **Up.** Resolves to `216.198.79.1` (Vercel). `/` returns **200** (363 ms) and `/q/nonexistent-token` returns **200** "couldn't find" (393 ms). `www` returns **308** → `https://gudvector.com/` (215 ms). |
| Vercel previews | Site PR previews for #60–#63 still fail with Vercel's build rate limit. Production deploys are not affected. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking, with a per-business scheduler switch. `POST /calendly/events` returns 404 (webhook not mounted). Provider runtime status is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08). |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**; an unsigned POST gets 401 (signature check works). A second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` (7 events). |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [x] Merge GVAS #194 and site #160 / #161 (merged 2026-12-13 18:05 UTC).
- [ ] Merge GVAS #195 and #187 (both clean, all 5 CI checks green), then trigger Railway **web** service deploy.
- [ ] GVAS #196: re-run CI after #195, fix `pytest`, triage the 2 Devin Review findings, merge, deploy web; then merge site #162.
- [ ] Rebase GVAS #97 on main and resolve its merge conflicts, then re-run CI, or close it.
- [ ] Close site #60–#63. Their contents are already on main.
- [ ] Check in Railway that the **web** service runs `d49afa5`. Web doesn't auto-deploy on push; the worker does.
- [x] Larkspur demo deploy: GitHub records `d49afa5` as `success`.
- [x] Namecheap WHOIS verification is done. gudvector.com resolves and serves the site from Vercel.
- [ ] Swap site_url/CORS/Telnyx URLs in the GVAS business config from gudvector-site.vercel.app to gudvector.com. Public checks can't confirm this.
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

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) is unchanged since 2026-10-12 (`2348d85`) and is out of date. It doesn't list #78–#194.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, and worker logging. R2 storage and plan custody, cost ceilings and Calendly lookup. Slack/Telnyx quotes, hosted quotes and Stripe Checkout. The customer portal, recurring quotes, AI booking and per-business intake. Owner notifications, the owner dashboard and SMS consent. Reschedule/cancel with signed decision links, and owner notification e-mails.
- **In progress.** The September audit follow-ups. All four are recorded as landed (#23, #25, #26, #28).
- **Next in order.**
  1. Business-specific DOCX letterhead templates.
  2. The office manager over Slack/SMS with owner-confirmed writes. It is not started, its design review is pending, and M1 must be fixed first.
  3. Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates, and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, the business-key contact form API and a per-business Calendly timezone. A customer-editable phone in the portal. Using the channel-agnostic owner-understanding step in Slack and SMS.

## Recent changes (merged, 2026-12-07 02:25 → 2026-12-14 02:25 UTC)

**gud-vector-agent-suite (44).** #150–#194 (except open #187), merged 2026-12-07 02:35 → 2026-12-13 18:05 UTC.

- **2026-12-13.** #194 Pilot: Stripe Payment Link per family, its own signed webhook for paid/unpaid/cancelled; test-mode link only before launch.
- **2026-12-10.** #186 Photo invites: Oma asks "Pinboard and calendar, just calendar, or just Pinboard?" first. #188 Pilot: Oma's words without household names, house jobs or flight (`GVAS_PILOT_ENABLED`). #189 Pilot families isolation tests. #190 Pilot: per-family monthly text cap with 80% warning and pause. #191 Pilot: Telegram bot channel locked to allowed users until launch, one-time Start codes, `/stop` per person. #192 Pilot Telegram: reminders and morning summary reach each linked Telegram. #193 Pilot: one-time signup codes and family setup API.
- **2026-12-09.** #185 speed up first view of new sticker pictures. #184 House memory. #175 house jobs. #176 never write to Emily's own calendar (always Family). #177 Pinboard Recently removed tray (30 days). #178 shared sticker library renamed Ours. #179 Ours holds 500 with picker thumbnails. #180 daily database + picture backups kept 30 days. #181 night mode by set hours or sunset. #182 Ours category tabs. #183 Pinboard cards Move to shelf and Put on board.
- **2026-12-08.** #162–#166 sticker lifting, duplicate check, board copy with outline/shadow, flat-colour/checkerboard lift. #167–#174 day stickers on calendar days, every-month repeat, per-day turn/size/zone, one a day with replace/undo, Month/Week corner nudge.
- **2026-12-07.** #150/#152 flight/tail lookup. #151, #158 picture handling. #153 small changes by text with undo. #154 "just for me" privacy. #155 birthdays and anniversaries. #156 morning summary and nudges. #157 dinner ideas. #159 morning text setting. #160 texted-in cut-outs as free stickers. #161 several small adds in one text with one undo.

**gudvector-site (46).** #115–#161 (except #155), merged 2026-12-07 02:53 → 2026-12-13 18:05 UTC.

- **2026-12-13.** #160 Pilot setup: Pay on Stripe's hosted page, paid/unpaid/cancelled status, change card or cancel. #161 Pilot: draft terms and privacy pages (pilot deployment only, marked draft).
- **2026-12-10.** #152 Portrait Week: words break only at spaces. #153 Oma demo: hosted sample-data screen opened by a random link. #154 Oma demo: 8-step click-through tour. #156 Oma demo: made-up names and tour fixes. #157 QA fixes. #158 Sideways Week fits words whole; demo plane panel shows only a made-up flight. #159 Pilot: signup link and family setup page.
- **2026-12-09.** #151 Month: no stickers on grey days from adjacent months. #150 House page. #138 House page in Settings and house jobs in Due soon. #139 reuse identical ranges on iPad initial load. #140 Add form never sends Emily's own calendar id. #141 red ✕ and Recently removed tray. #142 library tab renamed Ours. #143 Ours shows up to 500 with lazy thumbnails. #144 Offline banner and queued Pinboard moves. #145 night mode. #146, #149 QA fixes. #147 Ours category tabs. #148 Move to shelf and Put on board.
- **2026-12-08 / early 12-09.** #123–#137 stickers, Pinboard ordering, Every month day stickers, add-form wipe fix, Day by person sticker zone, Month/Week corner stickers and resize, timed Family event bands, corner ✕, and sticker/calendar QA fixes.
- **2026-12-07.** #115 plane panel "flight or tail". #116 "Ask Yes before small changes". #117 morning summary card. #118 "Dinner?" card. #119 Pinboard without a white mat. #120 morning text switch. #121 free-standing stickers and Mine tab. #122 birthdays and anniversaries in rose look.
