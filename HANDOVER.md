# HANDOVER GUIDE — RupeeDesk Auto-Reels (Buffer API + Read-Only GitHub Pages Dashboard)

## 1. What This Repo Does
1. **Auto-Posts Reels to Instagram (`upload_reel.py` + `post_reels.yml`):**
   - Reads the oldest `READY` row from Google Sheet `Reels_Topic_Tracker` (`Reels_Log` tab) inside Google Drive folder `Auto_Reels_Queue`.
   - Publishes the MP4 as an Instagram Reel via **Buffer GraphQL API** (`https://api.buffer.com`) with `isAiGenerated: true` (compliant with Instagram's Dec 2, 2026 AI label rule).
   - Polls Buffer until `status == "sent"`, revokes the temporary public Drive link, marks the Sheet row `POSTED`, moves the MP4 to `Auto_Reels_Queue/Posted/`, and refreshes the read-only dashboard.
2. **Live Read-Only Status Dashboard (`build_dashboard.py` + `update_dashboard.yml` + GitHub Pages):**
   - Generates a fast, mobile/Chrome-friendly static page at `docs/index.html`.
   - Shows:
     - **Next 3 Upcoming Reels (`READY`)**: Date, Slot, Category, Title, Filename, full Caption & Hashtags.
     - **Already Uploaded Reels (`POSTED`)**: Latest 25 uploaded Reels with Date, Slot, Title, and Caption.
   - Strictly **read-only**: zero edit buttons, zero Google Drive links exposed, zero credentials in HTML.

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
