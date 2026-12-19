# Auto-Reels: Gemini → Google Drive → Instagram (100% free, runs by itself)

An automatic Instagram Reels pipeline. **Gemini** (scheduled) makes the videos, **Google Drive + Google Sheets** hold the queue, **GitHub Actions** posts them to Instagram through the **Buffer API**, and a small **GitHub Pages dashboard** shows what is queued and what is posted. Once set up, it needs no phone and no laptop.

It was built for the Instagram channel `rupeedesk.in` (5 Reels/day, Indian business and startup news), but nothing is tied to that niche. Change the Gemini prompts and it works for any topic.

> Reels are posted with Instagram's **"AI info" label** (`isAiGenerated: true`).

---

## 1. How it works

```
 Gemini (scheduled, 5x/day)
   │  1. makes an MP4 Reel
   │  2. saves it in Google Drive folder  Auto_Reels_Queue
   │  3. adds a row in Google Sheet       Reels_Topic_Tracker  (tab Reels_Log, Status = READY)
   ▼
 Google Apps Script  (every 5 min, free)        ← PRIMARY trigger
   │  sees the oldest READY row; once its MP4 stopped changing (upload finished)
   │  → calls GitHub "workflow_dispatch" on post_reels.yml
   ▼
 GitHub Actions: post_reels.yml  →  upload_reel.py
   │  4. picks the oldest READY row, makes the Drive file temporarily readable
   │  5. Buffer GraphQL createPost (Instagram Reel, shareNow, AI label on)
   │  6. polls Buffer until status = "sent"
   │  7. marks the row POSTED, moves the MP4 to Auto_Reels_Queue/Posted,
   │     rebuilds the dashboard and commits docs/
   ▼
 GitHub Pages dashboard (docs/index.html + style.css + app.js)   ← read-only
```

GitHub's own `schedule` cron is kept only as a **fallback** (it posts nothing if the queue is empty). Free-tier GitHub cron is often hours late or skips runs, which is why Apps Script is the main trigger.

### Row status model (`Reels_Log` → column `Status`)

| Status | Meaning |
| :-- | :-- |
| `READY` | Waiting in the queue. Oldest READY row is posted first. |
| `POSTED` | Buffer confirmed `sent`. Only set after confirmation. |
| `TIMEOUT:<buffer_post_id>` | Buffer did not confirm in 6 minutes. Never re-posted; the next run re-checks and turns it into `POSTED` or `FAILED`. |
| `FAILED` | Bad file/link or Buffer rejected it. Fix it and set the row back to `READY` by hand. |
| `DEMO` | Example row, shown in the dashboard's Demo section, never posted. |

Safety behaviour in `upload_reel.py`:
- **One bad row never blocks the queue.** Bad file or link (Drive 400/403/404) or a Buffer rejection → `FAILED`, next row is tried. At most 3 FAILED rows per run.
- **Temporary problems leave the row `READY`** (network error, 5xx, rate limit, auth, Meta/Buffer outage). It is retried later.
- If the same Buffer error hits 2 rows in one run it is treated as an outage: both rows go back to `READY` and the run stops.
- If the Drive link in the Sheet is wrong, the script also looks for the MP4 by filename inside `Auto_Reels_Queue`.
- A duplicate guard (`scripts/dup_guard.sh`) skips a run only if another run succeeded in the last 1 minute. Concurrency group `post-instagram-reel` means two runs never overlap.
- Every commit goes through `scripts/git_push_retry.sh` (rebase + retry) so parallel runs cannot break each other.

---

## 2. What you need

