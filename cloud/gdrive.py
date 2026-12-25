"""Google Drive of your main gaming Gmail (GOOGLE_REFRESH_TOKEN_DRIVE; the Bonk Bandits brand
channel has no Drive of its own). Uses the narrow 'drive.file' permission: the robot
can only see and change the folders and clips it made itself, never your other files.

Folders it makes (names in config.json):
  Bonk Bandits Clips/
    1 To review    new clips land here (unless auto_approve is on)
    2 Approved     move a clip here (Drive app, on your phone) and it gets posted
    3 Scheduled    clips uploaded to YouTube, with the time YouTube will publish them
    4 Upload in Studio   clips on a daily Studio list for you to upload yourself
  Studio list ...      Google Docs with titles, descriptions and times for those clips
"""

import json
import os
from pathlib import Path

import requests

from .google_auth import has_token, headers, scopes as _scopes

API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"


def _check(resp, what):
    if resp.status_code >= 300:
        raise RuntimeError(f"Drive {what} failed ({resp.status_code}): {resp.text[:300]}")
    return resp.json() if resp.content else {}


def _q(text):
    return text.replace("\\", "\\\\").replace("'", "\\'")


def find_or_make_folder(name, parent=None):
    q = f"mimeType='{FOLDER}' and name='{_q(name)}' and trashed=false"
    if parent:
        q += f" and '{parent}' in parents"
    got = _check(requests.get(f"{API}/files", headers=headers(), timeout=30,
                              params={"q": q, "fields": "files(id,name)", "spaces": "drive"}),
                 "folder lookup")
    if got.get("files"):
        return got["files"][0]["id"]
    meta = {"name": name, "mimeType": FOLDER}
    if parent:
        meta["parents"] = [parent]
    return _check(requests.post(f"{API}/files", headers=headers(), json=meta, timeout=30),
                  "folder create")["id"]


def folders(cfg):
    """{'root','review','approved','scheduled','studio'} -> folder ids (made on first use)."""
    names = cfg["drive_folders"]
    root = find_or_make_folder(cfg["drive_root"])
    out = {"root": root}
    for key in ("review", "approved", "scheduled", "studio"):
        out[key] = find_or_make_folder(names[key], root)
    out["raw"] = find_or_make_folder(names.get("raw", "0 Raw streams"), root)
    return out


def upload(path, folder_id, description="", app_props=None):
    """Resumable upload (works for any size). Returns the new file id."""
    path = Path(path)
    meta = {"name": path.name, "parents": [folder_id], "description": description[:8000]}
    if app_props:
        meta["appProperties"] = {k: str(v)[:100] for k, v in app_props.items()}
    size = path.stat().st_size
    start = requests.post(f"{UPLOAD}?uploadType=resumable", timeout=60, json=meta,
                          headers=headers({"X-Upload-Content-Type": "video/mp4",
                                           "X-Upload-Content-Length": str(size)}))
    if start.status_code >= 300:
        raise RuntimeError(f"Drive upload start failed ({start.status_code}): {start.text[:300]}")
    with open(path, "rb") as fh:
        resp = requests.put(start.headers["Location"], data=fh, timeout=1800,
                            headers={"Content-Length": str(size), "Content-Type": "video/mp4"})
    return _check(resp, "upload")["id"]


def list_folder(folder_id):
    files, token = [], None
    while True:
        params = {"q": f"'{folder_id}' in parents and trashed=false and mimeType!='{FOLDER}'",
                  "fields": "nextPageToken,files(id,name,description,createdTime,appProperties,size,mimeType)",
                  "pageSize": 200, "orderBy": "createdTime desc"}
        if token:
            params["pageToken"] = token
        got = _check(requests.get(f"{API}/files", headers=headers(), params=params, timeout=30),
                     "list")
        files += got.get("files", [])
        token = got.get("nextPageToken")
        if not token:
            return files


def meta_of(f):
    try:
        return json.loads(f.get("description") or "{}")
    except json.JSONDecodeError:
        return {}


def download(file_id, dest):
    with requests.get(f"{API}/files/{file_id}", params={"alt": "media"}, headers=headers(),
                      stream=True, timeout=1800) as resp:
        if resp.status_code >= 300:
            raise RuntimeError(f"Drive download failed ({resp.status_code})")
        with open(dest, "wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                fh.write(chunk)
    return dest


def move(file_id, to_folder, from_folder, description=None):
    body = {} if description is None else {"description": description[:8000]}
    params = {"addParents": to_folder, "removeParents": from_folder, "fields": "id"}
    return _check(requests.patch(f"{API}/files/{file_id}", headers=headers(), params=params,
                                 json=body, timeout=30), "move")


def rename(file_id, new_name):
    return _check(requests.patch(f"{API}/files/{file_id}", headers=headers(), params={"fields": "id,name"},
                                 json={"name": new_name}, timeout=30), "rename")


def trash(file_id):
    return _check(requests.patch(f"{API}/files/{file_id}", headers=headers(),
                                 json={"trashed": True}, timeout=30), "trash")


def connected():
    """True if the token works. Prints nothing about the account (logs are public)."""
    _check(requests.get(f"{API}/about", headers=headers(), params={"fields": "kind"},
                        timeout=30), "check")
    return True


SCOPE_FILE = "https://www.googleapis.com/auth/drive.file"
SCOPE_FULL = "https://www.googleapis.com/auth/drive"


def env_ok():
    return has_token("drive")


def can_read_yours():
    """True if the Drive token can see files you put in Drive yourself (needed for the
    "0 Raw streams" folder). drive.file alone only sees the clipper's own files."""
    have = _scopes("drive")
    return bool(have & {SCOPE_FULL, "https://www.googleapis.com/auth/drive.readonly"}), have


def scope_ok():
    """True if the Drive token can make and move its own files (drive.file, or the broader drive)."""
    have = _scopes("drive")
    return bool(have & {SCOPE_FILE, SCOPE_FULL}), have


def create_doc(name, text, folder_id):
    """Make a Google Doc from plain text (the Doc stays editable in Drive). Returns its id."""
    import uuid
    boundary = uuid.uuid4().hex
    meta = {"name": name, "parents": [folder_id], "mimeType": "application/vnd.google-apps.document"}
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta)}\r\n--{boundary}\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n"
            f"{text}\r\n--{boundary}--").encode("utf-8")
    resp = requests.post(f"{UPLOAD}?uploadType=multipart", data=body, timeout=60,
                         headers=headers({"Content-Type": f"multipart/related; boundary={boundary}"}))
    return _check(resp, "doc create")["id"]
