# HANDOVER GUIDE — RupeeDesk Auto-Reels (Buffer API + Read-Only GitHub Pages Dashboard)

## 1. What This Repo Does
1. **Auto-Posts Reels to Instagram (`upload_reel.py` + `post_reels.yml`):**
   - Reads the oldest `READY` row from Google Sheet `Reels_Topic_Tracker` (`Reels_Log` tab) inside Google Drive folder `Auto_Reels_Queue`.
   - Publishes the MP4 as an Instagram Reel via **Buffer GraphQL API** (`https://api.buffer.com`) with `isAiGenerated: true` (compliant with Instagram's Dec 2, 2026 AI label rule).
   - Polls Buffer until `status == "sent"`, revokes the temporary public Drive link, marks the Sheet row `POSTED`, moves the MP4 to `Auto_Reels_Queue/Posted/`, and refreshes the read-only dashboard.
   - **A row is `POSTED` only after Buffer confirms `sent`.** If Buffer does not confirm within 6 minutes the row becomes `TIMEOUT:<buffer_post_id>` (never READY, never POSTED); the next run re-checks it and turns it into `POSTED` (confirmed) or `FAILED` (Buffer error). A Buffer-reported error marks the row `FAILED` and fails the workflow. A row stays `READY` only if Buffer never created a post.
   - **One bad row never blocks the queue.** `upload_reel.py` walks all `READY` rows oldest-first and stops after the first Reel that is posted (or goes TIMEOUT). A row with a bad file/link (Drive 400/403/404, MP4 not found) or a Buffer media/createPost rejection is marked `FAILED` and the next READY row is tried in the same run. Network errors, 5xx, rate limits, auth problems and unknown errors leave the row `READY` and stop the run (retried at the next slot). Safety cap: max 3 `FAILED` rows per run so a systemic problem cannot wipe the whole queue. If the Drive Link id is not accessible, the script also tries to find the MP4 by filename inside `Auto_Reels_Queue`.
   - Buffer/Meta errors that mention an outage / retry-later leave the row `READY` (nothing was published). If 2 rows fail with the *same* Buffer error in one run it is treated as systemic: those rows are set back to `READY` and the run stops. (Added after a Meta outage on 2026-12-14 wrongly marked rows 8-10 `FAILED` — reset those to `READY` by hand.)
   - To retry a `FAILED` row: fix the file/link, then set its Status back to `READY` by hand.
2. **Live Read-Only Status Dashboard (`build_dashboard.py` + `update_dashboard.yml` + GitHub Pages):**
   - Generates a fast, mobile/Chrome-friendly static page at `docs/index.html`.
   - Shows:
     - **Next 3 Upcoming Reels (`READY`)**: Date, Slot, Category, Title, Filename, full Caption & Hashtags.
     - **Already Uploaded Reels (`POSTED`)**: Latest 25 uploaded Reels with Date, Slot, Title, and Caption.
   - Strictly **read-only**: zero edit buttons, zero credentials in HTML.
   - **Live queue:** `docs/app.js` (with `docs/style.css`) runs in the visitor's browser, reads the `Reels_Log` tab through the public read-only Google Sheet CSV (`.../gviz/tq?tqx=out:csv&headers=1&sheet=Reels_Log`, sheet must stay *Anyone with the link: Viewer*) and shows live READY / POSTED / DEMO counts and rows (refresh every 2 min). If the fetch fails, the static snapshot written by `build_dashboard.py` stays visible. Health banner (Google/Buffer) is still build-time.
   - Note: the spreadsheet ID is visible in `docs/app.js` (public repo); anyone with it can read the shared sheet (all tabs).

## 2. Why Public Repo Is Safe (And Better) Here
- On GitHub Free, **GitHub Pages** requires a **Public** repository (and Public repos also get **unlimited GitHub Actions minutes**).
- All sensitive credentials (`BUFFER_API_KEY`, `GOOGLE_SERVICE_ACCOUNT_JSON`) are stored strictly in **GitHub Secrets** (encrypted, never readable by visitors).
- The generated `docs/index.html` only displays Reel titles, captions, hashtags, and statuses (the same public content going on Instagram).

## 3. Pre-Hostel 5-Minute Setup & Test Checklist
1. Create a fresh **Public** repository on GitHub (e.g., `rupeedesk-auto-reels`).
2. Unzip `rupeedesk-auto-reels-buffer-v2.zip` and upload all files (making sure `.github/workflows/` and `docs/` folders stay intact).
3. Add 2 Secrets in `Settings -> Secrets and variables -> Actions`:
   - `BUFFER_API_KEY`
   - `GOOGLE_SERVICE_ACCOUNT_JSON`
4. Enable GitHub Pages in `Settings -> Pages` -> `Deploy from a branch` -> `main` -> `/docs` -> **Save**.
5. Run these 3 tests from the **Actions** tab:
   - Run **Test Buffer Connection & List Channels** -> verify green checkmark & Instagram channel `Status: OK`.
   - Run **Update Read-Only Dashboard** -> open `https://<username>.github.io/<repo-name>/` in Chrome and bookmark it!
   - Ensure 1 test Reel has `Status = READY` in `Reels_Topic_Tracker`, then run **Auto Post Reels to Instagram (Buffer)** -> verify it posts live to Instagram and moves to `Already Uploaded Reels` on your dashboard!

## 4. Schedules (UTC, off-peak minutes on purpose)
GitHub drops/delays cron runs on busy minutes (`:00`, `:30`), so everything runs at `:07`/`:37` UTC.
| Workflow | Cron (UTC) | IST |
|---|---|---|
| `post_reels.yml` | `37 3,8,11,13,17 * * *` | 9:07 AM, 2:07 PM, 5:07 PM, 7:07 PM, 11:07 PM |
| `update_dashboard.yml` | `7 */4 * * *` | every 4 h at :37 IST |
| `keepalive.yml` | `7 4 1,25 * *` | 1st & 25th, 9:37 AM |

- `post_reels.yml` uses `concurrency: post-instagram-reel` (cancel-in-progress false): two triggers never run at once.
- **Duplicate guard** (`scripts/dup_guard.sh`): skips a `post_reels` run if another run finished successfully in the last 1 min (simultaneous duplicate only; back-to-back Reels must go through). Manual test: run with input `force = true` to bypass.
- All workflows push via `scripts/git_push_retry.sh` (`git pull --rebase --autostash` + retry loop) so concurrent commits cannot break a run.

## 5. Optional exact-time trigger (cron-job.org) — recommended while away
GitHub free-tier cron can still be late. Add a free cron-job.org job per slot (timezone Asia/Kolkata, 7:07 / 14:07 / 17:07 / 19:07 / 23:07 or whatever you want):
- URL: `https://api.github.com/repos/hariom2008h/rupeedesk-auto-reels-v2/actions/workflows/post_reels.yml/dispatches`
- Method `POST`, body `{"ref":"main"}`
- Headers: `Authorization: Bearer <fine-grained PAT>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `Content-Type: application/json`
- PAT: fine-grained, only this repo, permission **Actions: Read and write** (nothing else), with an expiry longer than your trip.
- Keep the GitHub cron as backup: the guard + concurrency make double triggers harmless.

## 6. PRIMARY trigger: Apps Script poller (post as soon as Gemini finishes a Reel)
- Code: `apps_script/reels_poller.gs` (runs in the user's Google account, trigger every 5 min via `installTrigger()`).
- It looks at the OLDEST `READY` row in `Reels_Log` (same row `upload_reel.py` picks). When its MP4 has been unchanged for 3 min (and > 100 KB) it calls GitHub `workflow_dispatch` on `post_reels.yml`. No fixed delay: Reel goes out ~3-8 min after Gemini finishes it.
- If the row is still READY 30 min after a dispatch (e.g. Meta outage) it dispatches again, up to 12 tries, then emails the owner. Dispatch HTTP errors also send an email.
- GitHub token lives ONLY in Apps Script > Project Settings > Script properties > `GITHUB_TOKEN` (fine-grained, this repo, Actions: Read and write). Never paste it in code or chat.
- `DRY_RUN = true` in the file = log only. Set to `false` to go live.
- GitHub cron slots in `post_reels.yml` stay as a FALLBACK only (they post nothing when the queue is empty). cron-job.org is no longer needed; delete its jobs (including the old `test-buffer` one that fires every 15 min).
- Before going live: delete old READY rows you do not want posted immediately.

## 7. Two Instagram pages, multipart Reels, dashboard v2 (2026-12-19)
- **Routing:** filename containing `slot2`/`slot5` -> secret `BUFFER_CHANNEL_ID_PAGE2` (`@itihaasdesk`); everything else -> the other Instagram channel in Buffer (`@RupeeDesk`). Missing secret on a slot2/slot5 video = clear error, row stays READY, never posted to the main page.
- **`multipart_mp4_v1`:** see README section 5b. Cleanup of `.partNN` + manifest is best effort (trash, else shrink to 0 bytes and move out of the queue folder). A checksum mismatch marks the row FAILED without touching Drive or Buffer.
- **Dashboard v2:** `docs/index.html` (generated) embeds a JSON snapshot of every row; `docs/app.js` + `docs/style.css` render page tabs, KPI strip, status chips, month filter, search, 12-per-page pagination, caption copy and the video preview modal. The page of a Reel is decided from its filename first (slot2/5 or "itihaasdesk" = @itihaasdesk), then the Slot column; default @RupeeDesk.
- `scripts/test_drive_write.py` + workflow *Test Google Drive Write Access* prove the in-place overwrite works (it leaves `_probe_update_test.bin` in the queue folder; keep it).