- A GitHub account (public repo → free Pages + unlimited Actions minutes)
- A Google account (Drive, Sheets, Apps Script)
- A [Buffer](https://buffer.com) account with your Instagram **Professional** account connected (Free plan: 3 channels). Create an API key in Buffer settings.
- A Google Cloud **service account** with the Drive API and Sheets API enabled
- Gemini (with scheduled actions) to generate the Reels. Any other tool that saves an MP4 in Drive and adds a Sheet row will work too.

---

## 3. Setup, step by step

### Step 1: Fork or copy this repo
Keep it **Public** (needed for free GitHub Pages). It contains no secrets.

### Step 2: Google Drive and Sheet
1. In Drive create a folder named exactly **`Auto_Reels_Queue`**. Create a subfolder **`Posted`** inside it (the script also creates it if missing).
2. Inside that folder create a Google Sheet named exactly **`Reels_Topic_Tracker`** with a tab named **`Reels_Log`**.
3. Row 1 must be the header. The script finds these columns **by name** (case-insensitive):

   | Header | Used for |
   | :-- | :-- |
   | `Video Filename` | MP4 name in the folder (also the fallback lookup) |
   | `Drive Link` | link to the MP4 |
   | `Instagram Caption` | caption text |
   | `Hashtags` | hashtags, appended to the caption |
   | `Status` | `READY` / `POSTED` / ... |

   Put a few free-form columns before them (for example `Date`, `Slot`, `Category`, `Title`). The dashboard shows them. If header names are not found, the default positions are: Filename = column F, Drive Link = G, Caption = H, Hashtags = I, Status = J.
4. Share the **folder** with the service account email (Editor).
5. For the live dashboard: share the Sheet as **Anyone with the link: Viewer**, and the folder as **Anyone with the link: Viewer** (needed for the video preview player).

### Step 3: Google service account
1. Google Cloud Console → new project → enable **Google Drive API** and **Google Sheets API**.
2. IAM → Service Accounts → create one → Keys → **Add key → JSON**. Download the file.
3. Never commit that file. You will paste its full text into a GitHub secret.

### Step 4: Buffer
1. Connect your Instagram Professional account in Buffer.
2. Buffer → Settings → API → create a key.
3. Optional: run the **Test Buffer Connection & List Channels** workflow (Step 5) to see your channel IDs. If you have more than one Instagram channel, set `BUFFER_IG_CHANNEL_ID`.

### Step 5: GitHub secrets
Repo → Settings → Secrets and variables → Actions → New repository secret:

| Secret | Required | Value |
| :-- | :-- | :-- |
| `BUFFER_API_KEY` | yes | Buffer API key |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | yes | full text of the service-account JSON |
| `BUFFER_IG_CHANNEL_ID` | no | only if you have several Instagram channels |

Then run **Actions → Test Buffer Connection & List Channels**. You want a green check and your Instagram channel with `Status: OK`.

### Step 6: Dashboard (GitHub Pages)
1. Settings → Pages → Source **Deploy from a branch** → branch `main`, folder `/docs`.
2. Run **Actions → Update Read-Only Dashboard** once. Your page will be at `https://<user>.github.io/<repo>/`.
3. **Edit `docs/app.js`:** change `SHEET_ID` to your own Sheet's ID (the long string in the Sheet URL). The page reads the sheet through the public CSV endpoint every 2 minutes. If that fails, the static snapshot from `build_dashboard.py` stays visible.

> The Sheet ID is visible in a public repo, and anyone who has it can read a sheet shared as "Anyone with the link". Do not put private data in that spreadsheet.

### Step 7: Fast posting with Apps Script (recommended)
1. Go to [script.google.com](https://script.google.com) → New project → paste `apps_script/reels_poller.gs`.
2. At the top change `SHEET_ID` and `REPO` (`your-user/your-repo`).
3. Create a **fine-grained GitHub token**: only this repo, permission **Actions: Read and write**, nothing else, expiry longer than you plan to be away.
4. In Apps Script → Project Settings → **Script properties** → add `GITHUB_TOKEN` = that token. **Never paste it into code, chat or a commit.**
5. Leave `DRY_RUN = true` and run `checkAndDispatch` once to see the logs (it only logs). Then set `DRY_RUN = false`.
6. Run `installTrigger()` once. It creates a 5-minute time trigger.
7. Before going live, delete or mark any old `READY` rows you do **not** want posted immediately.

How it behaves: it only looks at the oldest `READY` row. If that MP4 has not changed for 3 minutes and is over 100 KB, it dispatches the workflow. If the row is still READY 30 minutes later, it tries again, up to 12 times, then emails you.

Without Apps Script, the fallback GitHub cron slots in `post_reels.yml` still post, only with GitHub's delays. Edit the times there to your own slots (use odd minutes like `:07` or `:37`, because GitHub drops runs at `:00` and `:30`).

### Step 8: Test
1. Put one test Reel in the folder, add a row with `Status = READY`.
2. Run **Actions → Auto Post Reels to Instagram (Buffer)** by hand, or wait for the Apps Script trigger.
3. Check Instagram and the dashboard. The row should become `POSTED` and the MP4 should move to `Posted/`.

---

## 4. Setting up Gemini

Gemini is the "video maker". You create one **scheduled action** per daily slot, and each one runs the same kind of prompt with a different topic. The slots used in the original project (IST):

| Slot | Time | Topic |
| :-- | :-- | :-- |
| 1 | ~8:00 AM | Breaking business news |
| 2 | ~1:00 PM | Startups and funding |
| 3 | ~4:00 PM | Business hacks / founder mindset |
| 4 | ~6:00 PM | Market, consumer and brand wars |
| 5 | ~10:00 PM | Digital platforms news |

Your Gemini prompt for each slot should tell it to:
1. Pick a fresh topic for the slot's category and avoid repeating earlier topics (check the Sheet).
2. Create a vertical (9:16) Reel, MP4, within Instagram's Reel limits, with voice-over and captions.
3. Save the MP4 in the Drive folder `Auto_Reels_Queue`, with a unique filename.
4. Make sure the folder sharing allows the preview (Anyone with the link: Viewer).
5. Add **one new row** at the bottom of `Reels_Log` with Date, Slot, Category, Title, `Video Filename`, `Drive Link`, `Instagram Caption`, `Hashtags` and **`Status = READY` written last**, after the video is fully saved.
6. Never touch rows whose Status is not `READY`.

Tips:
- Writing `READY` only after the file is saved prevents half-uploaded videos from being posted. Apps Script adds a second check (the file must be unchanged for 3 minutes).
- Gemini scheduled actions can stop. Check now and then that they still run.
- Gemini makes mistakes: wrong links, a missing file, a caption that is too long. This is why the uploader marks such rows `FAILED` and moves on.

---

## 5. Repository map

```text
├── README.md
├── HANDOVER.md                 # Operator notes, schedules, troubleshooting history
├── requirements.txt            # gspread, google-api-python-client, google-auth, requests
├── upload_reel.py              # Sheet/Drive → Buffer GraphQL → Instagram Reel (+ status logic)
├── build_dashboard.py          # Builds docs/index.html (health banner + data snapshot)
├── test_buffer_connection.py   # Buffer API key + channel checker
├── apps_script/
│   └── reels_poller.gs         # Google Apps Script: posts right after Gemini finishes
├── docs/
│   ├── index.html              # Generated page: health banner + data snapshot
│   ├── style.css               # Dashboard styles (mobile-first, dark)
│   └── app.js                  # Tabs, filters, pagination, preview modal, live Sheet refresh
├── scripts/
│   ├── dup_guard.sh            # Skips a run if another succeeded in the last minute
│   └── git_push_retry.sh       # Rebase + retry git push
└── .github/workflows/
    ├── post_reels.yml          # Posts the oldest READY Reel (dispatch + fallback cron)
    ├── update_dashboard.yml    # Rebuilds the dashboard every 4 hours
    ├── test_buffer.yml         # Manual Buffer connection test
    └── keepalive.yml           # Stops GitHub from pausing schedules after 60 days idle
```

---

## 5b. Two Instagram pages and big Reels

**Two pages.** Add the secret `BUFFER_CHANNEL_ID_PAGE2`. A video whose filename contains `slot2` or `slot5` (any case) is posted to that channel. Everything else goes to the other Instagram channel in Buffer (auto-discovered, never the PAGE2 one). If the secret is missing, a `slot2`/`slot5` Reel stops with a clear error and is never posted to the main page. The dashboard splits the two pages with the same rule.

**Big Reels (`multipart_mp4_v1`).** A service account has no storage quota, so it cannot create a large MP4 in a normal My Drive. The producer therefore uploads 4 MB chunks `<base>.mp4.part00, part01, ...`, then a small user-owned placeholder `<base>.mp4`, then `<base>.mp4.manifest.json` (type, `target_file_id`, `total_parts`, `total_bytes`, `sha256`, parts list), and only then the Sheet row with `Drive Link` pointing at the placeholder. `upload_reel.py` finds the manifest, downloads and joins the parts, checks size and SHA-256, and overwrites the placeholder in place (stored in the owner's quota). Then it posts as usual and cleans up the chunks and manifest. A Reel without a manifest follows the normal flow. If the checksum does not match, nothing is overwritten or posted and the row is marked `FAILED`.

## 6. Limits and things to know

- **Buffer free plan:** 3 channels, and the API has a monthly and daily request cap (all keys share it). Each posted Reel costs several API calls (create, status polls, channel lookup). One account at 5 Reels/day fits; several accounts may not. Check Buffer's current limits.
- **Like and share counts cannot be hidden through Buffer.** You can hide the like count per post by hand in Instagram.
- **Posting straight through Meta's Instagram API** instead of Buffer is possible (Business/Creator account plus a Meta developer app; Standard Access needs no App Review for your own accounts; 50 API posts per 24 h per account; the token needs renewal about every 60 days). It is not implemented here.
- **Tokens expire.** Check the expiry of your GitHub token and rotate it. If you ever pasted a token in public, revoke it and create a new one.
- **Re-run vs Run workflow:** use **Run workflow** (new run, latest code). "Re-run" re-uses the old commit and can post a Reel again.
- Runs started by Apps Script show in the Actions list as "Manually run by *your-username*". That is normal. Runs that say "Scheduled" are the GitHub fallback.
- The harmless log line "cannot delete the permission anyoneWithLink" appears when folder-level sharing is inherited.
- Instagram can hold, reject or limit automated content. Follow Instagram's and Buffer's terms and label AI content honestly.

## 7. Troubleshooting

| Problem | What to check |
| :-- | :-- |
| Nothing posts | Is a row `READY`? Does Apps Script show runs every 5 min without errors? Is `DRY_RUN` false? Is the GitHub token still valid? |
| `File not found` / 403 | Folder not shared with the service account, or the Drive Link is wrong. Fix the link or filename, set the row back to `READY`. |
| Row stuck in `TIMEOUT:<id>` | Normal for a few minutes. The next run confirms it. Do not set it back to READY before checking Instagram, or it may post twice. |
| Many `FAILED` rows after an outage | Set them back to `READY` by hand once Buffer/Meta is healthy. |
| Dashboard says "Live sheet unavailable" | Sheet must be "Anyone with the link: Viewer", and `SHEET_ID` in `docs/app.js` must be yours. |
| GitHub cron never runs | Known free-tier behaviour. Use the Apps Script trigger. |

More operator notes are in [HANDOVER.md](HANDOVER.md).

## 8. Security checklist

- Never commit API keys, service-account JSON or GitHub tokens. Use GitHub Secrets and Apps Script Script properties only.
- Give the GitHub token the minimum scope (one repo, Actions read/write).
- Do not store private data in the shared Sheet or Drive folder.

## 9. Contributing and license

Issues and pull requests are welcome. Ideas: support for more Instagram accounts, a direct Meta Graph API publisher, other platforms (YouTube Shorts), token auto-refresh. Add a `LICENSE` file (for example MIT) to tell others how they may reuse this project.
