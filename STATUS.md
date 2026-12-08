# Güd Vector — Project Status Dashboard

**Last updated 2026-12-08 02:06 UTC**

## Where we are

Since the last refresh (2026-12-07 20:05 UTC), GVAS merged #162 ("that's a sticker" after a picture turns it into one, with undo; no "Got it" without a change) and #163 (tight cut-outs reaching the picture edges still lift). GVAS main is `577aedd` (#163), and GitHub records successful Railway `production` and `larkspur-demo / demo` deployments of it (confirm the Railway **web** service redeployed, since web does not auto-deploy on push). Site main is unchanged at `c11e059` (#122), deployed to Vercel `Production`. GVAS `/healthz` returns 200 (253 ms; `/health` and `/` return 404). Both `gudvector-site.vercel.app` and `gudvector.com` return 200 and reach GVAS on `/q/nonexistent-token`. Telnyx toll-free is **Verified**, and the Stripe sandbox webhook is `enabled` with 7 events. **GVAS #97 still has merge conflicts** (`dirty`, 261 commits behind main), site #60–#63 have 0 commits ahead of main (ready to close), and site PR previews still fail with Vercel rate limits. The Devin git proxy returned HTTP 403, so PR data and this commit went through the GitHub API.

## Demo pipeline

Statuses come from public GET probes, provider APIs and GitHub deployment records. This pass was read-only: it did not book, send, sign in or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. Calendly is the default scheduler; the engine (#99–#105) is on main. `/calendly/events` returns 404 (webhook not mounted). |
| Quote drafting | LIVE | The Slack and Telnyx owner flows are deployed (`577aedd`). |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are in #97, which has merge conflicts. |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 "couldn't find" on `gudvector-site.vercel.app` and `gudvector.com`. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed, and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | **Conflicts** (`dirty`). 5 ahead / 261 behind main. | 5 checks passed (last run 2026-10-22) | 46d 22h | **1.** Rebase on main, resolve conflicts and re-run CI, or close. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `devin/1796452698-ipad-todos` (stacked; that branch merged as #59) | Mergeable (`unstable`) | 3 Vercel previews failed (rate limited) | 2d 19h | **Close.** Head is 0 ahead / 124 behind main. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `devin/1796453209-ipad-events` (stacked on #60) | Mergeable (`unstable`) | 3 Vercel previews failed (rate limited) | 2d 19h | **Close.** Head is 0 ahead / 115 behind main. |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | `devin/1796453976-board-pictures` (stacked on #61) | Mergeable (`unstable`) | `gudvector-sitev2` preview OK; 2 previews rate limited | 2d 18h | **Close.** Head is 0 ahead / 114 behind main. |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets | `devin/1796457972-oma-name` (stacked on #62) | Mergeable (`unstable`) | `gudvector-sitev2` preview OK; 2 previews rate limited | 2d 17h | **Close.** Head is 0 ahead / 108 behind main. |

The site stack runs #60 → #61 → #62 → #63. None of the four heads has commits that main lacks, so closing them loses nothing.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `577aedd` (#163), 2026-12-07 23:54 UTC. |
| GVAS Railway production | Latest GitHub deployment record is `577aedd`, `success` at 2026-12-07 23:54 UTC. The record doesn't name the Railway service, so verify the **web** service redeployed; web doesn't auto-deploy on push. |
| Larkspur demo (Railway) | Latest GitHub deployment record is `577aedd`, `success` at 2026-12-07 23:55 UTC. `web-demo-5831.up.railway.app` not probed (outside network allowlist; failed to respond in prior pass). |
| GVAS HTTP probes | `/health` returns **404** (356 ms) and `/` returns **404** (252 ms). `/healthz` returns **200** `{"status":"ok"}` (253 ms). |
| gudvector-site main & Vercel production | Main is `c11e059` (#122), 2026-12-07 19:42 UTC. `Production` deployed `c11e059` with `success` at 19:43 UTC. |
| gudvector-site.vercel.app | `/` returns **200** (197 ms). `/q/nonexistent-token` returns **200** "couldn't find" (1176 ms), so the site is wired to GVAS. `/portal` returns **200** (260 ms). |
| gudvector.com | **Up.** Resolves to `216.198.79.1` (Vercel). `/` returns **200** (206 ms) and `/q/nonexistent-token` returns **200** "couldn't find" (300 ms). `www` returns **308** (138 ms). |
| Vercel previews | Site PR previews fail with Vercel build rate limit. Production deploys are not affected. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking, with a per-business scheduler switch. `/calendly/events` returns 404 (webhook not mounted). Provider runtime status is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified** (updated 2026-10-08 16:01 UTC). |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**. A second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` (7 events). |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [ ] Rebase GVAS #97 on main and resolve its merge conflicts, then re-run CI, or close it.
- [ ] Close site #60–#63. Their contents are already on main.
- [ ] Check in Railway that the **web** service runs `577aedd`. Web doesn't auto-deploy on push; the worker does.
- [x] Larkspur demo deploy: GitHub records `577aedd` as `success`.
- [x] Namecheap WHOIS verification is done. `gudvector.com` resolves and serves the site from Vercel.
- [ ] Swap `site_url`/CORS/Telnyx URLs in the GVAS business config from `gudvector-site.vercel.app` to `gudvector.com`. Public checks can't confirm this.
- [x] Telnyx toll-free verification is **Verified**. Customer SMS still needs recorded consent.
- [ ] Confirm whether the Telnyx campaign text (matching the #35 consent wording) is approved. This dashboard can't check it.
- [ ] Set `GVAS_CALENDLY_WEBHOOK_SIGNING_KEY` and register the Calendly webhook. `/calendly/events` returns 404.
- [ ] Remove or disable the Stripe webhook for `web-demo-5831.up.railway.app`.
- [ ] Check the Vercel deployment rate limit. PR previews are still blocked.
- [ ] Fix intake threat-model finding **M1** before building more on the intake path.
- [ ] Update `docs/roadmap.md`. It was last changed 2026-10-12 and lists none of the owner-text assistant, scheduling engine or household/Oma work.
- [ ] Revoke temporary tokens given to Devin (Railway, Stripe test key, Calendly, Cloudflare R2, Telnyx, OpenRouter, Cursor, Vercel).
- [ ] Stripe: switch to live keys at production cutover. Stripe Connect for multi-tenant payouts is deferred.

## Roadmap

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) is unchanged since 2026-10-12 (`2348d85`) and is out of date. It doesn't list #78–#163.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, and worker logging. R2 storage and plan custody, cost ceilings and Calendly lookup. Slack/Telnyx quotes, hosted quotes and Stripe Checkout. The customer portal, recurring quotes, AI booking and per-business intake. Owner notifications, the owner dashboard and SMS consent. Reschedule/cancel with signed decision links, and owner notification e-mails.
- **In progress.** The September audit follow-ups. All four are recorded as landed (#23, #25, #26, #28).
- **Next in order.**
  1. Business-specific DOCX letterhead templates.
  2. The office manager over Slack/SMS with owner-confirmed writes. It is not started, its design review is pending, and M1 must be fixed first.
  3. Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates, and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, the business-key contact form API and a per-business Calendly timezone. A customer-editable phone in the portal. Using the channel-agnostic owner-understanding step in Slack and SMS.

## Recent changes (merged, 2026-12-01 → 2026-12-08)

**gud-vector-agent-suite (65).** #99–#163, merged 2026-12-05 → 2026-12-07 23:54 UTC.

- **Newest (2026-12-07).** #150 and #152 flight/tail lookup (EJA629 ↔ N629QS). #151 and #158 picture handling. #153 small changes by text with undo. #154 "just for me" privacy. #155 birthdays and anniversaries. #156 morning summary and nudges. #157 dinner ideas at 3:30 PM. #159 morning text and nudges setting. #160 texted-in cut-outs as free stickers, kept in Mine. #161 several small adds in one text with one undo; birthdays and anniversaries kept for the screen's look. #162 "that's a sticker" after a picture turns it into one (undo puts the photo back); no "Got it" without a change. #163 tight cut-outs whose subject reaches the picture's edges still lift.
- **Scheduling engine.** V1a–V1e: #99, #102, #103, #104, #105.
- **Household counter calendar.** #100, #101, #107 chores, #108 pairing code, #111 weather, #113 recurring chores, #114/#115 screen to-dos and events, #119, #123 settings, #125, #126, #127, #129 board layout, #130 chore rules, #135, #137, #147 stickers, #148 stickies edit, #149 status-tag removal.
- **Mom Bot / Oma.** #106, #109, #110, #112, #117, #120, #121 phone approvals, #128 cancel by text, #131 kitchen timers, #132 grocery list, #133 voice, #134 Pinboard/shopping list naming.
- **Flights.** #136, #139, #140, #142, #143, #145.
- **Pictures.** #116, #118, #122, #124, #138, #141, #144, #146.

**gudvector-site (70).** #49–#122 (except #60–#63), merged 2026-12-05 → 2026-12-07 19:42 UTC.

- **Newest (2026-12-07).** #115 plane panel "flight or tail". #116 "Ask Yes before small changes" setting. #117 Oma's morning summary card. #118 "Dinner?" card and dinner setup. #119 Pinboard pins items without a white mat. #120 "Morning text and nudges" switch. #121 free-standing texted-in stickers and a Mine tab. #122 birthdays and anniversaries in a rose look, with a Settings switch.
- **`/display` counter screen.** #49–#59, #64–#77 (cork board, no-JS Safari, Home Screen app, Oma Approve, Add form, auto-reload).
- **Settings.** #78 text size, #79 live preview, #80 samples, #84 idle view, #90.
- **Pinboard.** #81, #83 cork background, #85 full screen, #93, #95, #102, #110, #111 stickies edit, #112 sticker tray.
- **Timers, shopping list, voice.** #86, #87, #88, #92.
- **Plane panel and globe.** #91, #94, #97, #99, #100, #101, #103, #104, #106, #107.
- **Calendar.** #82, #89, #96 month picker, #98, #105, #108 holidays, #109 demo calendar, #113 kind tints, #114 status-tag removal.
