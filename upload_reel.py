import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import gspread
import requests
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload, MediaIoBaseDownload

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
]

BUFFER_API_URL = "https://api.buffer.com"
MAX_CAPTION_LEN = 2150


class RowError(RuntimeError):
    """This specific row/file/media is bad (not a temporary or account-wide problem)."""


TRANSIENT_HINTS = (
    "outage", "retry", "try again", "temporar", "unavailable", "rate limit",
    "timed out", "timeout", "something went wrong", "internal error", "service error",
)


def looks_transient(message):
    """Buffer/Meta errors that say 'outage / retry later' are not the Reel's fault."""
    m = str(message or "").lower()
    return any(h in m for h in TRANSIENT_HINTS)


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


def buffer_graphql(api_key, query, variables=None, timeout=60, retries=3):
    payload = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    resp = request_with_retry(
        "POST",
        BUFFER_API_URL,
        retries=retries,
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


def resolve_instagram_channel_id(api_key, exclude_id=""):
    """Main Instagram channel. Never returns exclude_id (the PAGE2 channel)."""
    env_channel_id = os.environ.get("BUFFER_IG_CHANNEL_ID", "").strip()
    if env_channel_id and env_channel_id != exclude_id:
        print(f"Using BUFFER_IG_CHANNEL_ID from GitHub Secret: {env_channel_id}")
        return env_channel_id
    if env_channel_id and env_channel_id == exclude_id:
        print("Warning: BUFFER_IG_CHANNEL_ID equals BUFFER_CHANNEL_ID_PAGE2; ignoring it and auto-discovering the other channel.")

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
                if exclude_id and ch.get("id") == exclude_id:
                    continue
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


PAGE2_SLOT_MARKERS = ("slot2", "slot5")


class ChannelRouter:
    """Routes a Reel to a Buffer Instagram channel by video filename (case-insensitive).

    slot2 / slot5 -> BUFFER_CHANNEL_ID_PAGE2 (error if the secret is missing, never falls back)
    anything else -> the other Instagram channel (auto-discovered, never PAGE2)
    """

    def __init__(self, api_key):
        self.api_key = api_key
        self.page2_id = os.environ.get("BUFFER_CHANNEL_ID_PAGE2", "").strip()
        self._main_id = None

    def for_filename(self, filename):
        name = (filename or "").lower()
        if any(marker in name for marker in PAGE2_SLOT_MARKERS):
            if not self.page2_id:
                raise RuntimeError(
                    f"'{filename}' is a slot2/slot5 video but the GitHub secret BUFFER_CHANNEL_ID_PAGE2 "
                    "is missing or empty. Refusing to post it to the main channel. "
                    "Add BUFFER_CHANNEL_ID_PAGE2 in Settings -> Secrets and variables -> Actions."
                )
            print(f"Routing '{filename}' -> PAGE2 channel {self.page2_id}")
            return self.page2_id
        if self._main_id is None:
            self._main_id = resolve_instagram_channel_id(self.api_key, exclude_id=self.page2_id)
        print(f"Routing '{filename}' -> main channel {self._main_id}")
        return self._main_id


# --------------------------------------------------------------------------------------
# multipart_mp4_v1: big Reels arrive as 4 MB chunks + a user-owned placeholder .mp4
# --------------------------------------------------------------------------------------
# Producer upload order: <base>.mp4.partNN chunks -> placeholder <base>.mp4 (user-owned)
# -> <base>.mp4.manifest.json -> Sheet row (READY, Drive Link = placeholder).
# A service account has no storage quota, so it can never CREATE the big file; it OVERWRITES
# the user-owned placeholder in place (stored in the owner's quota) with the reassembled MP4.
MULTIPART_TYPE = "multipart_mp4_v1"
MANIFEST_SUFFIX = ".manifest.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class _HashingWriter:
    """File-like sink for MediaIoBaseDownload: writes to disk while hashing and counting."""

    def __init__(self, out, sha):
        self.out, self.sha, self.count = out, sha, 0

    def write(self, data):
        self.out.write(data)
        self.sha.update(data)
        self.count += len(data)


def find_multipart_manifest(drive, filename, folder_ids):
    """Return the Drive item of '<filename>.manifest.json' (not trashed) or None."""
    name = f"{filename}{MANIFEST_SUFFIX}"
    for folder_id in folder_ids:
        if not folder_id:
            continue
        found = find_drive_item(drive, name, parent_id=folder_id)
        if found:
            return found
    return None


def read_drive_bytes(drive, file_id):
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, drive.files().get_media(fileId=file_id, supportsAllDrives=True))
    done = False
    while not done:
        _, done = downloader.next_chunk(num_retries=3)
    return buf.getvalue()


