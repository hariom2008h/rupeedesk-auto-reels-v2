# RupeeDesk Auto-Reels Uploader + Live Read-Only Dashboard (`@rupeedesk`)

100% free, GitHub-only Instagram Reels pipeline powered by **Google Drive + Google Sheets + GitHub Actions + Buffer GraphQL API + GitHub Pages** (with Instagram's official `isAiGenerated: true` label enabled).

## 1. Exact Map of APIs & JSON Files
**NEVER upload any `.json` key or API key as a file in this repo.**
Add only these 2 encrypted secrets in `Settings -> Secrets and variables -> Actions -> New repository secret`:

| GitHub Secret Name | Required? | What to Paste |
| :--- | :--- | :--- |
| `BUFFER_API_KEY` | **Required** | Your Buffer API key (`buffer.com -> Settings -> API`) |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | **Required** | Full `{ ... }` JSON text of `reels-uploader@auto-reels-free.iam.gserviceaccount.com` |
| `BUFFER_IG_CHANNEL_ID` | Optional | Auto-discovered automatically unless you have multiple IG channels |

## 2. Enable Your Live Read-Only Hostel Dashboard (GitHub Pages)
1. Keep this repository **Public** (safe because zero secrets/keys are in files — all secrets stay encrypted in GitHub Secrets; plus Public repos get **free GitHub Pages** + **unlimited GitHub Actions minutes**!).
2. Go to **Settings -> Pages**:
   - **Source:** `Deploy from a branch`
   - **Branch:** `main` -> Folder: `/docs` -> click **Save**.
3. Your read-only Chrome URL will go live in ~1 minute at:
   `https://<your-github-username>.github.io/<repo-name>/`
4. Open **Actions -> Update Read-Only Dashboard -> Run workflow** once to populate it immediately.

## Repository Files
```text
rupeedesk-auto-reels-buffer-v2/
├── README.md
├── HANDOVER.md                        # Complete hostel setup, architecture & troubleshooting
├── requirements.txt
├── upload_reel.py                     # Drive/Sheets -> Buffer GraphQL (with AI Label) -> IG Reels
├── build_dashboard.py                 # Generates read-only docs/index.html (Next 3 + Posted History)
├── test_buffer_connection.py          # 1-click Buffer API & channel checker
├── docs/
│   └── index.html                     # Live read-only GitHub Pages dashboard
└── .github/
    └── workflows/
        ├── post_reels.yml             # 5x/day Reels uploader + auto-refreshes dashboard
        ├── update_dashboard.yml       # Auto-refreshes dashboard every 4 hours
        ├── test_buffer.yml            # Manual 1-click Buffer connection test
        └── keepalive.yml              # Prevents 60-day GitHub cron pause
```
