# Güd Vector — Project Status Dashboard

**Last updated 2026-12-06 08:05 UTC**

## Where we are

Since the last refresh GVAS merged #130–#149 (20 PRs: chore rules, kitchen timers, grocery list, voice, flights, pinboard stickers, pictures, status tags) and gudvector-site merged #81–#114 (34 PRs: the matching counter-screen work). GitHub records a successful Railway `production` (and `larkspur-demo`) deployment of GVAS main `6bd692b` and a Vercel production deployment of site main `4432c82`. The backend serves `/healthz` (200); `/health` and `/` return 404. Both site domains serve the quote portal and reach GVAS. gudvector.com resolves to Vercel and returns 200. Telnyx toll-free is **Verified** and the Stripe sandbox webhook is enabled with 7 events. Only one GVAS PR is open (the stale #97, 196 commits behind main). The four open site PRs (#60–#63) have nothing left to merge, because every commit on their heads is already on main; their Vercel previews still show "Deployment rate limited". The Devin git proxy still returns HTTP 403, so PR state, CI and this commit went through the GitHub API.

## Demo pipeline

Status reflects public GET probes, provider API results, and GitHub deployment records. This pass was read-only, so it did not book, send messages, sign in, or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The contact form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed; the scheduling engine (V1a–V1e) is on main with Calendly the per-business default. The optional `POST /calendly/events` webhook returns 404 (not mounted). |
| Quote drafting | LIVE | Slack and Telnyx owner flows, owner-text customers and invoices are on main and deployed. |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural "yea"-style yeses are in #97 (PR OPEN, 196 commits behind main). |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free verification is **Verified**. Customer SMS requires recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 "couldn't find" on gudvector-site.vercel.app and gudvector.com. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | GitHub says clean, but the branch is 5 ahead / 196 behind main | 5/5 passed (October run) | 45d (opened Oct 22) | **1.** Rebase on main and re-run CI before merging, or close. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `devin/1796452698-ipad-todos` (stacked; branch fully in main) | Mergeable | Vercel previews failed: rate limited | 25h | **Close.** Head is 0 commits ahead of main. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `devin/1796453209-ipad-events` (stacked on #60) | Mergeable | Vercel previews failed: rate limited | 25h | **Close.** Head is 0 commits ahead of main. |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | `devin/1796453976-board-pictures` (stacked on #61) | Mergeable | gudvector-sitev2 preview OK; 2 previews rate limited | 24h | **Close.** Head is 0 commits ahead of main. |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets | `devin/1796457972-oma-name` (stacked on #62) | Mergeable | gudvector-sitev2 preview OK; 2 previews rate limited | 23h | **Close.** Head is 0 commits ahead of main. |

