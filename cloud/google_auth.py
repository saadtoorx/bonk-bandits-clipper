"""Google sign-in for the robot: swaps the refresh tokens you made once (in the OAuth
Playground) for short-lived access tokens. Your password is never stored anywhere; only the
tokens, as GitHub secrets.

Two tokens, because Bonk Bandits is a brand channel and brand accounts have no Drive:
- GOOGLE_REFRESH_TOKEN_YOUTUBE  made as the Bonk Bandits channel (youtube.upload + youtube.readonly)
- GOOGLE_REFRESH_TOKEN_DRIVE    made as your main gaming Gmail (drive.file)
Both come from the same OAuth client (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET).
If only the old single GOOGLE_REFRESH_TOKEN is set, it is used for both."""

import os
import time

import requests

SECRET = {"drive": "GOOGLE_REFRESH_TOKEN_DRIVE", "youtube": "GOOGLE_REFRESH_TOKEN_YOUTUBE"}
FALLBACK = "GOOGLE_REFRESH_TOKEN"
CLIENT = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
_CACHE = {}


def token_secret(kind="drive"):
    """Name of the secret that holds the refresh token for this kind, or None if neither is set."""
    if os.environ.get(SECRET[kind]):
        return SECRET[kind]
    if os.environ.get(FALLBACK):
        return FALLBACK
    return None


def has_token(kind="drive"):
    return all(os.environ.get(k) for k in CLIENT) and token_secret(kind) is not None


def access_token(kind="drive"):
    hit = _CACHE.get(kind)
    if hit and time.time() < hit["until"] - 60:
        return hit["token"]
    secret = token_secret(kind)
    missing = [k for k in CLIENT if not os.environ.get(k)]
    if not secret:
        missing.append(SECRET[kind])
    if missing:
        raise SystemExit(f"missing GitHub secret(s): {', '.join(missing)} (see SETUP.md, step 3)")
    resp = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "refresh_token": os.environ[secret],
        "grant_type": "refresh_token",
    }, timeout=30)
    if resp.status_code != 200:
        hint = ""
        if "invalid_grant" in resp.text:
            hint = (f" {secret} expired, was revoked, or was made with another OAuth client. "
                    "If your Google Cloud app is still in 'Testing', tokens die after 7 days: "
                    "set it to 'In production' and make a new token (SETUP.md, step 3).")
        elif "invalid_client" in resp.text or "unauthorized_client" in resp.text:
            hint = (" GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET don't match the client the token "
                    "was made with. Use your own client ID and secret in the Playground.")
        raise SystemExit(f"Google sign-in for {kind} failed ({resp.status_code}).{hint}")
    data = resp.json()
    _CACHE[kind] = {"token": data["access_token"],
                    "until": time.time() + int(data.get("expires_in", 3600))}
    return _CACHE[kind]["token"]


def scopes(kind="drive"):
    """The permissions the token for this kind actually carries."""
    resp = requests.get("https://oauth2.googleapis.com/tokeninfo",
                        params={"access_token": access_token(kind)}, timeout=30)
    return set((resp.json().get("scope") or "").split()) if resp.ok else set()


def headers(extra=None, kind="drive"):
    h = {"Authorization": f"Bearer {access_token(kind)}"}
    h.update(extra or {})
    return h
