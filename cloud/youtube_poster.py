"""Post straight to YouTube with the YouTube Data API, from your gaming account.

What Google's own docs say (checked Dec 17, 2026):
- Since Nov 2, 2026, videos uploaded from unverified API projects are no longer locked to
  private (that rule dated from July 28, 2020). No audit is needed to post publicly.
- Uploads have their own quota: 100 uploads a day per project, 1 unit each, separate from the
  10,000 daily units for everything else. 3-5 Shorts a day is far inside that.
- A scheduled video is uploaded as private with status.publishAt; YouTube makes it public then.

If YouTube still comes back with a video private with no publish time (for example your
channel's own default, or the old lock), post() reports it and cloud.main falls back to the
daily Studio list for the rest of the run, so nothing is lost.
Uses GOOGLE_REFRESH_TOKEN_YOUTUBE, made as the Bonk Bandits channel with youtube.upload and
youtube.readonly (the broader youtube permission also works). Falls back to the old single
GOOGLE_REFRESH_TOKEN if that is all there is (SETUP.md step 3)."""

import os
from pathlib import Path

import requests

from .google_auth import has_token, headers, scopes as _scopes

UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
API = "https://www.googleapis.com/youtube/v3"
SCOPE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
SCOPE_READ = "https://www.googleapis.com/auth/youtube.readonly"
SCOPE_FULL = "https://www.googleapis.com/auth/youtube"   # covers both upload and read
UPLOAD_OK = {SCOPE_UPLOAD, SCOPE_FULL}
READ_OK = {SCOPE_READ, SCOPE_FULL}


class NoPermission(RuntimeError):
    """The refresh token has no YouTube permission yet (only Drive)."""


class Locked(RuntimeError):
    """YouTube kept the video private and dropped its publish time."""


def scopes():
    return _scopes("youtube")


def can_upload(have):
    return bool(have & UPLOAD_OK)


def can_read(have):
    return bool(have & READ_OK)


def channel_name():
    resp = requests.get(f"{API}/channels", headers=headers(kind="youtube"), timeout=30,
                        params={"part": "snippet", "mine": "true"})
    if not resp.ok:
        return None
    items = resp.json().get("items") or []
    return items[0]["snippet"]["title"] if items else None


def status_of(video_id):
    resp = requests.get(f"{API}/videos", headers=headers(kind="youtube"), timeout=30,
                        params={"part": "status", "id": video_id})
    items = resp.json().get("items") if resp.ok else None
    return (items or [{}])[0].get("status", {})


def post(path, title, description, tags, due_iso, cfg):
    """Upload one Short. With due_iso it goes up private and YouTube publishes it at that time."""
    if not has_token("youtube"):
        raise NoPermission("GOOGLE_REFRESH_TOKEN_YOUTUBE isn't set yet (SETUP.md step 3)")
    path = Path(path)
    status = {"selfDeclaredMadeForKids": bool(cfg.get("made_for_kids", False)),
              "privacyStatus": cfg.get("youtube_privacy", "public")}
    if due_iso and status["privacyStatus"] == "public":
        status.update(privacyStatus="private", publishAt=due_iso)
    body = {"snippet": {"title": title[:100], "description": description[:4900],
                        "tags": [t.lstrip("#") for t in tags][:15],
                        "categoryId": str(cfg.get("youtube_category_id", "20"))},
            "status": status}
    size = path.stat().st_size
    start = requests.post(f"{UPLOAD}?uploadType=resumable&part=snippet,status", json=body,
                          timeout=60, headers=headers({"X-Upload-Content-Type": "video/mp4",
                                                       "X-Upload-Content-Length": str(size)},
                                                      kind="youtube"))
    if start.status_code in (401, 403) and "insufficient" in start.text.lower():
        raise NoPermission("the YouTube token has no upload permission (SETUP.md step 3)")
    if start.status_code >= 300:
        raise RuntimeError(f"YouTube upload start failed ({start.status_code}): {start.text[:300]}")
    with open(path, "rb") as fh:
        resp = requests.put(start.headers["Location"], data=fh, timeout=1800,
                            headers={"Content-Length": str(size), "Content-Type": "video/mp4"})
    if resp.status_code >= 300:
        raise RuntimeError(f"YouTube upload failed ({resp.status_code}): {resp.text[:300]}")
    video_id = resp.json()["id"]
    if status.get("publishAt"):
        got = status_of(video_id)
        if got and got.get("privacyStatus") == "private" and not got.get("publishAt"):
            raise Locked(video_id)
    return video_id, due_iso


def env_ok():
    return has_token("youtube")
