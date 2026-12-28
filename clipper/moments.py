"""Pick the moments worth clipping. Claude reads the stream's transcript, marked where
the streamer got loud and where chat went off, through your own `claude` CLI, so it
runs on your Claude subscription. Windows are read in parallel.

Cloud version: the picker can also be Gemini (free API key) or "signals" (no AI at all:
loudness + chat spikes + hype words). If one picker finds nothing (for example your
Claude plan hit its usage limit), the next one in cfg["picker_order"] takes over."""

import json
import time
import os
import re
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .util import clean_env, log

PROMPT = """You clip livestreams for TikTok, Reels and YouTube Shorts and you are paid per \
view. This is part of a stream by {streamer}, titled "{title}". The game is GTA 6 \
(Grand Theft Auto VI), the biggest game launch in years, so moments about GTA 6 travel \
furthest.

Below is a timestamped transcript (seconds). It mixes the streamer's voice with game, \
trailer and video audio, so judge who is talking from context. Markers on a line:
- [LOUD +NdB] the audio jumped N dB above the last two minutes (yelling, screaming, hype)
- [CHAT xN] chat was moving N times faster than usual (the audience reacted)
Markers are strong hints, not proof: a loud gunshot is not a reaction.

Find the {want} STRONGEST standalone clips in this excerpt. What wins for GTA 6:
- first_reaction: the first time they see or play something in GTA 6, their honest first words
- discovery: they find or notice something crazy, hidden or unexpected in the game
- reaction: an insane reaction, losing it, screaming, speechless, jumping out of the chair
- funny: a fail, a chaotic moment, a roast, a bit that makes people send it to a friend
- take: a strong opinion about GTA 6 (best game ever, this is a scam, worth the wait...)

A clip works when it opens on the hook (never on "uh so yeah"), makes sense with zero \
context, and pays off before it ends. Reject: menus, loading, reading donations, \
sponsor reads, quiet stretches, anything whose payoff is outside this excerpt, and \
anything with nudity, sexual content, strip clubs or sexual jokes. Write hook_text and \
caption in English, or in Roman Hindi (Latin letters) for a Hindi stream, never another script.

Rules:
- start and end are seconds inside {lo:.0f}-{hi:.0f}, {min_d}-{max_d} s long, no overlaps.
- Start ~1 s before the hook so it doesn't feel cut off.
- Fewer than {want} is fine if fewer are genuinely strong.

Return ONLY a JSON array, no prose, no code fence:
[{{"start": 1312.5, "end": 1349.0, "kind": "reaction",
  "title": "short internal name",
  "hook_text": "TIM sees the GTA 6 MAP for the FIRST TIME 😭",
  "caption": "a post caption that drives comments, under 150 chars",
  "hashtags": ["#gta6", "#gtavi", "#timthetatman"],
  "score": 88,
  "reason": "one sentence on why this will hold attention"}}]

score is 1-100 predicted retention; be harsh, 85+ only for clips you'd bet on.
hook_text is the title bar on top of the video and decides if people stop scrolling:
4-12 words, casual, name the streamer, CAPITALISE the 2-3 words carrying the drama, \
tease the payoff instead of stating it, a 😭 or 💀 only when it's funny. \
No "INSANE MOMENT YOU WON'T BELIEVE" clickbait without specifics.

TRANSCRIPT:
{transcript}
"""


FINAL_PROMPT = """You clip livestreams for YouTube Shorts and you are paid per view. \
The stream is by {streamer}, titled "{title}". The game is GTA 6 (Grand Theft Auto VI).

Another model read the whole stream and shortlisted the {n} candidate moments below. \
Each has its transcript from a little before to a little after (seconds), with markers: \
[LOUD +NdB] = the audio jumped (yelling, hype), [CHAT xN] = chat moved N times faster than usual. \
Loud game sounds are not reactions. Never keep a moment with nudity, sexual content, \
strip clubs or sexual jokes. Write hook_text and caption in English, or in Roman Hindi \
(Latin letters) for a Hindi stream.

Pick at most {want} that would really stop someone scrolling. Each needs a peak: \
something extraordinary that pays off in the clip (a plan going wrong, a ridiculous fail, a \
crazy idea, a twist, an absurd result) and makes sense with zero context. Then prefer peaks \
with real action in or around them (shooting, fighting, a chase, crashes), and set start and \
end so the clip takes in that action where there is some. Routine or scripted mission \
action with no peak is junk, however loud. Fewer is fine; return [] if none is strong: an empty day is better \
than a weak Short. You may move start and end inside each candidate's window: open no more \
than 2 s before the interesting part starts and end right after the payoff, {min_d}-{max_d} s long.

Return ONLY a JSON array, no prose:
[{{"id": 3, "start": 1312.5, "end": 1349.0, "kind": "reaction",
  "hook_text": "TIM sees the GTA 6 MAP for the FIRST TIME 😭",
  "caption": "a post caption that drives comments, under 150 chars",
  "hashtags": ["#gta6", "#gtavi"], "score": 88,
  "peak": "the extraordinary moment, in under 15 words",
  "reason": "one sentence on why this will hold attention"}}]
score is 1-100 predicted retention; be harsh, 85+ only for clips you'd bet on. hook_text: \
4-12 words, casual, name the streamer, CAPITALISE the 2-3 drama words, tease the payoff.

CANDIDATES:
{cands}
"""


