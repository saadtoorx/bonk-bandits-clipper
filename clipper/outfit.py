"""Outfit check: one Gemini request per finished clip, with 3 frames from it.

Skips a clip when someone on camera wears revealing clothing. No Claude use.
Switch: config.json "outfit_check" (true/false). If Gemini can't answer (no key,
quota, network), the clip is kept and its Drive name gets "[Outfit unchecked]".
"""
import base64
import json
import os
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

PROMPT = (
    "These are 3 frames from one short gaming clip (a streamer's facecam and gameplay). "
    "Look only at real people on camera, not game characters. Does anyone wear revealing "
    "clothing (for example lingerie, a bikini, a very low-cut or see-through top, or no top)? "
    "Ordinary clothes like t-shirts, hoodies or tank tops are fine. "
    'Answer with JSON only: {"revealing": true or false, "reason": "a few words"}'
)


def _frames(path, n, tmp):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    dur = float(out.stdout.strip() or 0) or 30.0
    files = []
    for i in range(n):
        t = dur * (i + 1) / (n + 1)
        f = Path(tmp) / f"f{i}.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(path),
                        "-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "5", str(f)],
                       check=True, timeout=60)
        files.append(f)
    return files


def check(path, cfg):
    """Return (keep, note). note is None when the check ran and passed."""
    if not cfg.get("outfit_check", True):
        return True, None
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return True, "unchecked"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            parts = [{"text": PROMPT}]
            for f in _frames(path, int(cfg.get("outfit_frames", 3)), tmp):
                parts.append({"inline_data": {"mime_type": "image/jpeg",
                                              "data": base64.b64encode(f.read_bytes()).decode()}})
        url = ("https://generativelanguage.googleapis.com/v1beta/models/"
               f"{cfg.get('gemini_model') or 'gemini-flash-latest'}:generateContent")
        body = json.dumps({"contents": [{"parts": parts}],
                           "generationConfig": {"temperature": 0}}).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "x-goog-api-key": key})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
        text = "".join(p.get("text", "") for p in
                       (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
        m = re.search(r"\{.*\}", text, re.S)
        ans = json.loads(m.group(0)) if m else {}
    except Exception as exc:  # quota, network, odd answer: keep the clip, mark it
        return True, f"unchecked ({str(exc)[:80]})"
    if ans.get("revealing") is True:
        return False, str(ans.get("reason") or "revealing outfit")[:80]
    if ans.get("revealing") is False:
        return True, None
    return True, "unchecked (no clear answer)"