def stream_drive_file(drive, file_id, writer):
    downloader = MediaIoBaseDownload(
        writer,
        drive.files().get_media(fileId=file_id, supportsAllDrives=True),
        chunksize=8 * 1024 * 1024,
    )
    done = False
    while not done:
        _, done = downloader.next_chunk(num_retries=3)


def parse_multipart_manifest(raw, filename):
    """Validate the manifest. Any problem means this row's upload is bad -> RowError."""
    try:
        m = json.loads(raw.decode("utf-8"))
    except Exception as err:
        raise RowError(f"[MULTIPART] ERROR: manifest for {filename} is not valid JSON ({err}).")
    if not isinstance(m, dict) or m.get("type") != MULTIPART_TYPE:
        raise RowError(f"[MULTIPART] ERROR: manifest for {filename} has type {m.get('type') if isinstance(m, dict) else None!r}, expected {MULTIPART_TYPE!r}.")
    try:
        total_parts = int(m["total_parts"])
        total_bytes = int(m["total_bytes"])
        parts = sorted(m["parts"], key=lambda p: int(p["index"]))
        indexes = [int(p["index"]) for p in parts]
        for p in parts:
            if not p.get("file_id"):
                raise KeyError("part without file_id")
    except Exception as err:
        raise RowError(f"[MULTIPART] ERROR: manifest for {filename} is incomplete or malformed ({err!r}).")
    if total_parts <= 0 or total_bytes <= 0:
        raise RowError(f"[MULTIPART] ERROR: manifest for {filename} has non-positive total_parts/total_bytes.")
    if len(parts) != total_parts or indexes != list(range(total_parts)):
        raise RowError(
            f"[MULTIPART] ERROR: manifest for {filename} lists parts {indexes} but total_parts={total_parts} "
            f"(expected indexes 0..{total_parts - 1})."
        )
    sha = str(m.get("sha256", "")).strip().lower()
    if not SHA256_RE.match(sha):
        raise RowError(f"[MULTIPART] ERROR: manifest for {filename} has an invalid sha256.")
    return {
        "filename": m.get("filename") or filename,
        "target_file_id": str(m.get("target_file_id") or "").strip(),
        "total_parts": total_parts,
        "total_bytes": total_bytes,
        "sha256": sha,
        "parts": parts,
    }