def _lines(words, loud, chat, cfg, line_seconds=8):
    """~8 s lines with [LOUD]/[CHAT] markers. Cheap in tokens, easy to read."""
    lines, cur, start = [], [], None
    chat_base = float(np.median([c for c in chat if c > 0])) if chat and any(chat) else 0

    def flush(t0, t1, text):
        tags = []
        if len(loud):
            a, b = int(t0), max(int(t0) + 1, int(np.ceil(t1)))
            peak = float(np.max(loud[a:b])) if a < len(loud) else 0
            if peak >= cfg["loud_db"]:
                tags.append(f"[LOUD +{peak:.0f}dB]")
        if chat_base:
            a, b = int(t0 // 5), int(t1 // 5) + 2      # chat lags the moment a little
            seg = chat[a:b]
            if seg:
                ratio = max(seg) / chat_base
                if ratio >= 2.5:
                    tags.append(f"[CHAT x{ratio:.0f}]")
        lines.append((t0, (" ".join(tags) + " " if tags else "") + text))

    for w in words:
        if start is None:
            start = w["s"]
        cur.append(w["w"])
        if w["e"] - start >= line_seconds:
            flush(start, w["e"], " ".join(cur))
            cur, start = [], None
    if cur:
        flush(start, words[-1]["e"], " ".join(cur))
    return lines


def _ask_gemini(prompt, cfg, parts=None):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("no GEMINI_API_KEY")
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{cfg.get('gemini_model') or 'gemini-flash-latest'}:generateContent")
    body = json.dumps({"contents": [{"parts": [{"text": prompt}] + list(parts or [])}],
                       "generationConfig": {"temperature": 0.4}}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "x-goog-api-key": key})
    if GEMINI_OUT:
        raise RuntimeError("Gemini failed: its free limit is used up for now (429), not asking again this run")
    waits = list(cfg.get("gemini_retry_waits", [15, 45]))
    while True:
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = json.loads(resp.read().decode())
            break
        except Exception as exc:  # busy (503) or too fast (429): wait and try again
            busy = getattr(exc, "code", None) in (429, 500, 503)
            if busy and waits:
                time.sleep(waits.pop(0))
                continue
            if getattr(exc, "code", None) == 429:
                _GEMINI_429.append(1)
                if len(_GEMINI_429) >= cfg.get("gemini_429_stop", 3):
                    GEMINI_OUT.append(1)   # free limit used up: stop asking for this run
            raise RuntimeError(f"Gemini failed: {exc}") from exc
    _GEMINI_429.clear()
    GEMINI_USAGE.append(data.get("usageMetadata") or {})
    parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
    return "".join(p.get("text", "") for p in parts)


# Set after Gemini answers 429 (too many requests) several times in a row: its free
# limit is used up, so the rest of the run stops asking it.
GEMINI_OUT = []
# usageMetadata of each Gemini answer (token counts), for the story scan's costing
GEMINI_USAGE = []
# Set when any part of the current stream couldn't be read by the AI, so the caller
# knows a pass that found nothing wasn't a full look.
INCOMPLETE = []
_GEMINI_429 = []
# Set once Claude refuses the sign-in, so the rest of the run stops asking it.
_CLAUDE_REFUSED = []
# Set once Claude says its usage limit is reached, so the rest of the run stops asking it.
_CLAUDE_LIMITED = []
_LIMIT_RE = re.compile(r"hit your (weekly |daily |session )?limit|usage limit|rate limit|429|limit .{0,40}resets", re.I)
# Streams Claude was asked about in this run (the daily cap counts these).
CLAUDE_STREAMS = []
_REFUSED_HINT = ("Claude refused the sign-in (401). Make a new token with `claude setup-token` "
                 "and paste it as the CLAUDE_CODE_OAUTH_TOKEN secret, on one line")


class NoPicker(Exception):
    """No allowed picker can run (Claude refused and "signals" isn't in picker_order)."""


def is_limit(msg):
    return bool(_LIMIT_RE.search(msg or ""))


