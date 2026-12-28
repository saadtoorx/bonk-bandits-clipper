"""Story scan: Gemini looks at contact sheets of stills over a stretch of the video, in order,
together with what was said, and names the moments where something unexpected happens.

One sheet = a 4x4 grid of stills, one every `sheet_step` seconds (16 stills, 48 s at 3 s).
One request = `sheets_per_request` sheets in a row plus the words said over that span.
Free: Gemini only, never Claude."""
import base64
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from .util import log

STORY_PROMPT = """You are looking through part of IShowSpeed's GTA 6 stream, to find moments for a YouTube Short.

You get {n} contact sheets in time order. Each sheet is a 4x4 grid of stills read left to right, top to bottom,
one still every {step} seconds, so one sheet covers {span} seconds. Sheet 1 starts at {t0} s into the stream.
Below them is what was said over the same span, with times in seconds.

Find only PEAK moments: something unexpected or extraordinary happens and you can see the payoff.
Examples of peaks: a plan goes badly wrong in a way nobody expected; a twist (he steals the wrong thing, kills the
one person he needed, lands a plane somewhere absurd); a rare or absurd event; a fail that makes him react.
Never propose nudity or sexual content of any kind (for example an adult film set or a strip club).
NOT peaks: ordinary driving, shooting or chases with nothing surprising, menus, loading screens, cutscenes,
talking to chat, scripted mission scenes, yelling with no reason you can see.

The peak is usually in the story, so read the stills in order AND the words together.
Most stretches have no peak at all: then answer []. Never invent one to fill the list.

Answer with JSON only, a list (at most 3), each:
{{"sheet": <1-{n}>, "first_still": <1-16>, "last_still": <1-16, may be on a later sheet via "last_sheet">,
 "last_sheet": <sheet number>, "what": "<one line: what happens and why it's surprising>",
 "peak_score": <0-100, 70+ only if a stranger would stop scrolling>}}

What was said:
{said}
"""


def make_sheets(video, start, end, step, workdir):
    """Write 4x4 sheets for [start, end) into workdir; returns (paths, seconds per sheet)."""
    workdir = Path(workdir)
    for p in workdir.glob("sheet_*.jpg"):
        p.unlink()
    vf = f"fps=1/{step},scale=320:180:flags=bilinear,tile=4x4"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start}", "-t", f"{end - start}",
                    "-i", str(video), "-vf", vf, "-q:v", "5", str(workdir / "sheet_%04d.jpg")],
                   check=True)
    return sorted(workdir.glob("sheet_*.jpg")), 16 * step


def _said(words, a, b, cap=4000):
    out, line, ls = [], [], None
    for w in words:
        if w["s"] < a or w["s"] >= b:
            continue
        if ls is None:
            ls = w["s"]
        line.append(w["w"])
        if w["e"] - ls >= 12:
            out.append(f"[{int(ls)}] " + " ".join(line))
            line, ls = [], None
    if line:
        out.append(f"[{int(ls)}] " + " ".join(line))
    return "\n".join(out)[:cap] or "(nothing said)"


def _parse(txt):
    m = re.search(r"\[.*\]", txt or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except Exception:
        return []
    return [d for d in data if isinstance(d, dict)]


def scan(video, start, end, words, cfg, exclude=()):
    """Returns (moments, stats). Each moment: start, end, score, kind 'story', reason."""
    from . import moments as mm
    step = float(cfg.get("sheet_step", 3))
    per = int(cfg.get("sheets_per_request", 6))
    stats = {"requests": 0, "failed": 0, "prompt_tokens": 0, "total_tokens": 0, "seconds": 0.0}
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        paths, span = make_sheets(video, start, end, step, tmp)
        for i in range(0, len(paths), per):
            group = paths[i:i + per]
            t0 = start + i * span
            t1 = min(end, t0 + len(group) * span)
            parts = [{"inline_data": {"mime_type": "image/jpeg",
                                      "data": base64.b64encode(p.read_bytes()).decode()}} for p in group]
            prompt = STORY_PROMPT.format(n=len(group), step=int(step), span=int(span), t0=int(t0),
                                         said=_said(words, t0, t1))
            t = time.time()
            try:
                txt = mm._ask_gemini(prompt, cfg, parts)
            except RuntimeError as exc:
                stats["failed"] += 1
                log(f"  story scan {int(t0)}-{int(t1)} s: Gemini failed ({str(exc)[:80]})", "warn")
                if mm.GEMINI_OUT:
                    break
                continue
            finally:
                stats["requests"] += 1
                stats["seconds"] += time.time() - t
                u = mm.GEMINI_USAGE[-1] if mm.GEMINI_USAGE else {}
                stats["prompt_tokens"] += int(u.get("promptTokenCount", 0))
                stats["total_tokens"] += int(u.get("totalTokenCount", 0))
                mm.GEMINI_USAGE.clear()
            for d in _parse(txt):
                try:
                    s = t0 + (int(d.get("sheet", 1)) - 1) * span + (int(d.get("first_still", 1)) - 1) * step
                    e = t0 + (int(d.get("last_sheet", d.get("sheet", 1))) - 1) * span \
                        + int(d.get("last_still", d.get("first_still", 1))) * step
                    score = int(d.get("peak_score", 0))
                except (TypeError, ValueError):
                    continue
                if score < int(cfg.get("story_min", 60)):
                    continue
                s, e = max(start, s - 6), min(end, max(e + 6, s + 20))
                if any(s <= b + 20 and a - 20 <= e for a, b in exclude):
                    continue
                found.append({"start": float(s), "end": float(e), "score": score, "kind": "story",
                              "reason": "story scan: " + str(d.get("what", ""))[:160]})
            time.sleep(float(cfg.get("story_pause", 4)))
    found.sort(key=lambda m: -m["score"])
    return found, stats
