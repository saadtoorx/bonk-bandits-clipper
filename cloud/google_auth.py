"""Google sign-in for the robot: swaps the refresh token you made once (in the OAuth
Playground, signed in to your GAMING Google account) for a short-lived access token.
Your password is never stored anywhere; only that token, as a GitHub secret."""

import os
import time

import requests

_CACHE = {"token": None, "until": 0}


def access_token():
    if _CACHE["token"] and time.time() < _CACHE["until"] - 60:
        return _CACHE["token"]
    need = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN")
    missing = [k for k in need if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"missing GitHub secret(s): {', '.join(missing)} (see SETUP.md, step 3)")
    resp = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"],
        "grant_type": "refresh_token",
    }, timeout=30)
    if resp.status_code != 200:
        hint = ""
        if "invalid_grant" in resp.text:
            hint = (" The refresh token expired or was revoked. If your Google Cloud app is still "
                    "in 'Testing', tokens die after 7 days: set it to 'In production' and make a "
                    "new token (SETUP.md, step 3).")
        raise SystemExit(f"Google sign-in failed ({resp.status_code}).{hint}")
    data = resp.json()
    _CACHE.update(token=data["access_token"], until=time.time() + int(data.get("expires_in", 3600)))
    return _CACHE["token"]


def headers(extra=None):
    h = {"Authorization": f"Bearer {access_token()}"}
    h.update(extra or {})
    return h
