# Güd Vector — Project Status Dashboard

**Last updated 2026-12-09 20:07 UTC**

## Where we are

Since the last refresh (2026-12-09 14:06 UTC), GVAS merged **#184** (`878c1e4`, House memory: house profile, why/how/rough cost/who on every job, Fixed for report items, read-only local pro lookup) and opened **#185** (Speed up first view of new sticker pictures — mergeable, all 5 CI checks green). gudvector-site merged **#150** (`ab80fb8`, House page: Your house box, why/how/cost/who on each job, Jan 2025 reports filter with Fixed, read-only local pro lookup). GitHub records successful Railway `production` and `larkspur-demo / demo` deployments of `878c1e4` at 16:17 UTC, and Vercel `Production` deployed `ab80fb8` at 16:22 UTC. The backend `/healthz` returns 200. Both `gudvector-site.vercel.app` and `gudvector.com` return 200 and serve the quote portal wired to GVAS. Telnyx toll-free is **Verified**. The Stripe sandbox webhook is enabled with 7 events. **GVAS #97 still has merge conflicts** (`dirty`, 5 ahead / 282 behind main), and `POST /calendly/events` still returns 404 (webhook not mounted). Site #60–#63 contain no commits that aren't already on main, and site PR previews still fail with Vercel's build rate limit. The Devin git proxy returned HTTP 403, so this commit went through the GitHub API.

## Demo pipeline

Statuses come from public GET/POST probes, provider APIs and GitHub deployment records. This pass was read-only: it did not book, send, sign in or pay.

| Step | Status | Note |
| --- | --- | --- |
| Contact form | LIVE | Both site homepages return 200. The form is wired to Resend. |
| Calendly | LIVE / BLOCKED | Lookup, availability and booking are deployed. `POST /calendly/events` returns 404 because the webhook is not mounted. |
| Quote drafting | LIVE | The Slack and Telnyx owner flows are deployed (`878c1e4`). |
| Owner approval | LIVE / PR OPEN | Slack/SMS commands, signed e-mail links and dashboard approve/decline are live. Natural yeses are in #97, which has merge conflicts. |
| Email/SMS delivery | LIVE | Resend is wired. Telnyx toll-free is **Verified**. Customer SMS needs recorded consent. |
| /q/\<token\> portal | LIVE | `/q/nonexistent-token` returns 200 "couldn't find" on gudvector-site.vercel.app and gudvector.com. |
| Stripe payment | LIVE (sandbox) | The production webhook is `enabled` in test mode with 7 events. |
| Customer portal | LIVE | `/portal` returns 200 on Vercel. |
| AI booking agent | LIVE | `/v1/businesses/{key}/intake/*` is deployed, and the site chat widget is live. |

## Open PRs