The site stack runs #60 → #61 → #62 → #63. All four heads are 0 commits ahead of main, so closing them loses nothing.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `6bd692b` (#149), 2026-12-06 04:58 UTC. |
| GVAS Railway production | Latest GitHub deployment record: `6bd692b`, `success`, 04:58 UTC. The record doesn't say which Railway service it covers, so confirm the **web** service redeployed: web doesn't auto-deploy. |
| Larkspur demo (Railway) | Latest GitHub deployment record: `6bd692b`, `success`, 04:58 UTC. Host health is unknown. |
| GVAS HTTP probes | `/health` **404** (384 ms) and the fallback `/` **404** (354 ms). The app's `/healthz` returns **200** `{"status":"ok"}` (333 ms). |
| gudvector-site main and Vercel production | Main is `4432c82` (#114), 04:59 UTC. `Production` deployed the same commit, `success`. |
| gudvector-site.vercel.app | `/` **200** (548 ms). `/q/nonexistent-token` **200** "couldn't find" (1377 ms), so it is wired to GVAS. `/portal` **200**. |
| gudvector.com | **Up.** Resolves to `216.198.79.1` (Vercel). `/` **200** (382 ms), `/q/nonexistent-token` **200** "couldn't find", `www` returns **308**. |
| Vercel previews | Site PR #60–#63 previews show "Deployment rate limited — retry in 24 hours". Production deploys were not affected. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking; per-business scheduler switch merged. `POST /calendly/events` returns 404 (webhook not mounted). Provider runtime is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08 16:01 UTC). |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**. A second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` (7 events), but its host does not resolve in DNS. |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [x] Merge GVAS #130 (merged 2026-12-05 20:14 UTC).
- [ ] Rebase GVAS #97 on main (196 commits behind) and re-run CI, or close it.
- [ ] Close site #60–#63. Their contents are already on main.
- [ ] Confirm in Railway that the **web** service runs `6bd692b`. Web doesn't auto-deploy on push; the worker does. GitHub records a production deployment of `6bd692b`.
- [x] Namecheap WHOIS verification is done, and gudvector.com resolves and serves the current site from Vercel.
- [ ] Swap site_url/CORS/Telnyx URLs in the GVAS business config from gudvector-site.vercel.app to gudvector.com. Public checks can't confirm this.
- [x] Telnyx toll-free verification is **Verified**. Customer SMS stays consent-gated.
- [ ] Confirm whether the Telnyx campaign text (matching the #35 consent wording) is approved. This dashboard can't check it.
- [ ] Set `GVAS_CALENDLY_WEBHOOK_SIGNING_KEY` and register the Calendly webhook. `/calendly/events` returns 404.
- [ ] Remove or disable the Stripe webhook for `web-demo-5831.up.railway.app`. Its host doesn't resolve.
- [ ] Check the Vercel deployment rate limit; site PR previews are still failing with it.
- [ ] Fix intake threat-model finding **M1** before building more on the intake path.
- [ ] Update `docs/roadmap.md`. It was last changed 2026-10-12 and lists none of the owner-text assistant, the scheduling engine or the household/Oma work.
- [ ] Revoke temporary tokens given to Devin (Railway, Stripe test key, Calendly, Cloudflare R2, Telnyx, OpenRouter, Cursor, Vercel).
- [ ] Stripe: switch to live keys at production cutover. Stripe Connect for multi-tenant payouts is deferred.

## Roadmap

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) was last changed 2026-10-12 (`2348d85`) and is out of date. It doesn't list #78–#149.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, worker logging, R2 storage and plan custody, cost ceilings, Calendly lookup, Slack/Telnyx quotes, hosted quotes and Stripe Checkout, customer portal and recurring quotes, AI booking and per-business intake, owner notifications and dashboard, SMS consent, reschedule/cancel with signed decision links, and owner notification e-mails.
- **In progress.** The roadmap lists the September audit follow-ups here and records all four as landed (#23, #25, #26, #28).
- **Next in order.** First, business-specific DOCX letterhead templates. Second, the office manager over Slack/SMS with owner-confirmed writes (not started; design review pending; M1 is a prerequisite). Third, retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, the business-key contact form API, a per-business Calendly timezone, and customer-editable phone in the portal.

## Recent changes (merged, 2026-11-29 → 2026-12-06)

**gud-vector-agent-suite (51: #99–#149).** All merged 2026-12-05/06.

- **Scheduling engine.** V1a–V1e: #99, #102, #103, #104, #105.
- **Household counter calendar.** #100, #101, #107, #108, #111, #113, #114, #115, #119, #123, #125, #126, #127, #129, #130 chore rules, #131 kitchen timers, #132 grocery list, #135 pinboard order, #137, #147 stickers, #148 stickies edit, #149 status tags off Google.
- **Mom Bot / Oma.** #106, #109, #110, #112, #117, #120, #121, #128, #133 voice, #134.
- **Flights.** #136, #139, #140, #142, #143, #145.
- **Pictures.** #116, #118, #122, #124, #138, #141, #144, #146.

**gudvector-site (62: #49–#114).** All merged 2026-12-05/06.

- **`/display` counter screen.** #49–#59, #64–#77 (cork board, Day/Week/Month, Home Screen app, Oma Approve, Add form, auto-reload).
- **Settings.** #78, #79, #80, #84 "When idle", #90, #108 holidays.
- **Since last refresh (#81–#114).** Cork board/Pinboard (#81, #83, #85, #93, #95, #102, #110, #112), timers (#86), grocery list (#87), voice (#88, #92), plane panel and globe (#91, #94, #97, #99–#101, #103, #104, #106, #107), calendar polish (#82, #96, #98, #105, #109, #113), stickies edit (#111), status tags remove (#114), pop-up wording (#89).
