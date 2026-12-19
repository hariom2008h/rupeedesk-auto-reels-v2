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

        ig_channels = []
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
                    ig_channels.append(ch)

        if not ig_channels:
            return False, "Buffer API OK, but no Instagram channel is connected on buffer.com."
        problems = []
        for ch in ig_channels:
            if ch.get("isDisconnected"):
                problems.append(f"'{ch.get('name')}' is DISCONNECTED (reconnect on buffer.com)")
            elif ch.get("isLocked"):
                problems.append(f"'{ch.get('name')}' is LOCKED in Buffer")
            elif str(ch.get("type", "")).lower() == "profile":
                problems.append(f"'{ch.get('name')}' is a Personal Profile (switch to Business/Creator)")
        if problems:
            return False, "Instagram channel problem: " + "; ".join(problems)
        names = ", ".join(str(ch.get("name")) for ch in ig_channels)
        return True, f"ACTIVE — Connected to {len(ig_channels)} Instagram channel(s): {names}"
    except Exception as err:
        return False, f"Buffer API check failed: {err}"


def check_google_and_fetch_reels():
    """Returns (ok, message, items). items = every non-empty Reels_Log row (any status)."""
    raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw_json:
        return False, "GOOGLE_SERVICE_ACCOUNT_JSON secret is missing.", []
    try:
        creds_info = json.loads(raw_json)
    except Exception:
        return False, "GOOGLE_SERVICE_ACCOUNT_JSON is invalid JSON (check curly brackets { ... }).", []

    try:
        creds = Credentials.from_service_account_info(creds_info, scopes=SCOPES)
        drive = build("drive", "v3", credentials=creds, cache_discovery=False)
        gc = gspread.authorize(creds)

        queue_folder = find_drive_item(
            drive, "Auto_Reels_Queue", mime_type="application/vnd.google-apps.folder"
        )
        if not queue_folder:
            return False, "Google JSON valid, but 'Auto_Reels_Queue' folder not found or not shared with service account.", []

        sheet_file = find_drive_item(
            drive,
            "Reels_Topic_Tracker",
            mime_type="application/vnd.google-apps.spreadsheet",
            parent_id=queue_folder["id"],
        )
        if not sheet_file:
            return False, "'Reels_Topic_Tracker' Google Sheet not found inside Auto_Reels_Queue.", []

        ws = gc.open_by_key(sheet_file["id"]).worksheet("Reels_Log")
        rows = ws.get_all_values()
        return True, "ACTIVE — Google Drive & Reels_Topic_Tracker synced", rows_to_items(rows)
    except Exception as err:
        return False, f"Google Drive/Sheets error: {err}", []


def rows_to_items(rows):
    """Sheet rows -> list of dicts (row = real sheet row number, status upper-cased)."""
    items = []
    if len(rows) < 2:
        return items
    cols = resolve_columns(rows[0])
    for row_no, row in enumerate(rows[1:], start=2):
        item = {
            "row": row_no,
            "date": cell(row, cols["date"]),
            "slot": cell(row, cols["slot"]),
            "category": cell(row, cols["category"]),
            "title": cell(row, cols["title"]),
            "filename": cell(row, cols["filename"]),
            "drive": cell(row, cols["drive"]),
            "caption": cell(row, cols["caption"]),
            "hashtags": cell(row, cols["hashtags"]),
            "status": cell(row, cols["status"]).upper(),
        }
        if item["status"] or item["title"] or item["filename"]:
            items.append(item)
    return items


def count_attention(items):
    return sum(
        1 for it in items if it["status"] == "FAILED" or it["status"].startswith("TIMEOUT")
    )


