"""Drive WRITE probe v2 (no new file is created, so the service account needs no quota).

Overwrites an EXISTING user-owned placeholder, `_probe_update_test.bin` in Auto_Reels_Queue,
with 2 MB via files().update(). The bytes are stored in the OWNER's quota, not the service
account's. Then checks size, owner, anyone/reader and the direct download URL.
The placeholder is kept and shrunk back to 20 bytes. No Reel row is touched."""
import json
import os
import sys

import requests
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaInMemoryUpload

SCOPES = ["https://www.googleapis.com/auth/drive"]
PLACEHOLDER = "_probe_update_test.bin"
SIZE = 2 * 1024 * 1024


def fail(msg):
    sys.exit(f"FAIL: {msg}")


def main():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        fail("GOOGLE_SERVICE_ACCOUNT_JSON secret is missing.")
    info = json.loads(raw)
    sa_email = info.get("client_email", "")
    print(f"Auth type: Service Account ({sa_email}); scope: {SCOPES[0]}")
    drive = build("drive", "v3", credentials=Credentials.from_service_account_info(info, scopes=SCOPES), cache_discovery=False)

    folders = drive.files().list(
        q="name = 'Auto_Reels_Queue' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
        fields="files(id)", supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute().get("files", [])
    if not folders:
        fail("Auto_Reels_Queue not visible to the service account.")
    folder_id = folders[0]["id"]

    found = drive.files().list(
        q=f"name = '{PLACEHOLDER}' and '{folder_id}' in parents and trashed = false",
        fields="files(id,size,owners(emailAddress),capabilities(canEdit))",
        supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute().get("files", [])
    if not found:
        fail(f"{PLACEHOLDER} not found inside Auto_Reels_Queue (folder {folder_id}).")
    f = found[0]
    file_id = f["id"]
    owner = (f.get("owners") or [{}])[0].get("emailAddress", "?")
    print(f"PASS 1/5 found {PLACEHOLDER} id={file_id} size={f.get('size')} owner={owner} canEdit={f.get('capabilities', {}).get('canEdit')}")
    if not f.get("capabilities", {}).get("canEdit"):
        fail("service account cannot edit this file. Share it (or the folder) with the service account as Editor.")

    try:
        drive.files().update(
            fileId=file_id,
            media_body=MediaInMemoryUpload(b"X" * SIZE, mimetype="video/mp4", resumable=True),
            body={"mimeType": "video/mp4"},
            supportsAllDrives=True,
        ).execute()
    except HttpError as err:
        extra = " (still storageQuotaExceeded: the file is not user-owned, or the owner is out of space)" if "storageQuota" in str(err) else ""
        fail(f"files().update() {err.resp.status}: {err}{extra}")

    meta = drive.files().get(fileId=file_id, fields="size,mimeType,owners(emailAddress)", supportsAllDrives=True).execute()
    new_owner = (meta.get("owners") or [{}])[0].get("emailAddress", "?")
    print(f"After update: size={meta.get('size')} mimeType={meta.get('mimeType')} owner={new_owner}")
    if int(meta.get("size", 0)) != SIZE:
        fail(f"size is {meta.get('size')}, expected {SIZE}.")
    if new_owner == sa_email or new_owner.endswith("gserviceaccount.com"):
        fail(f"owner is the service account ({new_owner}); quota would not be the user's.")
    print(f"PASS 2/5 overwritten with {SIZE} bytes; owner is still {new_owner}")

    perm_id = None
    try:
        perm_id = drive.permissions().create(
            fileId=file_id, body={"type": "anyone", "role": "reader"}, fields="id", supportsAllDrives=True,
        ).execute()["id"]
        print("PASS 3/5 permission anyone/reader set")

        url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
        r = requests.get(url, timeout=120)
        print(f"Direct download: HTTP {r.status_code}, {len(r.content)} bytes, Content-Type={r.headers.get('Content-Type')}")
        if r.status_code != 200 or len(r.content) != SIZE:
            fail("direct download did not return HTTP 200 with exactly 2097152 bytes.")
        print("PASS 4/5 direct download OK (HTTP 200, 2097152 bytes)")
    finally:
        if perm_id:
            try:
                drive.permissions().delete(fileId=file_id, permissionId=perm_id, supportsAllDrives=True).execute()
            except HttpError as err:
                print(f"WARN: could not remove the public permission ({err}); harmless, the file is only filler bytes.")
        try:
            drive.files().update(
                fileId=file_id,
                media_body=MediaInMemoryUpload(b"Y" * 20, mimetype="application/octet-stream"),
                supportsAllDrives=True,
            ).execute()
            print("PASS 5/5 placeholder shrunk back to 20 bytes (file kept)")
        except HttpError as err:
            print(f"WARN: could not shrink the placeholder ({err}).")
    print("RESULT: in-place overwrite of a user-owned file WORKS; uploads use the owner's quota.")


if __name__ == "__main__":
    main()
