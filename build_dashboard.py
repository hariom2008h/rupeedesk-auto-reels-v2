import html
import json
import os
import re
from datetime import datetime, timezone, timedelta
import gspread
import requests
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]

BUFFER_API_URL = "https://api.buffer.com"
IST = timezone(timedelta(hours=5, minutes=30))
OUTPUT_HTML = os.path.join("docs", "index.html")


def escape_drive_q(value):
    return value.replace("\\", "\\\\").replace("'", "\\'")


def find_drive_item(drive, name, mime_type=None, parent_id=None):
    parts = [f"name = '{escape_drive_q(name)}'", "trashed = false"]
    if mime_type:
        parts.append(f"mimeType = '{mime_type}'")
    if parent_id:
        parts.append(f"'{parent_id}' in parents")
    res = drive.files().list(
        q=" and ".join(parts),
        fields="files(id, name)",
        pageSize=5,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    files = res.get("files", [])
    return files[0] if files else None


def resolve_columns(header_row):
    defaults = {
        "date": 0,
        "slot": 1,
        "category": 2,
        "title": 3,
        "source": 4,
        "filename": 5,
        "drive": 6,
        "caption": 7,
        "hashtags": 8,
        "status": 9,
    }
    if not header_row:
        return defaults
    norm = [h.strip().lower() for h in header_row]
    aliases_map = {
        "date": ("date",),
        "slot": ("slot",),
        "category": ("category",),
        "title": ("topic heading", "title", "topic"),
        "source": ("primary source", "source"),
        "filename": ("video filename", "filename", "file name"),
        "drive": ("drive link", "video link", "url"),
        "caption": ("instagram caption", "caption"),
        "hashtags": ("hashtags", "tags"),
        "status": ("status",),
    }
    resolved = dict(defaults)
    for key, aliases in aliases_map.items():
        for idx, col in enumerate(norm):
            if col in aliases:
                resolved[key] = idx
                break
    return resolved


def cell(row, idx):
    return row[idx].strip() if idx < len(row) and row[idx] else ""


def check_buffer_health():
    api_key = os.environ.get("BUFFER_API_KEY", "").strip()
    if not api_key:
        return False, "BUFFER_API_KEY secret is missing in GitHub Secrets."
    try:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        r1 = requests.post(
            BUFFER_API_URL,
            headers=headers,
            json={"query": "{ account { organizations { id name } } }"},
            timeout=25,
        )
        if r1.status_code == 401:
            return False, "Buffer API Key rejected (401 Unauthorized). Check BUFFER_API_KEY."
        r1.raise_for_status()
        d1 = r1.json()
        if "errors" in d1:
            return False, f"Buffer API Error: {d1['errors'][0].get('message', 'Unknown error')}"

        orgs = d1.get("data", {}).get("account", {}).get("organizations", [])
        if not orgs:
            return False, "No Buffer organization found for this API key."

        ig_found = None
        for org in orgs:
            r2 = requests.post(
                BUFFER_API_URL,
                headers=headers,
                json={
                    "query": """
                    query GetChannels($orgId: OrganizationId!) {
                      channels(input: { organizationId: $orgId }) {
                        id name service type isDisconnected isLocked
                      }
                    }
                    """,
                    "variables": {"orgId": org["id"]},
                },
                timeout=25,
            )
            r2.raise_for_status()
            d2 = r2.json()
            for ch in d2.get("data", {}).get("channels", []):
                if str(ch.get("service", "")).lower() == "instagram":
                    ig_found = ch
                    break
            if ig_found:
                break

        if not ig_found:
            return False, "Buffer API OK, but no Instagram channel is connected on buffer.com."
        if ig_found.get("isDisconnected"):
            return False, f"Instagram channel '{ig_found.get('name')}' is DISCONNECTED in Buffer. Reconnect on buffer.com."
        if ig_found.get("isLocked"):
            return False, f"Instagram channel '{ig_found.get('name')}' is LOCKED in Buffer."
        if str(ig_found.get("type", "")).lower() == "profile":
            return False, "Connected Instagram is a Personal Profile. Switch to Business/Creator account."

        return True, f"ACTIVE — Connected to Instagram ({ig_found.get('name')})"
    except Exception as err:
        return False, f"Buffer API check failed: {err}"


def check_google_and_fetch_reels():
    raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw_json:
        return False, "GOOGLE_SERVICE_ACCOUNT_JSON secret is missing.", [], [], {}
    try:
        creds_info = json.loads(raw_json)
    except Exception:
        return False, "GOOGLE_SERVICE_ACCOUNT_JSON is invalid JSON (check curly brackets { ... }).", [], [], {}

    try:
        creds = Credentials.from_service_account_info(creds_info, scopes=SCOPES)
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        gc = gspread.authorize(creds)

        queue_folder = find_drive_item(
            drive, "Auto_Reels_Queue", mime_type="application/vnd.google-apps.folder"
        )
        if not queue_folder:
            return False, "Google JSON valid, but 'Auto_Reels_Queue' folder not found or not shared with service account.", [], [], {}

        sheet_file = find_drive_item(
            drive,
            "Reels_Topic_Tracker",
            mime_type="application/vnd.google-apps.spreadsheet",
            parent_id=queue_folder["id"],
        )
        if not sheet_file:
            return False, "'Reels_Topic_Tracker' Google Sheet not found inside Auto_Reels_Queue.", [], [], {}

        ws = gc.open_by_key(sheet_file["id"]).worksheet("Reels_Log")
        rows = ws.get_all_values()

        upcoming = []
        posted = []
        demo = []
        attention = 0
        if len(rows) >= 2:
            cols = resolve_columns(rows[0])
            for row in rows[1:]:
                status = cell(row, cols["status"]).upper()
                item = {
                    "date": cell(row, cols["date"]),
                    "slot": cell(row, cols["slot"]),
                    "category": cell(row, cols["category"]),
                    "title": cell(row, cols["title"]),
                    "filename": cell(row, cols["filename"]),
                    "drive": cell(row, cols["drive"]),
                    "caption": cell(row, cols["caption"]),
                    "hashtags": cell(row, cols["hashtags"]),
                    "status": status,
                }
                if status == "READY":
                    upcoming.append(item)
                elif status == "POSTED":
                    posted.append(item)
                elif status == "DEMO":
                    demo.append(item)
                elif status.startswith("TIMEOUT") or status == "FAILED":
                    attention += 1

        return (
            True,
            "ACTIVE — Google Drive & Reels_Topic_Tracker synced",
            upcoming,
            posted,
            {"demo": demo, "attention": attention},
        )
    except Exception as err:
        return False, f"Google Drive/Sheets error: {err}", [], [], {}


def render_card(item, badge_text, badge_class, order_label=""):
    title = html.escape(item["title"] or item["filename"] or "Untitled Reel")
    date_str = html.escape(item["date"] or "-")
    slot = html.escape(item["slot"] or "-")
    category = html.escape(item["category"] or "General")
    filename = html.escape(item["filename"] or "-")
    caption = html.escape(item["caption"] or "No caption provided.")
    hashtags = html.escape(item["hashtags"] or "")
    preview = ""
    m = re.search(r"/d/([A-Za-z0-9_-]+)", item.get("drive", "")) or re.search(r"[?&]id=([A-Za-z0-9_-]+)", item.get("drive", ""))
    if m:
        fid = m.group(1)
        if order_label:
            preview = (
                "<div class='video-box'><iframe src='https://drive.google.com/file/d/" + fid +
                "/preview' loading='lazy' allow='autoplay; fullscreen' allowfullscreen></iframe></div>"
            )
        else:
            preview = "<button type='button' class='play-btn' data-id='" + fid + "'>&#9654; Preview video</button>"
        preview += (
            "<a class='open-link' href='https://drive.google.com/file/d/" + fid +
            "/view' target='_blank' rel='noopener'>Open video in Drive</a>"
        )
    prefix = f"<span class='order-pill'>{html.escape(order_label)}</span>" if order_label else ""

    return f"""
    <article class="card">
      <div class="card-top">
        <div class="meta-row">
          {prefix}
          <span class="chip">{date_str}</span>
          <span class="chip">{slot}</span>
          <span class="chip chip-cat">{category}</span>
        </div>
        <span class="badge {badge_class}">{html.escape(badge_text)}</span>
      </div>
      <h3 class="card-title">{title}</h3>
      <div class="file-line">File: <code>{filename}</code></div>
      {preview}
      <details class="cap-box" {"open" if order_label else ""}>
        <summary>Caption &amp; Hashtags</summary>
        <p class="caption-text">{caption}</p>
        {"<p class='hashtags'>" + hashtags + "</p>" if hashtags else ""}
      </details>
    </article>
    """


def render_html(google_ok, google_msg, buffer_ok, buffer_msg, last_upload_status, upcoming_all, posted_all, updated_ist, demo_all=None, attention=0):
    demo_all = demo_all or []
    upload_ok = (last_upload_status != "failure")
    all_ok = google_ok and buffer_ok and upload_ok and attention == 0

    if all_ok:
        banner_cls = "banner-ok"
        banner_title = "ALL WORKING &bull; ACTIVE"
        banner_sub = "Google Drive JSON, Buffer API, and Instagram connection are healthy."
    else:
        banner_cls = "banner-err"
        banner_title = "ERROR DETECTED &bull; ATTENTION NEEDED"
        reasons = []
        if not google_ok:
            reasons.append(f"Google: {google_msg}")
        if not buffer_ok:
            reasons.append(f"Buffer: {buffer_msg}")
        if not upload_ok:
            reasons.append("Last scheduled Reel upload job failed — check GitHub Actions logs.")
        if attention:
            reasons.append(f"{attention} Reel(s) marked TIMEOUT/FAILED in Reels_Log — check the sheet.")
        banner_sub = " | ".join(reasons)

    g_pill_cls = "pill-ok" if google_ok else "pill-err"
    b_pill_cls = "pill-ok" if buffer_ok else "pill-err"
    g_label = "WORKING" if google_ok else "ERROR"
    b_label = "WORKING" if buffer_ok else "ERROR"

    up_next = upcoming_all[:3]
    recent_posted = list(reversed(posted_all))[:25]

    if up_next:
        upcoming_html = "\n".join(
            render_card(item, "UPCOMING", "badge-amber", f"NEXT #{i}")
            for i, item in enumerate(up_next, start=1)
        )
    else:
        upcoming_html = "<div class='empty'>No READY Reels in queue right now.</div>"

    if recent_posted:
        posted_html = "\n".join(
            render_card(item, "POSTED", "badge-green")
            for item in recent_posted
        )
    else:
        posted_html = "<div class='empty'>No Reels uploaded yet.</div>"

    if demo_all:
        demo_html = "\n".join(render_card(item, "DEMO", "badge-grey") for item in demo_all[:10])
    else:
        demo_html = "<div class='empty'>No DEMO rows.</div>"

    extra_note = ""
    if len(upcoming_all) > 3:
        extra_note = f"<p class='sub-note'>Showing next 3 of {len(upcoming_all)} READY Reels in queue.</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>RupeeDesk — Live Auto-Reels Monitor</title>
  <style>
    :root {{
      --bg: #0a111d;
      --surface: #111c2e;
      --border: #223049;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --amber: #f59e0b;
      --amber-bg: rgba(245, 158, 11, 0.14);
      --green: #10b981;
      --green-bg: rgba(16, 185, 129, 0.14);
      --red: #f43f5e;
      --red-bg: rgba(244, 63, 94, 0.16);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      padding: 20px 14px 48px;
    }}
    .wrap {{ max-width: 780px; margin: 0 auto; }}
    header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
      margin-bottom: 18px;
    }}
    h1 {{ margin: 0; font-size: 22px; letter-spacing: -0.02em; }}
    .brand-accent {{ color: var(--amber); }}
    .ro-pill {{
      font-size: 12px;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 999px;
      background: #1e293b;
      color: #cbd5e1;
      border: 1px solid #334155;
    }}
    .sync-line {{ width: 100%; font-size: 13px; color: var(--muted); margin-top: 4px; }}
    .health-banner {{
      border-radius: 12px;
      padding: 16px 18px;
      margin-bottom: 16px;
      border: 1px solid;
    }}
    .banner-ok {{
      background: rgba(16, 185, 129, 0.12);
      border-color: rgba(16, 185, 129, 0.45);
    }}
    .banner-err {{
      background: rgba(244, 63, 94, 0.14);
      border-color: rgba(244, 63, 94, 0.55);
    }}
    .banner-title {{
      font-size: 16px;
      font-weight: 800;
      letter-spacing: 0.04em;
      margin: 0 0 4px;
    }}
    .banner-ok .banner-title {{ color: #34d399; }}
    .banner-err .banner-title {{ color: #fb7185; }}
    .banner-sub {{ margin: 0; font-size: 13px; color: #e2e8f0; }}
    .health-grid {{
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 10px;
      margin-bottom: 18px;
    }}
    @media (max-width: 560px) {{
      .health-grid {{ grid-template-columns: 1fr; }}
    }}
    @media (min-width: 700px) {{
      .stats {{ grid-template-columns: repeat(4, 1fr); }}
    }}
    .health-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
    }}
    .hc-top {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }}
    .hc-name {{ font-size: 13px; font-weight: 700; color: #cbd5e1; }}
    .pill-ok {{ font-size: 11px; font-weight: 800; padding: 2px 8px; border-radius: 6px; background: var(--green-bg); color: var(--green); }}
    .pill-err {{ font-size: 11px; font-weight: 800; padding: 2px 8px; border-radius: 6px; background: var(--red-bg); color: var(--red); }}
    .hc-msg {{ font-size: 12px; color: var(--muted); word-break: break-word; }}
    .stats {{
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 10px;
      margin-bottom: 24px;
    }}
    .stat {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px;
    }}
    .stat-label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
    .stat-val {{ font-size: 26px; font-weight: 800; margin-top: 4px; }}
    .val-amber {{ color: var(--amber); }}
    .val-green {{ color: var(--green); }}
    .val-grey {{ color: #cbd5e1; }}
    .video-box {{ max-width: 240px; aspect-ratio: 9 / 16; margin: 0 0 10px; border-radius: 10px; overflow: hidden; background: #000; }}
    .video-box iframe {{ width: 100%; height: 100%; border: 0; }}
    .play-btn {{ display: block; margin: 0 0 10px; padding: 8px 14px; font-size: 13px; font-weight: 700; color: #e2e8f0; background: #1a2740; border: 1px solid #334155; border-radius: 8px; cursor: pointer; }}
    .h-count {{ display: inline-block; margin-left: 6px; padding: 1px 8px; border-radius: 999px; font-size: 12px; background: #1a2740; color: #cbd5e1; }}
    .open-link {{ display: inline-block; font-size: 12px; color: #60a5fa; margin: 0 0 10px; }}
    .live-line {{ font-size: 12px; color: var(--muted); margin: -6px 0 12px; }}
    .live-line.live-ok {{ color: #34d399; }}
    .badge-grey {{ background: rgba(148, 163, 184, 0.14); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.35); }}
    h2 {{
      font-size: 16px;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: #cbd5e1;
      margin: 26px 0 12px;
    }}
    .sub-note {{ margin: -6px 0 12px; font-size: 13px; color: var(--muted); }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      margin-bottom: 12px;
    }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 10px;
    }}
    .meta-row {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
    .order-pill {{
      background: var(--amber);
      color: #0a111d;
      font-size: 11px;
      font-weight: 800;
      padding: 3px 8px;
      border-radius: 6px;
    }}
    .chip {{ font-size: 12px; color: #cbd5e1; background: #1a2740; padding: 3px 8px; border-radius: 6px; }}
    .chip-cat {{ color: #93c5fd; }}
    .badge {{ font-size: 11px; font-weight: 800; padding: 4px 9px; border-radius: 6px; letter-spacing: 0.04em; }}
    .badge-amber {{ background: var(--amber-bg); color: var(--amber); border: 1px solid rgba(245, 158, 11, 0.35); }}
    .badge-green {{ background: var(--green-bg); color: var(--green); border: 1px solid rgba(16, 185, 129, 0.35); }}
    .card-title {{ margin: 0 0 6px; font-size: 17px; color: #ffffff; }}
    .file-line {{ font-size: 12px; color: var(--muted); margin-bottom: 10px; word-break: break-all; }}
    .file-line code {{ color: #cbd5e1; background: #0d1626; padding: 2px 6px; border-radius: 4px; }}
    .cap-box {{ background: #0c1524; border: 1px solid #1d2b44; border-radius: 8px; padding: 10px 12px; }}
    .cap-box summary {{ cursor: pointer; font-size: 13px; font-weight: 600; color: #cbd5e1; }}
    .caption-text {{ margin: 10px 0 0; font-size: 14px; color: #e2e8f0; white-space: pre-wrap; }}
    .hashtags {{ margin: 8px 0 0; font-size: 13px; color: #60a5fa; word-break: break-word; }}
    .empty {{ background: var(--surface); border: 1px dashed var(--border); border-radius: 12px; padding: 20px; color: var(--muted); text-align: center; font-size: 14px; }}
    footer {{ margin-top: 32px; text-align: center; font-size: 12px; color: var(--muted); }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1><span class="brand-accent">@RupeeDesk</span> Auto-Reels Monitor</h1>
        <div class="sync-line">Last checked: {html.escape(updated_ist)} (IST)</div>
      </div>
      <span class="ro-pill">READ-ONLY</span>
    </header>

    <section class="health-banner {banner_cls}">
      <div class="banner-title">{banner_title}</div>
      <p class="banner-sub">{html.escape(banner_sub)}</p>
    </section>

    <section class="health-grid">
      <div class="health-card">
        <div class="hc-top">
          <span class="hc-name">Google Drive &amp; Sheet JSON</span>
          <span class="{g_pill_cls}">{g_label}</span>
        </div>
        <div class="hc-msg">{html.escape(google_msg)}</div>
      </div>
      <div class="health-card">
        <div class="hc-top">
          <span class="hc-name">Buffer API &amp; Instagram</span>
          <span class="{b_pill_cls}">{b_label}</span>
        </div>
        <div class="hc-msg">{html.escape(buffer_msg)}</div>
      </div>
    </section>

    <div class="live-line" id="live-status">Queue data: showing snapshot from {html.escape(updated_ist)} IST (loading live sheet&hellip;)</div>

    <section class="stats">
      <div class="stat">
        <div class="stat-label">Up Next (Ready)</div>
        <div class="stat-val val-amber" id="stat-ready">{len(upcoming_all)}</div>
      </div>
      <div class="stat">
        <div class="stat-label">Total Posted</div>
        <div class="stat-val val-green" id="stat-posted">{len(posted_all)}</div>
      </div>
      <div class="stat">
        <div class="stat-label">Demo</div>
        <div class="stat-val val-grey" id="stat-demo">{len(demo_all)}</div>
      </div>
      <div class="stat">
        <div class="stat-label">System Status</div>
        <div class="stat-val" style="font-size:18px; padding-top:6px; color:{'#34d399' if all_ok else '#fb7185'};">{'ACTIVE' if all_ok else 'ERROR'}</div>
      </div>
    </section>

    <h2>Next Upcoming Reels (Queue) <span class="h-count" id="cnt-ready">{len(upcoming_all)}</span></h2>
    <div id="upcoming-note">{extra_note}</div>
    <div id="upcoming-list">{upcoming_html}</div>

    <h2>Already Uploaded Reels (History) <span class="h-count" id="cnt-posted">{len(posted_all)}</span></h2>
    <div id="posted-list">{posted_html}</div>

    <h2>Demo Reels <span class="h-count" id="cnt-demo">{len(demo_all)}</span></h2>
    <div id="demo-list">{demo_html}</div>

    <footer>Queue lists load live from a read-only Google Sheet in your browser; health checks are refreshed by GitHub Actions &bull; Read-only view (zero credentials or edit controls).</footer>
  </div>
  <script src="live.js"></script>
</body>
</html>
"""


def main():
    google_ok, google_msg, upcoming, posted, extra = check_google_and_fetch_reels()
    buffer_ok, buffer_msg = check_buffer_health()
    last_upload_status = os.environ.get("UPLOAD_STEP_OUTCOME", "success").strip().lower()

    now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p")
    os.makedirs(os.path.dirname(OUTPUT_HTML), exist_ok=True)
    with open(OUTPUT_HTML, "w", encoding="utf-8") as f:
        f.write(
            render_html(
                google_ok,
                google_msg,
                buffer_ok,
                buffer_msg,
                last_upload_status,
                upcoming,
                posted,
                now_ist,
                extra.get("demo", []),
                extra.get("attention", 0),
            )
        )

    print(f"Google Health: {google_ok} ({google_msg})")
    print(f"Buffer Health: {buffer_ok} ({buffer_msg})")
    print(f"Dashboard updated -> {OUTPUT_HTML} (Upcoming: {len(upcoming)}, Posted: {len(posted)})")


if __name__ == "__main__":
    main()