def prepare_multipart_mp4(drive, link_file_id, filename, queue_folder_id, row_idx):
    """Reassemble a multipart Reel into its placeholder file, if the row has a manifest.

    Returns None when there is no manifest (the normal single-file flow runs untouched).
    Otherwise returns {"file_id", "manifest_file_id", "manifest"} where file_id is the
    placeholder that now holds the full MP4. Raises RowError and changes nothing in Drive
    when the parts do not match the manifest (size or SHA-256).
    """
    parents = [queue_folder_id]
    try:
        meta = drive.files().get(fileId=link_file_id, fields="parents", supportsAllDrives=True).execute()
        parents += [p for p in meta.get("parents", []) if p not in parents]
    except HttpError:
        pass
    manifest_item = find_multipart_manifest(drive, filename, parents)
    if not manifest_item:
        return None

    print(f"[MULTIPART] Row {row_idx}: manifest found for {filename} (id {manifest_item['id']}).")
    manifest = parse_multipart_manifest(read_drive_bytes(drive, manifest_item["id"]), filename)
    target_id = manifest["target_file_id"] or link_file_id
    info = {"file_id": target_id, "manifest_file_id": manifest_item["id"], "manifest": manifest}

    target = drive.files().get(
        fileId=target_id, fields="size,capabilities(canEdit),owners(emailAddress)", supportsAllDrives=True
    ).execute()
    if int(target.get("size") or 0) == manifest["total_bytes"]:
        print("[MULTIPART] Target already reassembled, skipping reassembly")
        return info
    if not target.get("capabilities", {}).get("canEdit"):
        raise RowError(
            f"[MULTIPART] ERROR: the service account cannot edit target file {target_id}. "
            "Share the placeholder/folder with the service account as Editor."
        )

    sha = hashlib.sha256()
    fd, local_path = tempfile.mkstemp(prefix="multipart_", suffix=".mp4", dir="/tmp")
    os.close(fd)
    try:
        writer_count = 0
        with open(local_path, "wb") as out:
            writer = _HashingWriter(out, sha)
            for part in manifest["parts"]:
                before = writer.count
                stream_drive_file(drive, part["file_id"], writer)
                print(f"[MULTIPART] part {int(part['index']):02d} {part.get('name', '')}: {writer.count - before} bytes")
            writer_count = writer.count
        digest = sha.hexdigest()
        if writer_count != manifest["total_bytes"] or digest != manifest["sha256"]:
            raise RowError(
                f"[MULTIPART] ERROR: {filename} assembled {writer_count} bytes / sha256 {digest}, manifest says "
                f"{manifest['total_bytes']} bytes / sha256 {manifest['sha256']}. Drive, Buffer and the Sheet were NOT touched."
            )
        print(
            f"[MULTIPART] Reassembled {filename} ({manifest['total_parts']} parts, "
            f"{manifest['total_bytes']} bytes) — SHA-256 VERIFIED OK"
        )

        drive.files().update(
            fileId=target_id,
            media_body=MediaFileUpload(local_path, mimetype="video/mp4", resumable=True, chunksize=8 * 1024 * 1024),
            body={"mimeType": "video/mp4"},
            fields="id,size",
            supportsAllDrives=True,
        ).execute(num_retries=3)
        new_size = int(
            drive.files().get(fileId=target_id, fields="size", supportsAllDrives=True).execute().get("size") or 0
        )
        if new_size != manifest["total_bytes"]:
            raise RuntimeError(
                f"[MULTIPART] ERROR: after overwrite {target_id} is {new_size} bytes, expected {manifest['total_bytes']}. Will retry."
            )
        print(f"[MULTIPART] Overwrote placeholder {target_id} in place ({new_size} bytes).")
    finally:
        try:
            os.remove(local_path)
        except OSError:
            pass
    return info


def load_multipart_for_cleanup(drive, filename, queue_folder_id):
    """Manifest info for a Reel that was posted in an earlier run (TIMEOUT -> POSTED). Never raises."""
    try:
        item = find_multipart_manifest(drive, filename, [queue_folder_id])
        if not item:
            return None
        manifest = parse_multipart_manifest(read_drive_bytes(drive, item["id"]), filename)
        return {"file_id": manifest["target_file_id"], "manifest_file_id": item["id"], "manifest": manifest}
    except Exception as err:
        print(f"[MULTIPART] cleanup lookup skipped for {filename}: {err}")
        return None