| Repo | PR | Title | Base | Mergeable | CI | Age | Merge order |
| --- | --- | --- | --- | --- | --- | --- | --- |
| gud-vector-agent-suite | [#185](https://github.com/ckoutz/gud-vector-agent-suite/pull/185) | Speed up first view of new sticker pictures (outline as two line passes) | `main` | Mergeable (`clean`). 1 ahead / 0 behind main. | 5 checks passed (`ruff`, `mypy`, `pytest`, `alembic`, Devin Review) | 2h 45m | **1.** Ready to merge to `main`. |
| gud-vector-agent-suite | [#97](https://github.com/ckoutz/gud-vector-agent-suite/pull/97) | Owner texts: natural yeses confirm; a short unclear reply keeps the change waiting | `main` | **Conflicts** (`dirty`). 5 ahead / 282 behind main. | 5 checks passed (last run 2026-10-22) | 48d 16h | **2.** Rebase on main, resolve conflicts and re-run CI, or close. |
| gudvector-site | [#60](https://github.com/ckoutz/gudvector-site/pull/60) | Counter screen: + Event (add only) with confirm step and 5-minute Undo | `devin/1796452698-ipad-todos` (stacked; that branch merged as #59) | Mergeable | 3 Vercel previews failed (rate limited); Devin Review passed | 4d 13h | **Close.** Head is 0 ahead / 152 behind main. |
| gudvector-site | [#61](https://github.com/ckoutz/gudvector-site/pull/61) | Cork board: picture cards (crooked polaroids, enlarge with Pin/Unpin and Take down, shelf) | `devin/1796453209-ipad-events` (stacked on #60) | Mergeable | 3 Vercel previews failed (rate limited); Devin Review passed | 4d 13h | **Close.** Head is 0 ahead / 143 behind main. |
| gudvector-site | [#62](https://github.com/ckoutz/gudvector-site/pull/62) | Display: the assistant is called Oma (box title, Home Screen app name) | `devin/1796453976-board-pictures` (stacked on #61) | Mergeable | gudvector-sitev2 preview & Devin Review OK; 2 previews rate limited | 4d 12h | **Close.** Head is 0 ahead / 142 behind main. |
| gudvector-site | [#63](https://github.com/ckoutz/gudvector-site/pull/63) | Side column: Due soon for dated to-dos; Family stickies, no to-dos on pets | `devin/1796457972-oma-name` (stacked on #62) | Mergeable | gudvector-sitev2 preview & Devin Review OK; 2 previews rate limited | 4d 11h | **Close.** Head is 0 ahead / 136 behind main. |

The site stack runs #60 → #61 → #62 → #63. None of the four heads has commits that main lacks, so closing them loses nothing.

## Deploy & health

| Target | Result |
| --- | --- |
| GVAS main | `878c1e4` (#184), 2026-12-09 16:17 UTC. |
| GVAS Railway production | Latest GitHub deployment record is `878c1e4`, `success` at 2026-12-09 16:17 UTC. The record doesn't name the Railway service, so check that the **web** service redeployed; web doesn't auto-deploy. |
| Larkspur demo (Railway) | Latest GitHub deployment record is `878c1e4`, `success` at 2026-12-09 16:17 UTC. `web-demo-5831.up.railway.app` is not on this session's network allowlist, so live HTTP status is unknown. |
| GVAS HTTP probes | `/health` returns **404** (311 ms) and the fallback `/` returns **404** (300 ms). The app's `/healthz` returns **200** `{"status":"ok"}` (303 ms). |
| gudvector-site main and Vercel production | Main is `ab80fb8` (#150), 2026-12-09 16:21 UTC. `Production` deployed the same commit with `success` at 16:22 UTC. |
| gudvector-site.vercel.app | `/` returns **200** (565 ms). `/q/nonexistent-token` returns **200** "couldn't find" (1390 ms), so the site is wired to GVAS. `/portal` returns **200** (310 ms). |
| gudvector.com | **Up.** Resolves to `216.198.79.1` (Vercel). `/` returns **200** (180 ms) and `/q/nonexistent-token` returns **200** "couldn't find" (351 ms). `www` returns **308** → `https://gudvector.com/` (78 ms). |
| Vercel previews | Site PR previews fail with Vercel's build rate limit. Production deploys are not affected. |

## Integrations

| Integration | Status |
| --- | --- |
| Calendly | Wired for lookup, availability and booking, with a per-business scheduler switch. `POST /calendly/events` returns 404 (webhook not mounted). Provider runtime status is unknown. |
| Resend | Wired for contact forms, quote links, magic links and owner email. Delivery status is unknown. |
| Telnyx | Request `f77d0422-bdb9-5f33-9783-2cba342f865c` (+18775411550) is **Verified**. |
| Stripe | Sandbox (`livemode=false`). `web-production-9d848.up.railway.app/webhooks/stripe` is `enabled` with **7 events**. A second endpoint, `web-demo-5831.up.railway.app/webhooks/stripe`, is also `enabled` (7 events). |
| Slack | `/slack/events` is wired on GVAS. Live status is unknown; this pass made no Slack calls. |
| OpenAI | Wired for review, quotes, intake, owner texts and Oma. Runtime status is unknown. |
| Cloudflare R2 | Wired when `GVAS_R2_*` is set. Runtime status is unknown. |

## Owner to-do

- [ ] Merge GVAS #185 (clean, all 5 CI checks green) and trigger Railway **web** service deploy after merging.
- [ ] Rebase GVAS #97 on main and resolve its merge conflicts, then re-run CI, or close it.
- [ ] Close site #60–#63. Their contents are already on main.
- [ ] Check in Railway that the **web** service runs `878c1e4`. Web doesn't auto-deploy on push; the worker does.
- [x] Larkspur demo deploy: GitHub records `878c1e4` as `success`.
- [x] Namecheap WHOIS verification is done. gudvector.com resolves and serves the site from Vercel.
- [ ] Swap site_url/CORS/Telnyx URLs in the GVAS business config from gudvector-site.vercel.app to gudvector.com. Public checks can't confirm this.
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

The [roadmap on main](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/roadmap.md) is unchanged since 2026-10-12 (`2348d85`) and is out of date. It doesn't list #78–#184.

- **Done.** Text and voice field notes, evidence review, DOCX publishing and email, and worker logging. R2 storage and plan custody, cost ceilings and Calendly lookup. Slack/Telnyx quotes, hosted quotes and Stripe Checkout. The customer portal, recurring quotes, AI booking and per-business intake. Owner notifications, the owner dashboard and SMS consent. Reschedule/cancel with signed decision links, and owner notification e-mails.
- **In progress.** The September audit follow-ups. All four are recorded as landed (#23, #25, #26, #28).
- **Next in order.**
  1. Business-specific DOCX letterhead templates.
  2. The office manager over Slack/SMS with owner-confirmed writes. It is not started, its design review is pending, and M1 must be fixed first.
  3. Retention and redaction of transcripts, media and reports.
- **Open decisions.** Who supplies the DOCX templates, and where the binding manifest lives. D1–D6 in the [office manager design](https://github.com/ckoutz/gud-vector-agent-suite/blob/main/docs/office_manager.md).
- **Other follow-ups.** Stripe Connect payouts, the business-key contact form API and a per-business Calendly timezone. A customer-editable phone in the portal. Using the channel-agnostic owner-understanding step in Slack and SMS.

## Recent changes (merged, 2026-12-02 → 2026-12-09)

**gud-vector-agent-suite (86).** #99–#184, merged 2026-12-05 00:08 → 2026-12-09 16:17 UTC.

- **Newest (since last refresh).** #184 House memory: house profile, why/how/rough cost/who on every job, Fixed for report items, read-only local pro lookup.
- **2026-12-09 (earlier).** #175 house jobs (Oma's list + Jan 2025 inspection watch list, 1–2/week texted to Cam alone, Due soon and morning card). #176 never write to Emily's own calendar (always Family). #177 Pinboard Recently removed tray (30 days, put back, empty). #178 shared sticker library renamed Ours. #179 Ours holds 500 with picker thumbnails. #180 daily database + picture backups kept 30 days (throwaway DB restore only). #181 night mode by set hours (9 PM–6 AM default) or sunset. #182 Ours category tabs (Oma names texted sticker tab; move, add, rename, drop). #183 Pinboard cards Move to shelf and Put on board.
- **2026-12-08.** #162 "that's a sticker" after a picture turns it into one. #163 tight cut-outs still lift. #164 only the exact same picture is a duplicate. #165 small board copy with outline and shadow. #166 flat-colour/checkerboard pictures lift with "sticker". #167 day stickers on calendar days; birthday/anniversary stickers. #168 every month day stickers; remove repeating sticker for one day. #169 per-day turn and size saved by Oma. #170 Day view sticker-zone position. #171–#174 one day sticker a day with replace/undo, repeating turn/size, Month/Week corner nudge, move keeping per-day turn and size.
- **2026-12-07.** #150/#152 flight/tail lookup. #151, #158 picture handling. #153 small changes by text with undo. #154 "just for me" privacy. #155 birthdays and anniversaries. #156 morning summary and nudges. #157 dinner ideas. #159 morning text setting. #160 texted-in cut-outs as free stickers. #161 several small adds in one text with one undo.
- **Scheduling engine.** V1a–V1e: #99, #102, #103, #104, #105.
- **Household counter calendar.** #100, #101, #107, #108, #111, #113, #114/#115, #119, #123, #125, #126, #127, #129, #130, #135, #137, #147, #148, #149.
- **Mom Bot / Oma.** #106, #109, #110, #112, #117, #120, #121, #128, #131, #132, #133, #134.
- **Flights.** #136, #139, #140, #142, #143, #145.
- **Pictures.** #116, #118, #122, #124, #138, #141, #144, #146.

**gudvector-site (98).** #49–#150 (except #60–#63), merged 2026-12-05 01:03 → 2026-12-09 16:21 UTC.

- **Newest (since last refresh).** #150 House page: Your house box, why/how/cost/who on each job, Jan 2025 reports filter with Fixed, read-only local pro lookup.
- **2026-12-09 (earlier).** #138 House page in Settings and house jobs in Due soon. #139 reuse identical ranges on iPad initial load. #140 Add form never sends Emily's own calendar id. #141 red ✕ on picked-up stickers/cards (no Yes) and Recently removed tray. #142 shared library tab renamed Ours. #143 Ours shows up to 500, 60 at a time, lazy-loaded thumbnails. #144 Offline banner with last-updated time and queued Pinboard moves. #145 night mode by set hours, sunset, on/off with warmer dimmer. #146 QA fixes (Month "+N more" above stickers, Oma box shows all on tap, word wrap, short Day card ellipsis). #147 Ours category tabs and management. #148 Move to shelf and Put on board on enlarged Pinboard cards. #149 QA fixes (Pinboard header wraps, overnight events read "to 1 AM", clock AM on one line, long Week titles clamp).
- **2026-12-08 / early 12-09.** #123–#137 stickers, Pinboard ordering, Every month day stickers, add-form wipe fix, Day by person sticker zone, Month/Week corner stickers and resize, timed Family event bands, corner ✕, and sticker/calendar QA fixes.
- **2026-12-07.** #115 plane panel "flight or tail". #116 "Ask Yes before small changes". #117 morning summary card. #118 "Dinner?" card. #119 Pinboard without a white mat. #120 morning text switch. #121 free-standing stickers and a Mine tab. #122 birthdays and anniversaries in a rose look.
- **`/display` counter screen.** #49–#59, #64–#77.
- **Settings.** #78, #79, #80, #84, #90.
- **Pinboard.** #81, #83, #85, #93, #95, #102, #110, #111, #112.
- **Timers, shopping list, voice.** #86, #87, #88, #92.
- **Plane panel and globe.** #91, #94, #97, #99, #100, #101, #103, #104, #106, #107.
- **Calendar.** #82, #89, #96, #98, #105, #108, #109, #113, #114.