def check_claude(cfg):
    """One tiny question at the start of a run, so a refused sign-in or a used-up limit is known
    before any download. Only asked when Claude is the only picker left."""
    if _CLAUDE_REFUSED or _CLAUDE_LIMITED or cfg.get("_no_claude") or not shutil.which("claude"):
        return
    if "gemini" in _order(cfg):
        return
    try:
        _ask("Reply with the word OK.", dict(cfg, _picker="claude"))
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        log(f"Claude check: {str(exc)[:160]}", "warn")


CLAUDE_CALLS = []      # Claude requests made this run (claude_max_calls_per_run caps them)


def _ask(prompt, cfg):
    if cfg.get("_picker") == "gemini":
        return _ask_gemini(prompt, cfg)
    if _CLAUDE_REFUSED:
        raise RuntimeError(_REFUSED_HINT)
    if _CLAUDE_LIMITED:
        raise RuntimeError("Claude's usage limit is reached; not asking it again this run")
    cap = int(cfg.get("claude_max_calls_per_run", 0) or 0)
    if cap and len(CLAUDE_CALLS) >= cap:
        raise RuntimeError(f"Claude's cap of {cap} requests this run is used up")
    CLAUDE_CALLS.append(1)
    cmd = ["claude", "-p"]
    if cfg.get("claude_model"):
        cmd += ["--model", cfg["claude_model"]]
    if cfg.get("_image_dir"):   # let Claude open the frame pictures, nothing else
        cmd += ["--allowedTools", "Read", "--add-dir", str(cfg["_image_dir"])]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                          timeout=900, env=clean_env())
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()
        if re.search(r"401|authenticat|bearer token", msg, re.I):
            if not _CLAUDE_REFUSED:
                _CLAUDE_REFUSED.append(True)
                log(_REFUSED_HINT, "warn")
            raise RuntimeError(_REFUSED_HINT)
        if is_limit(msg):
            _limited(msg)
        raise RuntimeError(f"claude -p failed: {msg[:300]}")
    out = proc.stdout or ""
    if len(out) < 300 and is_limit(out):
        _limited(out)
    return out


def _limited(msg):
    if not _CLAUDE_LIMITED:
        _CLAUDE_LIMITED.append(True)
        log(f"Claude's usage limit is reached ({msg.strip()[:120]}); not using Claude for the rest "
            "of this run", "warn")
    raise RuntimeError("Claude's usage limit is reached")


def _parse(raw):
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    if not text.startswith("["):
        m = re.search(r"\[\s*\{.*\}\s*\]", text, re.S)
        if not m:
            return []
        text = m.group(0)
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        return []
    return out if isinstance(out, list) else []


def _snap(m, words, cfg):
    """Move Claude's rough times onto real word edges; enforce the length limits."""
    start, end = float(m["start"]), float(m["end"])
    near = [w for w in words if w["s"] >= start - 1.5]
    if not near:
        return None
    first = min(near, key=lambda w: abs(w["s"] - start))
    inside = [w for w in words if first["s"] <= w["s"] and w["e"] <= end + 1.5]
    if not inside:
        return None
    last = min(inside, key=lambda w: abs(w["e"] - end))
    lo, hi = cfg["min_duration"], cfg["max_duration"]
    if last["e"] - first["s"] > hi:
        fit = [w for w in inside if w["e"] - first["s"] <= hi]
        if not fit:
            return None
        ends = [w for w in fit if w["w"].rstrip().endswith((".", "!", "?"))]
        last = ends[-1] if ends else fit[-1]
    if last["e"] - first["s"] < lo:
        after = [w for w in words if w["e"] > last["e"] and w["e"] - first["s"] <= hi]
        reach = [w for w in after if w["e"] - first["s"] >= lo]
        if reach:
            last = reach[0]
        elif after:
            last = after[-1]
        if last["e"] - first["s"] < lo:
            return None
    m["start"] = round(max(0.0, first["s"] - 0.6), 2)
    m["end"] = round(min(last["e"] + 0.6, m["start"] + hi), 2)
    return m


def _dedupe(cands):
    kept = []
    for m in sorted(cands, key=lambda m: -float(m.get("score", 0))):
        span = m["end"] - m["start"]
        if all(min(m["end"], k["end"]) - max(m["start"], k["start"])
               <= 0.3 * min(span, k["end"] - k["start"]) for k in kept):
            kept.append(m)
    return kept


HYPE = ("oh my god", "no way", "what the", "holy", "bro", "let's go", "lets go", "yo", "wait",
        "are you kidding", "insane", "crazy", "dude", "oh no", "what is that", "look at",
        "gta 6", "gta six", "this game", "rockstar")