def cleanup_multipart_artifacts(drive, mp, posted_folder, queue_folder_id):
    """Best effort, never raises: trash the .partNN chunks and the manifest.

    If trashing is refused (403), shrink the file to 0 bytes and move it out of
    Auto_Reels_Queue (into Posted when available) so it can never be picked up again."""
    if not mp:
        return
    ids = [(p["file_id"], p.get("name", "part")) for p in mp["manifest"]["parts"]]
    ids.append((mp["manifest_file_id"], mp["manifest"]["filename"] + MANIFEST_SUFFIX))
    for file_id, name in ids:
        try:
            drive.files().update(fileId=file_id, body={"trashed": True}, supportsAllDrives=True).execute()
            print(f"[MULTIPART] cleanup: trashed {name}")
            continue
        except HttpError as err:
            code = getattr(err.resp, "status", None)
            if code == 404:
                continue
            print(f"[MULTIPART] cleanup: cannot trash {name} (HTTP {code}); trying to shrink + move.")
        except Exception as err:
            print(f"[MULTIPART] cleanup: cannot trash {name} ({err}); trying to shrink + move.")
        try:
            drive.files().update(
                fileId=file_id,
                media_body=MediaInMemoryUpload(b"", mimetype="application/octet-stream"),
                supportsAllDrives=True,
            ).execute()
            print(f"[MULTIPART] cleanup: shrank {name} to 0 bytes")
            if posted_folder:
                drive.files().update(
                    fileId=file_id,
                    addParents=posted_folder["id"],
                    removeParents=queue_folder_id,
                    supportsAllDrives=True,
                ).execute()
                print(f"[MULTIPART] cleanup: moved {name} out of Auto_Reels_Queue")
        except Exception as err:
            print(f"::warning::[MULTIPART] cleanup of {name} failed (non-fatal): {err}")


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


POLL_INTERVAL_SECONDS = 10
POLL_ATTEMPTS = 36  # 36 x 10s = 6 minutes

