import json
import os
import re
import time
import gspread
import requests
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
]

BUFFER_API_URL = "https://api.buffer.com"
MAX_CAPTION_LEN = 2150


def request_with_retry(method, url, retries=3, backoff=5, **kwargs):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.request(method, url, **kwargs)
            return resp
        except requests.RequestException as err:
            last_err = err
            print(f"Network error on attempt {attempt}/{retries}: {err}")
            if attempt < retries:
                time.sleep(backoff * attempt)
    raise RuntimeError(f"HTTP request failed after {retries} retries: {last_err}")


def buffer_graphql(api_key, query, variables=None, timeout=60):
    payload = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    resp = request_with_retry(
        "POST",
        BUFFER_API_URL,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        json=payload,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    if "errors" in data:
        raise RuntimeError(f"Buffer GraphQL error: {data['errors']}")
    return data["data"]


def resolve_instagram_channel_id(api_key):
    env_channel_id = os.environ.get("BUFFER_IG_CHANNEL_ID", "").strip()
    if env_channel_id:
        print(f"Using BUFFER_IG_CHANNEL_ID from GitHub Secret: {env_channel_id}")
        return env_channel_id

    org_data = buffer_graphql(
        api_key,
        """
        query GetOrganizations {
          account {
            organizations {
              id
              name
            }
          }
        }
        """,
    )
    orgs = org_data.get("account", {}).get("organizations", [])
    if not orgs:
        raise RuntimeError("No Buffer organizations found for this API key.")

    for org in orgs:
        ch_data = buffer_graphql(
            api_key,
            """
            query GetChannels($orgId: OrganizationId!) {
              channels(input: { organizationId: $orgId }) {
                id
                name
                service
                type
                isDisconnected
                isLocked
              }
            }
            """,
            {"orgId": org["id"]},
        )
        for ch in ch_data.get("channels", []):
            if str(ch.get("service", "")).lower() == "instagram":
                if ch.get("isDisconnected"):
                    raise RuntimeError(
                        f"Instagram channel '{ch.get('name')}' is disconnected in Buffer. Please reconnect it on buffer.com."
                    )
                if ch.get("isLocked"):
                    raise RuntimeError(
                        f"Instagram channel '{ch.get('name')}' is locked in Buffer."
                    )
                if str(ch.get("type", "")).lower() == "profile":
                    raise RuntimeError(
                        "Connected Instagram account is a Personal Profile. Switch it to a Business or Creator account in Instagram Settings for automatic Reels publishing."
                    )
                print(
                    f"Auto-discovered Buffer Instagram channel: {ch.get('name')} (ID: {ch['id']}, type: {ch.get('type')})"
                )
                return ch["id"]

    raise RuntimeError(
        "No connected Instagram Business/Creator channel found in Buffer. Connect Instagram on buffer.com first."
    )


def get_google_clients():
    raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw_json:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON secret is missing.")
    creds_info = json.loads(raw_json)
    creds = Credentials.from_service_account_info(creds_info, scopes=SCOPES)
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    gc = gspread.authorize(creds)
    return drive, gc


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
        fields="files(id, name, parents)",
        pageSize=5,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    files = res.get("files", [])
    return files[0] if files else None


def extract_file_id(drive_link, drive, filename, queue_folder_id):
    if drive_link:
        m = re.search(r"/d/([a-zA-Z0-9_-]+)", drive_link)
        if m:
            return m.group(1)
        m2 = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", drive_link)
        if m2:
            return m2.group(1)
    if filename:
        found = find_drive_item(drive, filename.strip(), parent_id=queue_folder_id)
        if found:
            return found["id"]
    return None


def resolve_column_indices(header_row):
    defaults = {
        "filename": 5,
        "drive_link": 6,
        "caption": 7,
        "hashtags": 8,
        "status": 9,
    }
    if not header_row:
        return defaults
    normalized = [h.strip().lower() for h in header_row]
    mapping = {
        "filename": ("video filename", "filename", "file name"),
        "drive_link": ("drive link", "video link", "url"),
        "caption": ("instagram caption", "caption"),
        "hashtags": ("hashtags", "tags"),
        "status": ("status",),
    }
    resolved = dict(defaults)
    for key, aliases in mapping.items():
        for idx, col_name in enumerate(normalized):
            if col_name in aliases:
                resolved[key] = idx
                break
    return resolved


def get_cell(row, idx):
    return row[idx].strip() if idx < len(row) and row[idx] else ""


def verify_direct_video_url(file_id):
    candidates = [
        f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t",
        f"https://drive.google.com/uc?export=download&id={file_id}",
    ]
    for url in candidates:
        try:
            resp = request_with_retry(
                "GET", url, stream=True, allow_redirects=True, timeout=30
            )
            ctype = resp.headers.get("Content-Type", "").lower()
            resp.close()
            if resp.status_code == 200 and "text/html" not in ctype:
                print(f"Verified direct video URL (Content-Type: {ctype})")
                return url
            print(f"Candidate URL returned status={resp.status_code}, type={ctype}")
        except Exception as err:
            print(f"Candidate URL check error: {err}")
    return candidates[0]


def build_caption(caption_text, hashtags):
    parts = [p for p in (caption_text.strip(), hashtags.strip()) if p]
    full = "\n\n".join(parts)
    if len(full) > MAX_CAPTION_LEN:
        full = full[: MAX_CAPTION_LEN - 3].rstrip() + "..."
    return full


def publish_reel_via_buffer(api_key, channel_id, video_url, caption):
    create_mutation = """
    mutation CreateInstagramReel($input: CreatePostInput!) {
      createPost(input: $input) {
        ... on PostActionSuccess {
          post {
            id
            status
            dueAt
          }
        }
        ... on MutationError {
          message
        }
      }
    }
    """
    post_input = {
        "channelId": channel_id,
        "text": caption,
        "schedulingType": "automatic",
        "mode": "shareNow",
        "assets": [
            {
                "video": {
                    "url": video_url,
                }
            }
        ],
        "metadata": {
            "instagram": {
                "type": "reel",
                "shouldShareToFeed": True,
                "isAiGenerated": True,
            }
        },
    }

    data = buffer_graphql(api_key, create_mutation, {"input": post_input}, timeout=60)
    result = data.get("createPost", {})
    if "message" in result:
        raise RuntimeError(f"Buffer createPost failed: {result['message']}")

    post = result.get("post")
    if not post or not post.get("id"):
        raise RuntimeError(f"Unexpected Buffer createPost response: {result}")

    post_id = post["id"]
    print(f"Buffer post created (ID: {post_id}, initial status: {post.get('status')}). Polling publish status...")

    poll_query = """
    query GetPostStatus($id: PostId!) {
      post(input: { id: $id }) {
        id
        status
        sentAt
        externalLink
        error {
          message
        }
      }
    }
    """
    for attempt in range(1, 37):
        time.sleep(10)
        try:
            poll_data = buffer_graphql(api_key, poll_query, {"id": post_id}, timeout=30)
            pinfo = poll_data.get("post") or {}
            status = str(pinfo.get("status", "")).lower()
            print(f"Poll {attempt}/36 -> status={status}")
            if status == "sent":
                print(
                    f"Reel published live via Buffer! Link: {pinfo.get('externalLink') or 'check Instagram'}"
                )
                return post_id, True
            if status == "error":
                err_msg = (pinfo.get("error") or {}).get("message", "Unknown Buffer publish error")
                raise RuntimeError(f"Buffer publishing failed: {err_msg}")
        except RuntimeError:
            raise
        except Exception as err:
            print(f"Poll {attempt}/36 warning: {err}")

    print(
        "Warning: Buffer is still processing the Reel after 6 minutes. "
        "Leaving Drive link readable temporarily so Buffer can finish publishing."
    )
    return post_id, False


def main():
    api_key = os.environ.get("BUFFER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("BUFFER_API_KEY secret is missing.")

    channel_id = resolve_instagram_channel_id(api_key)
    drive, gc = get_google_clients()

    queue_folder = find_drive_item(
        drive, "Auto_Reels_Queue", mime_type="application/vnd.google-apps.folder"
    )
    if not queue_folder:
        raise RuntimeError("Auto_Reels_Queue folder not found. Verify Drive sharing.")

    posted_folder = find_drive_item(
        drive,
        "Posted",
        mime_type="application/vnd.google-apps.folder",
        parent_id=queue_folder["id"],
    )

    sheet_file = find_drive_item(
        drive,
        "Reels_Topic_Tracker",
        mime_type="application/vnd.google-apps.spreadsheet",
        parent_id=queue_folder["id"],
    )
    if not sheet_file:
        raise RuntimeError("Reels_Topic_Tracker spreadsheet not found.")

    ws = gc.open_by_key(sheet_file["id"]).worksheet("Reels_Log")
    rows = ws.get_all_values()
    if len(rows) < 2:
        print("Reels_Log has no data rows yet. Exiting cleanly.")
        return

    cols = resolve_column_indices(rows[0])
    target_row_idx = None
    target_row = None

    for idx, row in enumerate(rows[1:], start=2):
        status = get_cell(row, cols["status"]).upper()
        if status == "READY":
            target_row_idx = idx
            target_row = row
            break

    if not target_row:
        print("No READY reel found in Reels_Topic_Tracker. Exiting cleanly.")
        return

    filename = get_cell(target_row, cols["filename"])
    drive_link = get_cell(target_row, cols["drive_link"])
    caption_text = get_cell(target_row, cols["caption"])
    hashtags = get_cell(target_row, cols["hashtags"])
    full_caption = build_caption(caption_text, hashtags)

    file_id = extract_file_id(drive_link, drive, filename, queue_folder["id"])
    if not file_id:
        raise RuntimeError(
            f"Could not find MP4 file for row {target_row_idx} (filename='{filename}')."
        )

    perm = drive.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
        fields="id",
    ).execute()
    perm_id = perm["id"]

    published_confirmed = False
    try:
        direct_url = verify_direct_video_url(file_id)
        _, published_confirmed = publish_reel_via_buffer(
            api_key, channel_id, direct_url, full_caption
        )
    finally:
        if published_confirmed:
            try:
                drive.permissions().delete(fileId=file_id, permissionId=perm_id).execute()
                print("Temporary public Drive permission removed.")
            except Exception as err:
                print(f"Warning: could not remove temporary permission: {err}")

    ws.update_cell(target_row_idx, cols["status"] + 1, "POSTED")
    print(f"Row {target_row_idx} marked as POSTED in Reels_Topic_Tracker.")

    if posted_folder:
        try:
            meta = drive.files().get(fileId=file_id, fields="parents").execute()
            prev_parents = ",".join(meta.get("parents", []))
            drive.files().update(
                fileId=file_id,
                addParents=posted_folder["id"],
                removeParents=prev_parents,
                fields="id, parents",
            ).execute()
            print("Moved MP4 file into Posted subfolder.")
        except Exception as err:
            print(f"Warning: Reel is POSTED, but moving MP4 to Posted failed: {err}")


if __name__ == "__main__":
    main()