def _signals(scan, loud_rel, chat, cfg, stream):
    """No-AI picker: windows where the streamer got loud, chat went off and hype words pile up."""
    words = scan["words"]
    if not words:
        return []
    total = int(words[-1]["e"]) + 1
    score = np.zeros(total, dtype=np.float32)
    loud = np.asarray(loud_rel, dtype=np.float32)
    n = min(total, len(loud))
    if n:
        score[:n] += np.clip(loud[:n] - cfg["loud_db"] / 2, 0, 20)
    if chat and any(chat):
        base = float(np.median([c for c in chat if c > 0])) or 1.0
        for k, c in enumerate(chat):
            lo = k * 5
            if lo < total:
                score[lo:lo + 5] += 3.0 * max(0.0, c / base - 1.5)
    text_at = np.zeros(total, dtype=np.float32)
    for w in words:
        if int(w["s"]) < total:
            text_at[int(w["s"])] += 1
    joined = " ".join(w["w"].lower() for w in words)
    for phrase in HYPE:
        for m in re.finditer(re.escape(phrase), joined):
            # map the character offset back to a word index
            idx = joined[: m.start()].count(" ")
            if idx < len(words):
                t = int(words[idx]["s"])
                if t < total:
                    score[t] += 4.0
    length = int((cfg["min_duration"] + cfg["max_duration"]) / 2)
    length = max(cfg["min_duration"], min(cfg["max_duration"], 30 if length > 30 else length))
    kernel = np.ones(length, dtype=np.float32)
    window = np.convolve(score, kernel, mode="valid")
    talk = np.convolve(text_at, kernel, mode="valid")
    window[talk < length * 0.8] = 0          # needs real talking, roughly 1 word a second
    picks, taken = [], np.zeros(len(window), dtype=bool)
    name = (stream.get("name") or "STREAMER").upper()
    for idx in np.argsort(-window):
        if window[idx] <= 0 or len(picks) >= cfg["clips_per_stream"] * 3:
            break
        if taken[max(0, idx - length):idx + length].any():
            continue
        taken[idx] = True
        start, end = float(idx) - 1.0, float(idx + length)
        said = " ".join(w["w"] for w in words if start <= w["s"] < end)
        first = re.split(r"(?<=[.!?])\s", said.strip())[0][:120]
        loud_peak = float(loud[int(idx):int(idx) + length].max()) if n > idx else 0.0
        kind = "reaction" if loud_peak >= cfg["loud_db"] else "funny"
        hook = (f"{name} completely LOSES IT in GTA 6 😭" if kind == "reaction"
                else f"{name} can't BELIEVE this in GTA 6 💀")
        m = {"start": max(0.0, start), "end": end, "kind": kind, "title": first[:40] or kind,
             "hook_text": hook, "caption": f'"{first}" 😭 would you have reacted the same?',
             "hashtags": ["#gta6", "#gtavi", "#" + re.sub(r"[^a-z0-9]", "", name.lower())],
             "score": int(min(80, 50 + window[idx] / max(1.0, window.max()) * 30)),
             "reason": "picked by loudness, chat speed and hype words (no AI)"}
        snapped = _snap(m, words, cfg)
        if snapped:
            picks.append(snapped)
    return picks


def claude_ok(cfg):
    return not (_CLAUDE_REFUSED or _CLAUDE_LIMITED or cfg.get("_no_claude")) and bool(shutil.which("claude"))


def ready(cfg):
    """(can this run pick anything?, why not) — checked once before any download."""
    if cfg.get("picker_mode") == "shortlist":
        if os.environ.get("GEMINI_API_KEY"):
            return True, ""
        if cfg.get("without_gemini") == "claude":
            check_claude(cfg)
            if claude_ok(cfg):
                return True, ""
        return False, ("no GEMINI_API_KEY secret yet: Gemini makes the shortlist, and "
                       "without_gemini is \"wait\" so Claude doesn't read whole streams")
    check_claude(cfg)
    if _order(cfg):
        return True, ""
    return False, (_REFUSED_HINT if _CLAUDE_REFUSED else "Claude's usage limit is reached"
                   if _CLAUDE_LIMITED else "no AI picker is connected")