POST_STATUS_QUERY = """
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


def create_buffer_post(api_key, channel_id, video_url, caption):
    """Create the Buffer post. Raises if (and only if) no post was created."""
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

    # retries=1: createPost is NOT idempotent. Re-sending after a lost response
    # could create the same Reel twice, so never auto-retry it.
    data = buffer_graphql(
        api_key, create_mutation, {"input": post_input}, timeout=60, retries=1
    )
    result = data.get("createPost", {})
    if "message" in result:
        raise RowError(f"Buffer createPost failed: {result['message']}")

    post = result.get("post")
    if not post or not post.get("id"):
        raise RuntimeError(f"Unexpected Buffer createPost response: {result}")
    return post


def fetch_post_state(api_key, post_id):
    """Return ('sent'|'error'|'pending', detail) for a Buffer post id."""
    data = buffer_graphql(api_key, POST_STATUS_QUERY, {"id": post_id}, timeout=30)
    pinfo = data.get("post") or {}
    status = str(pinfo.get("status", "")).lower()
    if status == "sent":
        return "sent", pinfo.get("externalLink") or "check Instagram"
    if status == "error":
        msg = (pinfo.get("error") or {}).get("message", "Unknown Buffer publish error")
        return "error", msg
    return "pending", status or "unknown"


def wait_for_publish(api_key, post_id):
    """Poll Buffer. Returns (outcome, detail); outcome is 'sent', 'error' or 'timeout'.

    Only Buffer's own 'sent' status counts as confirmed. Transient API/network errors
    while polling never abort the wait, and never count as confirmation.
    """
    for attempt in range(1, POLL_ATTEMPTS + 1):
        time.sleep(POLL_INTERVAL_SECONDS)
        try:
            outcome, detail = fetch_post_state(api_key, post_id)
        except Exception as err:
            print(f"Poll {attempt}/{POLL_ATTEMPTS} warning: {err}")
            continue
        print(f"Poll {attempt}/{POLL_ATTEMPTS} -> {outcome} ({detail})")
        if outcome in ("sent", "error"):
            return outcome, detail
    return "timeout", "still processing after 6 minutes"


def set_status(ws, row_idx, status_col, value):
    """Write a status cell with a couple of retries (Sheets API can hiccup)."""
    last_err = None
    for attempt in range(1, 4):
        try:
            ws.update_cell(row_idx, status_col + 1, value)
            return
        except Exception as err:
            last_err = err
            print(f"Sheet update attempt {attempt}/3 failed: {err}")
            time.sleep(3 * attempt)
    raise RuntimeError(f"Could not write status '{value}' to row {row_idx}: {last_err}")


def revoke_public_permissions(drive, file_id):
    try:
        perms = drive.permissions().list(
            fileId=file_id, fields="permissions(id,type)"
        ).execute()
        for p in perms.get("permissions", []):
            if p.get("type") == "anyone":
                drive.permissions().delete(fileId=file_id, permissionId=p["id"]).execute()
        print("Temporary public Drive permission removed.")
    except Exception as err:
        print(f"Warning: could not remove temporary public permission: {err}")


def move_to_posted(drive, file_id, posted_folder):
    if not posted_folder:
        return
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


def reconcile_timeouts(api_key, drive, ws, rows, cols, queue_folder_id, posted_folder):
    """Resolve rows left as 'TIMEOUT:<post_id>' by an earlier run.

    A Reel only becomes POSTED here if Buffer now reports 'sent'. If Buffer reports
    an error the row becomes FAILED. Otherwise it stays TIMEOUT and is checked again
    on the next run. Returns True if any row changed.
    """
    changed = False
    for idx, row in enumerate(rows[1:], start=2):
        status_raw = get_cell(row, cols["status"])
        if not status_raw.upper().startswith("TIMEOUT:"):
            continue
        post_id = status_raw.split(":", 1)[1].strip()
        if not post_id:
            continue
        try:
            outcome, detail = fetch_post_state(api_key, post_id)
        except Exception as err:
            print(f"Row {idx}: could not check TIMEOUT post {post_id} yet: {err}")
            continue
        file_id = extract_file_id(
            get_cell(row, cols["drive_link"]),
            drive,
            get_cell(row, cols["filename"]),
            queue_folder_id,
        )
        if outcome == "sent":
            print(f"Row {idx}: earlier TIMEOUT post {post_id} is now confirmed sent.")
            set_status(ws, idx, cols["status"], "POSTED")
            if file_id:
                revoke_public_permissions(drive, file_id)
                move_to_posted(drive, file_id, posted_folder)
            cleanup_multipart_artifacts(
                drive,
                load_multipart_for_cleanup(drive, get_cell(row, cols["filename"]), queue_folder_id),
                posted_folder,
                queue_folder_id,
            )
            changed = True
        elif outcome == "error":
            print(f"Row {idx}: earlier TIMEOUT post {post_id} failed in Buffer: {detail}")
            set_status(ws, idx, cols["status"], "FAILED")
            if file_id:
                revoke_public_permissions(drive, file_id)
            changed = True
        else:
            print(f"Row {idx}: post {post_id} still pending in Buffer ({detail}).")
    return changed


def resolve_accessible_file(drive, drive_link, filename, queue_folder_id, row_idx):
    """Return a Drive file id the service account can actually open.

    Tries the id in the sheet's Drive Link first; if that id is missing, wrong, or not
    shared with the service account (404/403), falls back to finding the MP4 by its
    filename inside Auto_Reels_Queue. Raises a clear error if neither works.
    """
    link_id = extract_file_id(drive_link, drive, None, queue_folder_id)
    if link_id:
        try:
            drive.files().get(fileId=link_id, fields="id", supportsAllDrives=True).execute()
            return link_id
        except HttpError as err:
            code = getattr(err.resp, "status", None)
            if code not in (403, 404):
                raise
            print(
                f"Row {row_idx}: Drive Link id {link_id} is not accessible to the service "
                f"account (HTTP {code}). Trying filename lookup instead."
            )
    if filename:
        found = find_drive_item(drive, filename.strip(), parent_id=queue_folder_id)
        if found:
            print(f"Row {row_idx}: using '{filename}' found in Auto_Reels_Queue (id {found['id']}).")
            return found["id"]
    raise RowError(
        f"Row {row_idx}: MP4 not accessible. Drive Link id={link_id or 'none'} is not visible to the "
        f"service account and '{filename}' was not found directly inside Auto_Reels_Queue. "
        "Fix the Drive Link / move the file into Auto_Reels_Queue (shared with the service account)."
    )


MAX_FAILED_PER_RUN = 3  # safety cap: a systemic problem must not wipe the whole queue


def classify_error(err):
    """'row'  -> this row's file/link/media is bad: mark FAILED and try the next READY row.
    'transient' -> network / 5xx / rate limit / auth / unknown: leave the row READY and stop."""
    if isinstance(err, RowError):
        return "row"
    if isinstance(err, HttpError):
        status = getattr(err.resp, "status", None)
        return "row" if status in (400, 403, 404) else "transient"
    return "transient"


def post_one_row(api_key, router, drive, ws, cols, row_idx, row, queue_folder_id, posted_folder):
    """Try to post a single READY row.

    Returns (outcome, detail) with outcome 'posted', 'timeout' or 'failed' (Buffer reported
    a publish error; row already marked FAILED). Raises on anything that happened BEFORE a Buffer post existed; the
    caller decides (RowError/HTTP 400/403/404 -> FAILED, everything else -> stay READY).
    """
    filename = get_cell(row, cols["filename"])
    drive_link = get_cell(row, cols["drive_link"])
    full_caption = build_caption(
        get_cell(row, cols["caption"]), get_cell(row, cols["hashtags"])
    )

    file_id = resolve_accessible_file(drive, drive_link, filename, queue_folder_id, row_idx)

    # multipart_mp4_v1: if a manifest exists, rebuild the full MP4 into the user-owned
    # placeholder first. No manifest -> mp is None and nothing below changes.
    mp = prepare_multipart_mp4(drive, file_id, filename, queue_folder_id, row_idx)
    if mp:
        file_id = mp["file_id"]

    # Route by the real Drive filename (fall back to the Sheet cell). Done BEFORE any
    # Drive permission is opened, so a routing error leaves nothing behind.
    try:
        drive_name = drive.files().get(fileId=file_id, fields="name").execute().get("name", "")
    except Exception:
        drive_name = ""
    channel_id = router.for_filename(drive_name or filename)

    perm = drive.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
        fields="id",
    ).execute()
    perm_id = perm["id"]

    def drop_temp_permission():
        try:
            drive.permissions().delete(fileId=file_id, permissionId=perm_id).execute()
            print("Temporary public Drive permission removed.")
        except Exception as err:
            print(f"Warning: could not remove temporary permission: {err}")

    # Stage 1: create the Buffer post. If this raises, NO post exists.
    try:
        direct_url = verify_direct_video_url(file_id)
        post = create_buffer_post(api_key, channel_id, direct_url, full_caption)
    except Exception:
        drop_temp_permission()
        raise

    post_id = post["id"]
    print(
        f"Buffer post created (ID: {post_id}, initial status: {post.get('status')}). "
        "Polling publish status..."
    )

    # Stage 2: a post now exists in Buffer. The row must NEVER stay READY (the next run
    # would post a duplicate) and must NEVER become POSTED unless Buffer confirms it.
    try:
        outcome, detail = wait_for_publish(api_key, post_id)
    except BaseException:
        try:
            set_status(ws, row_idx, cols["status"], f"TIMEOUT:{post_id}")
        finally:
            raise

    if outcome == "sent":
        print(f"Reel published live via Buffer! Link: {detail}")
        drop_temp_permission()
        set_status(ws, row_idx, cols["status"], "POSTED")
        print(f"Row {row_idx} marked as POSTED in Reels_Topic_Tracker.")
        move_to_posted(drive, file_id, posted_folder)
        cleanup_multipart_artifacts(drive, mp, posted_folder, queue_folder_id)
        return "posted", detail

    if outcome == "error":
        drop_temp_permission()
        if looks_transient(detail):
            # Buffer says the post did not go out because of an outage / temporary problem.
            # Nothing was published, so the row stays READY and is retried at the next slot.
            raise RuntimeError(f"Buffer reported a temporary error: {detail}")
        set_status(ws, row_idx, cols["status"], "FAILED")
        print(f"::error::Row {row_idx} marked FAILED. Buffer error: {detail}")
        return "failed", detail

    # timeout: not confirmed. Keep the Drive link readable so Buffer can finish fetching
    # the video; record the post id so the next run can confirm or fail it.
    set_status(ws, row_idx, cols["status"], f"TIMEOUT:{post_id}")
    print(
        f"::warning::Buffer did not confirm publication of row {row_idx} within 6 minutes. "
        f"Status set to TIMEOUT:{post_id} (NOT POSTED); it will be reconciled on the next run."
    )
    return "timeout", detail


def main():
    api_key = os.environ.get("BUFFER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("BUFFER_API_KEY secret is missing.")

    router = ChannelRouter(api_key)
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

    # Settle any Reel left in TIMEOUT by a previous run before picking new ones.
    if reconcile_timeouts(
        api_key, drive, ws, rows, cols, queue_folder["id"], posted_folder
    ):
        rows = ws.get_all_values()

    ready_rows = [
        (idx, row)
        for idx, row in enumerate(rows[1:], start=2)
        if get_cell(row, cols["status"]).upper() == "READY"
    ]
    if not ready_rows:
        print("No READY reel found in Reels_Topic_Tracker. Exiting cleanly.")
        return

    failed_rows = []
    buffer_errors = {}  # same Buffer error on 2+ rows = systemic, not the Reels' fault
    finished = False  # True once one Reel was posted (or is pending confirmation)

    for row_idx, row in ready_rows:  # oldest first
        if len(failed_rows) >= MAX_FAILED_PER_RUN:
            print(
                f"Stopping: {MAX_FAILED_PER_RUN} rows failed in this run "
                "(possible systemic problem). Remaining READY rows are untouched."
            )
            break

        print(f"--- Trying READY row {row_idx} ---")
        try:
            outcome, detail = post_one_row(
                api_key, router, drive, ws, cols, row_idx, row,
                queue_folder["id"], posted_folder,
            )
        except Exception as err:
            if classify_error(err) == "row":
                print(f"::error::Row {row_idx} is bad ({err}). Marking FAILED, trying next READY row.")
                set_status(ws, row_idx, cols["status"], "FAILED")
                failed_rows.append(row_idx)
                continue
            print(
                f"::error::Row {row_idx}: temporary/unknown error ({err}). "
                "Leaving it READY; the next run will retry."
            )
            raise

        if outcome == "failed":
            failed_rows.append(row_idx)
            buffer_errors.setdefault(str(detail), []).append(row_idx)
            if len(buffer_errors[str(detail)]) >= 2:
                same = buffer_errors[str(detail)]
                for r in same:
                    set_status(ws, r, cols["status"], "READY")
                print(
                    f"::error::Rows {same} all failed with the same Buffer error ({detail}). "
                    "Treating it as a systemic problem: those rows are set back to READY "
                    "and will be retried at the next slot."
                )
                sys.exit(1)
            continue
        finished = True  # 'posted' or 'timeout': never post a 2nd Reel in the same run
        break

    if failed_rows:
        print(f"Rows marked FAILED this run: {failed_rows}")
        if finished:
            print(f"::warning::Reel posted, but row(s) {failed_rows} were marked FAILED. Check Reels_Log.")
    if not finished and failed_rows:
        sys.exit(1)


if __name__ == "__main__":
    main()