def data_json_for_html(items):
    """JSON safe to embed inside <script type="application/json"> (no '<' can close the tag)."""
    return (
        json.dumps(items, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta name="color-scheme" content="dark" />
  <title>Auto-Reels Monitor &mdash; @RupeeDesk &amp; @itihaasdesk</title>
  <link rel="stylesheet" href="style.css" />
</head>
<body>
  <div class="wrap">
    <header class="top">
      <h1>Auto-Reels Monitor</h1>
      <span class="updated">Snapshot: __UPDATED__ IST</span>
    </header>

    <section class="health-banner __BANNER_CLS__">
      <div class="banner-title">__BANNER_TITLE__</div>
      <p class="banner-sub">__BANNER_SUB__</p>
    </section>

    <section class="health-grid">
      <div class="health-card">
        <div class="hc-top"><span class="hc-name">Google Drive &amp; Sheet</span><span class="__G_PILL__">__G_LABEL__</span></div>
        <div class="hc-msg">__G_MSG__</div>
      </div>
      <div class="health-card">
        <div class="hc-top"><span class="hc-name">Buffer API &amp; Instagram</span><span class="__B_PILL__">__B_LABEL__</span></div>
        <div class="hc-msg">__B_MSG__</div>
      </div>
    </section>

    <div class="live-line" id="live-status">Showing snapshot from __UPDATED__ IST (loading live sheet&hellip;)</div>

    <noscript><div class="noscript">This dashboard needs JavaScript to show the Reels list.</div></noscript>

    <nav class="tabs" id="page-tabs" role="tablist" aria-label="Instagram page"></nav>
    <section class="kpis" id="kpis" aria-label="Summary"></section>

    <section class="toolbar">
      <div class="toolbar-row">
        <input class="search" id="search" type="search" placeholder="Search topic, caption, date, slot, file&hellip;" aria-label="Search Reels" autocomplete="off" />
        <select class="month" id="month" aria-label="Filter by month"><option value="">All dates</option></select>
      </div>
      <div class="chips" id="chips" aria-label="Status filter"></div>
    </section>
    <button type="button" class="attn" id="attn" hidden></button>

    <main id="list" aria-live="polite"></main>

    <footer>Read-only view &bull; no credentials or edit controls &bull; list refreshes from the public Google Sheet every 2 min; health checks are written by GitHub Actions.</footer>
  </div>

  <div class="modal" id="modal" hidden role="dialog" aria-modal="true" aria-label="Reel preview">
    <div class="modal-box">
      <div class="modal-bar">
        <span class="modal-title" id="modal-title"></span>
        <span><a class="btn" id="modal-open" href="#" target="_blank" rel="noopener">Open in Drive</a>
        <button type="button" class="btn" id="modal-close">Close</button></span>
      </div>
      <div class="modal-frame" id="modal-frame"></div>
    </div>
  </div>

  <script id="reel-data" type="application/json">__DATA__</script>
  <script src="app.js"></script>
</body>
</html>
"""


def render_html(google_ok, google_msg, buffer_ok, buffer_msg, last_upload_status, items, updated_ist):
    attention = count_attention(items)
    upload_ok = (last_upload_status != "failure")
    all_ok = google_ok and buffer_ok and upload_ok and attention == 0

    if all_ok:
        banner_cls = "banner-ok"
        banner_title = "ALL WORKING &bull; ACTIVE"
        banner_sub = "Google Drive, Buffer API and the Instagram connections are healthy."
    else:
        banner_cls = "banner-err"
        banner_title = "ERROR DETECTED &bull; ATTENTION NEEDED"
        reasons = []
        if not google_ok:
            reasons.append(f"Google: {google_msg}")
        if not buffer_ok:
            reasons.append(f"Buffer: {buffer_msg}")
        if not upload_ok:
            reasons.append("Last scheduled Reel upload job failed - check GitHub Actions logs.")
        if attention:
            reasons.append(f"{attention} Reel(s) marked TIMEOUT/FAILED in Reels_Log - check the sheet.")
        banner_sub = " | ".join(reasons)

    # banner_title is trusted markup; every dynamic value below is escaped.
    values = {
        "__UPDATED__": html.escape(updated_ist),
        "__BANNER_CLS__": banner_cls,
        "__BANNER_TITLE__": banner_title,
        "__BANNER_SUB__": html.escape(banner_sub),
        "__G_PILL__": "pill-ok" if google_ok else "pill-err",
        "__G_LABEL__": "WORKING" if google_ok else "ERROR",
        "__G_MSG__": html.escape(google_msg),
        "__B_PILL__": "pill-ok" if buffer_ok else "pill-err",
        "__B_LABEL__": "WORKING" if buffer_ok else "ERROR",
        "__B_MSG__": html.escape(buffer_msg),
    }
    page = PAGE_TEMPLATE
    for key, val in values.items():
        page = page.replace(key, val)
    # The data JSON goes in last so Reel text can never be mistaken for a placeholder.
    return page.replace("__DATA__", data_json_for_html(items))


def main():
    google_ok, google_msg, items = check_google_and_fetch_reels()
    buffer_ok, buffer_msg = check_buffer_health()
    last_upload_status = os.environ.get("UPLOAD_STEP_OUTCOME", "success").strip().lower()

    now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p")
    os.makedirs(os.path.dirname(OUTPUT_HTML), exist_ok=True)
    with open(OUTPUT_HTML, "w", encoding="utf-8") as f:
        f.write(render_html(google_ok, google_msg, buffer_ok, buffer_msg, last_upload_status, items, now_ist))

    ready = sum(1 for it in items if it["status"] == "READY")
    posted = sum(1 for it in items if it["status"] == "POSTED")
    print(f"Google Health: {google_ok} ({google_msg})")
    print(f"Buffer Health: {buffer_ok} ({buffer_msg})")
    print(f"Dashboard updated -> {OUTPUT_HTML} (rows: {len(items)}, READY: {ready}, POSTED: {posted})")


if __name__ == "__main__":
    main()