def _two_stage(scan, loud_rel, chat, cfg, stream):
    """Gemini reads the whole stream and shortlists; Claude makes the final pick from only
    the shortlisted windows (one short request per stream)."""
    if not os.environ.get("GEMINI_API_KEY"):
        if cfg.get("without_gemini") == "claude" and claude_ok(cfg):
            CLAUDE_STREAMS.append(stream)
            cands = _find_llm(scan, loud_rel, chat, dict(cfg, _picker="claude"), stream)
            chosen = _dedupe(cands)[: cfg["clips_per_stream"]]
            for m in chosen:
                m["picker"] = "claude"
            return chosen, cands
        raise NoPicker("no GEMINI_API_KEY yet (Gemini makes the shortlist)")
    vis = []
    if cfg.get("_video_file") and cfg.get("visual_pass", True):
        from . import visual
        vis = visual.propose(cfg["_video_file"], cfg, exclude=cfg.get("_exclude") or [])
    if cfg.get("_video_file") and cfg.get("story_scan"):
        # Gemini reads contact sheets of stills plus the words over the whole part (free model)
        from . import sheets
        from .util import probe
        try:
            dur = float(probe(cfg["_video_file"]).get("duration") or 0)
            log("Gemini is looking through the whole part in stills for story moments...", "step")
            story, st = sheets.scan(cfg["_video_file"], 0, dur, (scan or {}).get("words") or [],
                                    dict(cfg, gemini_model=cfg.get("story_model") or cfg.get("gemini_model")),
                                    exclude=cfg.get("_exclude") or [])
            story = story[: int(cfg.get("story_candidates", 8))]
            log(f"story scan proposed {len(story)} moment(s); {st['requests']} requests, "
                f"{st['failed']} failed, {st['total_tokens']} tokens", "ok")
            vis = story + vis
        except Exception as exc:  # never let the scan stop the run
            log(f"story scan skipped ({str(exc)[:120]})", "warn")
    if cfg.get("_skip_transcript"):
        # this part's transcript has been read enough times already: only the visual pass
        log("transcript already read on earlier runs; using the visual pass only", "info")
        cands = []
    else:
        try:
            cands = _find_llm(scan, loud_rel, chat, dict(cfg, _picker="gemini"), stream)
        except RuntimeError as exc:
            if "every part failed" not in str(exc):
                raise
            if not (cfg.get("_video_file") and claude_ok(cfg)):
                raise NoPicker(f"Gemini couldn't answer ({str(exc)[:120]})") from exc
            cands = None
    if cfg.get("_video_file") and not cfg.get("_skip_transcript") and (cands is None or INCOMPLETE) \
            and claude_ok(cfg):
        # Your own streams: Gemini busy or out, so Claude reads the transcript instead,
        # the whole part in one request.
        log("Gemini couldn't read all of it; Claude reads the transcript instead", "warn")
        CLAUDE_STREAMS.append(stream)
        try:
            more = _find_llm(scan, loud_rel, chat,
                             dict(cfg, _picker="claude", chunk_minutes=cfg.get("claude_chunk_minutes", 240)),
                             stream)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            raise NoPicker(f"neither Gemini nor Claude could read it ({str(exc)[:120]})") from exc
        INCOMPLETE.clear()
        cands = (cands or []) + more
    short = _dedupe(vis + _dedupe(cands or [])[: int(cfg.get("shortlist_size", 10))])
    short = short[: int(cfg.get("shortlist_size", 10)) + len(vis)]
    if not short:
        return [], cands
    log(f"shortlisted {len(short)} moment(s)", "ok")
    if cfg.get("_video_file"):
        for m in short:      # what was said in and just after each moment, for the stills check
            m["said"] = " ".join(w["w"] for w in scan.get("words") or []
                                 if m["start"] - 2 <= w["s"] <= m["end"] + cfg.get("screen_tail", 0) + 2)
        short = _on_screen(short, cfg, stream)
        if not short:
            return [], cands
    if claude_ok(cfg):
        CLAUDE_STREAMS.append(stream)
        try:
            chosen = _final_pick(short, scan, loud_rel, chat, cfg, stream)
            log(f"Claude kept {len(chosen)} of {len(short)}", "ok")
            return chosen, cands
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            log(f"Claude's final pick failed: {str(exc)[:140]}", "warn")
            INCOMPLETE.append("final pick")
    else:
        log("Claude is out for now (daily cap, usage limit or sign-in)", "warn")
    if cfg.get("if_claude_out", "gemini") != "gemini":
        raise NoPicker("Claude couldn't make the final pick and if_claude_out is \"wait\"")
    chosen = short[: cfg["clips_per_stream"]]
    for m in chosen:
        m["picker"] = "gemini-only"
    log(f"using Gemini's top {len(chosen)} (marked Gemini only)", "info")
    return chosen, cands


SCREEN_PROMPT = """You pick moments from a GTA 6 (Grand Theft Auto VI) stream by {streamer} \
for YouTube Shorts. For each candidate below you get frames from its time range, in order, \
and what was said in and just after it. The frames run a few seconds past the end so you \
can see the payoff. A peak counts when the frames OR the words show it clearly (for \
example Speed saying that he died, or that the safe came loose); yelling alone is not a \
peak. Score two things apart. The peak is what counts first; action ranks peaks against each other:

action: real action on screen: shooting, firing, fighting, a police chase, crashes, explosions.
peak: one extraordinary moment inside that action that makes people watch to the end and \
comment: a plan going badly wrong, a ridiculous fail, a crazy idea the streamer tries \
himself, a near miss, a twist, an absurd or hilarious result, with its payoff in the clip.

Plain action is NOT a peak: shootouts, robberies, chases and fights happen in every GTA \
mission. Scripted mission scenes where the game's characters talk or give orders, cutscenes \
and routine mission beats where nothing goes wrong score low on peak, however loud. Reject \
nudity, sexual content and gore close-ups.

Kept by the owner: Speed dies from one shot to the foot; Speed drags a stolen safe behind his \
truck through traffic with cops chasing. Called junk ("just simple action scenes with nothing \
extraordinary"): a mission drive-by shootout, a mission bank robbery with hostages, a mission \
motorbike getaway, a mission cartel ambush.

Return ONLY a JSON array with one object for EVERY candidate, best first:
[{{"id": 1, "screen": "what happens on screen, in one sentence",
  "peak": "the extraordinary moment in a few words, or none", "action": 80, "peak_score": 75}}]
Both scores 1-100 and harsh: peak_score 70 or more only when the frames and words show a \
real extraordinary moment; routine or scripted action gets peak_score under 50."""


