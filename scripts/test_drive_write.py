"""Drive WRITE probe. Safe: creates one tiny text file in Auto_Reels_Queue, makes it
anyone/reader, downloads it through the direct URL, then deletes it. Touches no Reel row.
Answers: can this service account upload a new file into the queue folder?"""
import io
import json
import os
import sys
import time

import requests
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

SCOPES = ["https://www.googleapis.com/auth/drive"]


def main():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        sys.exit("FAIL: GOOGLE_SERVICE_ACCOUNT_JSON secret is missing.")
    info = json.loads(raw)
    print(f"Auth type: Service Account ({info.get('client_email')}); scope: {SCOPES[0]}")
    drive = build("drive", "v3", credentials=Credentials.from_service_account_info(info, scopes=SCOPES), cache_discovery=False)

    res = drive.files().list(
        q="name = 'Auto_Reels_Queue' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
        fields="files(id,name,driveId,capabilities(canAddChildren,canShare,canDelete))",
        supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute().get("files", [])
    if not res:
        sys.exit("FAIL: Auto_Reels_Queue not visible to the service account (share the folder with its email as Editor).")
    folder = res[0]
    print(f"Folder id={folder['id']} in_shared_drive={bool(folder.get('driveId'))} capabilities={folder.get('capabilities')}")
    if not folder.get("capabilities", {}).get("canAddChildren"):
        sys.exit("FAIL: service account is only Viewer on the folder. Change its role to Editor (Shared drive: Content manager).")

    name = f"_drive_write_probe_{int(time.time())}.txt"
    payload = b"drive write probe ok"
    file_id = None
    try:
        media = MediaIoBaseUpload(io.BytesIO(payload), mimetype="text/plain", resumable=True)
        created = drive.files().create(
            body={"name": name, "parents": [folder["id"]]}, media_body=media,
            fields="id,name,owners(emailAddress)", supportsAllDrives=True,
        ).execute()
        file_id = created["id"]
        print(f"PASS 1/4 upload: created {name} id={file_id}")

        drive.permissions().create(
            fileId=file_id, body={"type": "anyone", "role": "reader"},
            fields="id", supportsAllDrives=True,
        ).execute()
        print("PASS 2/4 permission anyone/reader set")

        url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
        r = requests.get(url, timeout=60)
        if r.status_code != 200 or r.content != payload:
            sys.exit(f"FAIL 3/4 direct download: HTTP {r.status_code}, {len(r.content)} bytes")
        print("PASS 3/4 direct download URL returns the exact bytes")
    except HttpError as err:
        reason = ""
        try:
            reason = err.error_details[0].get("reason", "")
        except Exception:
            pass
        msg = f"FAIL: Drive API error {err.resp.status} {reason}: {err}"
        if "storageQuota" in str(err) or reason == "storageQuotaExceeded":
            msg += ("\nCAUSE: service accounts have no storage of their own in a normal My Drive folder. "
                    "Fix: move Auto_Reels_Queue into a Shared Drive (see README) or switch to OAuth refresh token.")
        sys.exit(msg)
    finally:
        if file_id:
            try:
                drive.files().delete(fileId=file_id, supportsAllDrives=True).execute()
                print("PASS 4/4 probe file deleted")
            except HttpError as err:
                print(f"WARN: probe file not deleted ({err}); delete {name} by hand.")
    print("RESULT: Drive write access is OK.")


if __name__ == "__main__":
    main()