def _frames(video, t0, t1, n, workdir, tag, keep=False):
    import base64
    out = []
    for k in range(n):
        t = t0 + (t1 - t0) * (k + 0.5) / n
        dest = workdir / f"frame_{tag}_{k}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-nostdin", "-ss", f"{t:.2f}", "-i", str(video),
                        "-frames:v", "1", "-vf", "scale=512:-2", "-q:v", "6", str(dest)],
                       capture_output=True, timeout=120)
        if dest.exists():
            if keep:
                out.append(str(dest))
                continue
            out.append(base64.b64encode(dest.read_bytes()).decode())
            dest.unlink(missing_ok=True)
    return out



def _hms(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def _cand_text(i, m, cfg):
    notes = ((m.get("reason") or "") + " | " + (m.get("hook_text") or "")).strip(" |")
    out = f"\nCandidate #{i}, {m['start']:.0f}-{m['end']:.0f} s."
    if notes and not cfg.get("_no_notes"):
        out += f" Notes: {notes[:200]}"
    if m.get("said") and cfg.get("screen_with_words", True):
        out += f"\nWhat was said in and just after it: {m['said'][:700]}"
    return out


def _frame_span(m, cfg):
    return m["start"], m["end"] + cfg.get("screen_tail", 0)


def _on_screen_claude(short, cfg, stream):
    """Same judgement by Claude, which opens the frame pictures itself (one call)."""
    import shutil as _sh
    from pathlib import Path
    video = cfg["_video_file"]
    folder = Path(video).parent / "frames"
    folder.mkdir(exist_ok=True)
    CLAUDE_STREAMS.append(stream)
    got, group = [], int(cfg.get("screen_claude_group", 4))
    try:
        for g0 in range(0, len(short), group):       # a few candidates per call: many frames each
            lines = []
            for i, m in enumerate(short[g0:g0 + group], g0 + 1):
                a, b = _frame_span(m, cfg)
                files = _frames(video, a, b, cfg.get("screen_frames", 4), folder, i, keep=True)
                lines.append(_cand_text(i, m, cfg) + "\n" + "\n".join(f"  frame: {f}" for f in files))
            prompt = (SCREEN_PROMPT.format(streamer=stream["name"]) + "\n\nOpen each frame file with "
                      "the Read tool before you judge. Use the candidate numbers given.\n\n"
                      + "\n\n".join(lines))
            got += _parse(_ask(prompt, dict(cfg, _picker="claude", _image_dir=str(folder))))
        return got
    finally:
        _sh.rmtree(folder, ignore_errors=True)


def _on_screen(short, cfg, stream):
    """Gemini looks at frames of each shortlisted moment and keeps only those where
    something interesting happens on screen. One request for the whole shortlist."""
    from pathlib import Path
    video = cfg["_video_file"]
    work = Path(video).parent
    parts = []
    for i, m in enumerate(short, 1):
        parts.append({"text": _cand_text(i, m, cfg)})
        a, b = _frame_span(m, cfg)
        for b64 in _frames(video, a, b, cfg.get("screen_frames", 4), work, i):
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
    for i, m in enumerate(short, 1):
        log(f"  shortlist #{i} at {_hms(m['start'])} ({m['end'] - m['start']:.0f} s), score {m.get('score')}: "
            f"{(m.get('hook_text') or m.get('reason') or '')[:90]}", "info")
    log(f"Gemini is watching frames of the {len(short)} shortlisted moment(s)...", "step")
    try:
        got = _parse(_ask_gemini(SCREEN_PROMPT.format(streamer=stream["name"]), cfg, parts))
    except RuntimeError as exc:
        if not claude_ok(cfg):
            raise NoPicker(f"Gemini couldn't watch the frames ({str(exc)[:120]})") from exc
        log(f"  Gemini couldn't watch the frames ({str(exc)[:80]}); Claude looks instead", "warn")
        try:
            got = _on_screen_claude(short, cfg, stream)
        except (RuntimeError, subprocess.TimeoutExpired) as exc2:
            raise NoPicker(f"nobody could watch the frames ({str(exc2)[:120]})") from exc2
    keep, bar, done = [], cfg.get("screen_min_score", 65), set()
    for g in got:
        try:
            m = dict(short[int(g["id"]) - 1])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if int(g["id"]) in done:
            continue
        done.add(int(g["id"]))
        act = int(g.get("action") or 0)
        pk = int(g.get("peak_score") or 0)
        ok = pk >= bar and act >= cfg.get("screen_min_action", 0)   # the peak is the hard rule
        sc = pk
        log(f"  #{g.get('id')} at {_hms(m['start'])}, action {act}, peak {pk}{' (kept)' if ok else ''}: "
            f"{str(g.get('screen') or '')[:90]} | peak: {str(g.get('peak') or 'none')[:60]}", "info")
        if not ok:
            continue
        m["peak"] = str(g.get("peak") or "")[:120]
        m["action"] = act
        m["low_action"] = act < cfg.get("low_action_below", 50)
        m["screen"] = str(g.get("screen") or "")[:200]
        m["score"] = sc
        keep.append(m)
    keep.sort(key=lambda m: (-m.get("action", 0), -m.get("score", 0)))   # action ranks the peaks
    log(f"on screen: kept {len(keep)} of {len(short)}", "ok")
    return keep


def _final_pick(short, scan, loud_rel, chat, cfg, stream):
    words = scan["words"]
    lines = _lines(words, loud_rel, chat or [], cfg)
    pad, blocks, wins = 15, [], {}
    for i, m in enumerate(short, 1):
        lo, hi = m["start"] - pad, m["end"] + pad
        wins[i] = (lo, hi, m)
        body = "\n".join(f"[{t:.1f}] {x}" for t, x in lines if lo <= t < hi)
        blocks.append(f"#{i} window {lo:.1f}-{hi:.1f} s, Gemini's guess {m['start']:.1f}-{m['end']:.1f}, "
                      f"kind {m.get('kind')}, Gemini score {m.get('score')}"
                      + (f"\nOn screen (Gemini watched frames): {m['screen']}" if m.get("screen") else "")
                      + (f"\nPeak: {m['peak']} | action score {m.get('action')}" if m.get("peak") else "")
                      + f"\n{body}")
    prompt = FINAL_PROMPT.format(streamer=stream["name"], title=stream["title"], n=len(short),
                                 want=cfg["clips_per_stream"], min_d=cfg["min_duration"],
                                 max_d=cfg["max_duration"], cands="\n\n".join(blocks))
    if cfg.get("_extra_rules"):
        prompt = prompt.replace("\nCANDIDATES:", "\n" + cfg["_extra_rules"] + " Moments the frame "
                                "check already passed for on-screen action should usually be kept.\n\nCANDIDATES:")
    raw = _ask(prompt, dict(cfg, _picker="claude"))
    got = _parse(raw)
    if not got and not re.search(r"\[\s*\]", raw or ""):
        raise RuntimeError("Claude's answer wasn't a list of picks")
    log(f"  final pick kept #{', #'.join(str(g.get('id')) for g in got) or 'none'} of {len(short)}", "info")
    for g in got:
        log(f"  #{g.get('id')} peak: {str(g.get('peak') or '')[:100]}", "info")
    out = []
    for g in got:
        try:
            lo, hi, base = wins[int(g["id"])]
            start = min(max(float(g.get("start", base["start"])), lo), hi)
            end = min(max(float(g.get("end", base["end"])), start + 1), hi)
        except (KeyError, TypeError, ValueError):
            continue
        m = dict(base, start=start, end=end)
        for k in ("kind", "hook_text", "caption", "hashtags", "score", "reason", "peak"):
            if g.get(k) not in (None, ""):
                m[k] = g[k]
        s = _snap(m, words, cfg)
        if s:
            s["picker"] = "claude"
            out.append(s)
    return _dedupe(out)[: cfg["clips_per_stream"]]


def _order(cfg):
    order = cfg.get("picker_order") or [cfg.get("picker", "claude"), "claude", "gemini", "signals"]
    out = []
    for p in order:
        if p in out:
            continue
        if p == "claude" and (_CLAUDE_REFUSED or _CLAUDE_LIMITED or cfg.get("_no_claude")
                              or not shutil.which("claude")):
            continue
        if p == "gemini" and not os.environ.get("GEMINI_API_KEY"):
            continue
        out.append(p)
    if cfg.get("picker_order"):
        return out              # signals only if the list names it
    return out or ["signals"]


def find(scan, loud_rel, chat, workdir, cfg, stream):
    cache = workdir / "moments.json"
    if cache.exists():
        found = json.loads(cache.read_text())
        log(f"reusing {len(found)} picked moment(s)", "ok")
        return found
    if cfg.get("picker_mode") == "shortlist":
        chosen, cands = _two_stage(scan, loud_rel, chat, cfg, stream)
        if not chosen:
            raise RuntimeError("nothing strong enough to clip in this stream")
        cache.write_text(json.dumps(chosen, indent=2))
        (workdir / "candidates.json").write_text(json.dumps(cands, indent=2))
        return chosen
    order = _order(cfg)
    if not order:
        raise NoPicker(_REFUSED_HINT if _CLAUDE_REFUSED else "Claude's usage limit is reached" if _CLAUDE_LIMITED else "no AI picker is connected")
    errors_only = True
    for picker in order:
        if picker == "claude" and (_CLAUDE_REFUSED or _CLAUDE_LIMITED):
            continue
        try:
            if picker == "claude":
                CLAUDE_STREAMS.append(stream)
            if picker == "signals":
                log("picking moments from loudness, chat and hype words (no AI)...", "step")
                cands = _signals(scan, loud_rel, chat, cfg, stream)
            else:
                cands = _find_llm(scan, loud_rel, chat, dict(cfg, _picker=picker), stream)
        except RuntimeError as exc:
            log(f"{picker} picker: {str(exc)[:160]}", "warn")
            continue
        errors_only = False
        if cands:
            chosen = _dedupe(cands)[: cfg["clips_per_stream"]]
            for m in chosen:
                m["picker"] = picker
            log(f"picked {len(chosen)} of {len(cands)} candidate moments ({picker})", "ok")
            cache.write_text(json.dumps(chosen, indent=2))
            (workdir / "candidates.json").write_text(json.dumps(cands, indent=2))
            return chosen
        log(f"{picker} picker found nothing, trying the next one", "warn")
    if errors_only:  # no picker could answer (limit, sign-in, quota): keep these hours for later
        raise NoPicker("no AI picker could answer this time (limit or sign-in)")
    raise RuntimeError("no picker found anything strong enough to clip in this stream")


def _find_llm(scan, loud_rel, chat, cfg, stream):
    words = scan["words"]
    lines = _lines(words, loud_rel, chat or [], cfg)
    skip = [(a - 20, b + 20) for a, b in (cfg.get("_exclude") or [])]
    if skip:   # already clipped on an earlier pass: hide it so nothing repeats
        lines = [(t, x) for t, x in lines if not any(a <= t <= b for a, b in skip)]
    first, total = words[0]["s"], words[-1]["e"]
    window = cfg["chunk_minutes"] * 60
    chunks, failed = [], []
    for i in range(int(np.ceil((total - first) / window))):
        lo, hi = first + i * window, min(first + (i + 1) * window, total)
        body = [f"[{t:.1f}] {text}" for t, text in lines if lo <= t < hi]
        if sum(len(b.split()) for b in body) >= 30:
            chunks.append((lo, hi, "\n".join(body)))
    if not chunks:
        raise RuntimeError("not enough talking in this stream to clip")

    want = max(2, min(5, round(cfg["clips_per_stream"] / len(chunks)) + 2))
    who = "Gemini" if cfg.get("_picker") == "gemini" else "Claude"
    par = cfg.get("gemini_parallel", 1) if cfg.get("_picker") == "gemini" else cfg["claude_parallel"]
    log(f"{who} is reading {len(chunks)} part(s) of the stream, {par} at a time...", "step")

    def work(chunk):
        lo, hi, body = chunk
        prompt = PROMPT.format(
            streamer=stream["name"], title=stream["title"], want=want, lo=lo, hi=hi,
            min_d=cfg["min_duration"], max_d=cfg["max_duration"], transcript=body)
        if cfg.get("_extra_rules"):
            prompt = prompt.replace("\nTRANSCRIPT:\n", "\n" + cfg["_extra_rules"] + "\n\nTRANSCRIPT:\n")
        try:
            got = _parse(_ask(prompt, cfg))
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            log(f"  part {lo / 60:.0f}-{hi / 60:.0f} min skipped: {str(exc)[:120]}", "warn")
            failed.append(str(exc))
            INCOMPLETE.append(f"{lo:.0f}-{hi:.0f}")
            return []
        ok = []
        for m in got:
            try:
                if lo - 5 <= float(m["start"]) < hi + 30 and not any(
                        a <= float(m["start"]) <= b or a <= float(m["end"]) <= b for a, b in skip):
                    s = _snap(m, words, cfg)
                    if s:
                        ok.append(s)
            except (KeyError, TypeError, ValueError):
                continue
        return ok

    cands = []
    with ThreadPoolExecutor(max_workers=max(1, int(par))) as pool:
        for got in pool.map(work, chunks):
            cands += got
    if not cands and chunks and len(failed) == len(chunks):
        raise RuntimeError(f"every part failed: {failed[0][:120]}")
    return cands
