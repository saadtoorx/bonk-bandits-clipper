"""Viewer clips: the GTA moments Twitch viewers clipped most in the last day.

Viewers only clip what made them react, so each one is a proven peak. For every pick we
download the clip, re-frame it 9:16, write our own captions and title bar (Gemini writes
the hook) and add the Bonk Bandits tag, so the Short is our edit, not a plain re-upload.
Uses Twitch's public site data: no Twitch key needed.
"""

import json
import re
import urllib.request


class Skip(Exception):
    """Not made. remember=True: never try this clip again; False: try again next run."""

    def __init__(self, why, remember=True):
        super().__init__(why)
        self.remember = remember

from . import render, safety, scan
from .find import TWITCH_GQL, TWITCH_WEB_CLIENT
from .util import log, pcm, probe, run, slugify

HOOK_PROMPT = """You write the title bar and post caption for a YouTube Short cut from a \
Twitch clip of {streamer} playing GTA 6 (Grand Theft Auto VI). Viewers clipped it and \
titled it "{title}"; it has {views:,} views on Twitch.

Transcript of the clip (seconds from its start):
{transcript}

Return ONLY a JSON array with one object, no prose:
[{{"keep": true, "start": 0.0, "end": {dur:.1f}, "kind": "reaction",
  "hook_text": "XQC finds the GTA 6 SECRET room 😭",
  "caption": "a post caption that drives comments, under 150 chars",
  "hashtags": ["#gta6", "#gtavi", "#{tag}"], "score": 80,
  "reason": "one sentence"}}]

start/end: trim dead air at the start or end, keep the payoff, {min_d}-{max_d} s if the \
clip allows (never longer than {dur:.1f}). kind is one of first_reaction, discovery, \
reaction, funny, take. hook_text: 4-12 words, casual, name the streamer, CAPITALISE the 2-3 \
words carrying the drama, tease the payoff, a 😭 or 💀 only when it's funny. Write \
hook_text and caption in English, or in Roman Hindi (Hindi in Latin letters, like "bhai \
ye kya ho gaya") if the clip is Hindi; never in Devanagari or any other script. score 1-100: how well it will hold attention as a Short; be harsh.
keep: false if the clip is not in English or Hindi, has nudity, sexual content, strip clubs or \
sexual jokes, or has no real payoff (nothing happens, an inside joke, a menu, chat \
reading, someone just talking). Only true when a stranger scrolling Shorts would stop."""


def _gql(q, variables):
    body = json.dumps({"query": q, "variables": variables}).encode()
    req = urllib.request.Request(TWITCH_GQL, data=body, method="POST", headers={
        "Client-Id": TWITCH_WEB_CLIENT, "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode())
    if data.get("errors"):
        raise RuntimeError(str(data["errors"][0].get("message"))[:160])
    return data.get("data") or {}


def top_clips(cfg):
    """Most-viewed GTA clips on Twitch from the chosen period, biggest first, with each
    streamer's channel language where Twitch gives it."""
    period = cfg.get("viewer_clips_period", "LAST_WEEK")
    out = {}
    for lang_field in (" broadcastSettings { language }", ""):
        q = ('query($name: String!, $n: Int!) { game(name: $name) { clips(first: $n, '
             f'criteria: {{period: {period}, sort: VIEWS_DESC}}) {{ edges {{ node {{ slug title '
             f'viewCount durationSeconds language broadcaster {{ login displayName{lang_field} }} }} }} }} }} }}')
        try:
            data = _gql(q, {"name": cfg["game"], "n": 100})
            break
        except RuntimeError as exc:
            if "language" not in str(exc) and "broadcastSettings" not in str(exc):
                raise
            q = q.replace(" language broadcaster", " broadcaster")
            try:
                data = _gql(q, {"name": cfg["game"], "n": 100})
                break
            except RuntimeError as exc2:
                if "broadcastSettings" not in str(exc2) or not lang_field:
                    raise
    game = data.get("game")
    if not game:
        raise RuntimeError(f"no Twitch category called '{cfg['game']}'")
    for e in ((game.get("clips") or {}).get("edges") or []):
        n = e.get("node") or {}
        b = n.get("broadcaster") or {}
        n["_lang"] = n.get("language") or ((b.get("broadcastSettings") or {}).get("language"))
        out[n.get("slug")] = n
    return sorted(out.values(), key=lambda c: -(c.get("viewCount") or 0))


def choose(clips, cfg, seen):
    """Skip clips already made, too short or too small; at most N per streamer."""
    per, out, why = {}, [], {}

    def no(reason):
        why[reason] = why.get(reason, 0) + 1

    for c in clips:
        b = c.get("broadcaster") or {}
        login = (b.get("login") or "").lower()
        if not c.get("slug") or not login or c["slug"] in seen:
            continue
        if (c.get("viewCount") or 0) < cfg.get("viewer_clips_min_views", 500):
            no(f"under {cfg.get('viewer_clips_min_views', 500):,} views")
            continue
        if not safety.allowed(c.get("_lang"), cfg):
            no("not English or Hindi")
            continue
        if safety.unsafe(c.get("title")):
            no("title not clean")
            continue
        if (c.get("durationSeconds") or 0) < cfg.get("viewer_clips_min_seconds", 10):
            continue
        if per.get(login, 0) >= cfg.get("viewer_clips_per_streamer", 2):
            continue
        per[login] = per.get(login, 0) + 1
        out.append(c)
        if len(out) >= cfg.get("viewer_clips_per_run", 6):
            break
    if why:
        log("viewer clips left out: " + ", ".join(f"{n} {r}" for r, n in why.items()), "info")
    return out


def _hook(c, words, dur, cfg):
    """Gemini writes the hook and trims; falls back to the viewer's own title."""
    from . import moments
    name = (c.get("broadcaster") or {}).get("displayName") or c["broadcaster"]["login"]
    base = {"start": 0.0, "end": dur, "kind": "reaction", "score": 70,
            "hook_text": f"{name}: {c.get('title') or 'GTA 6'}"[:80],
            "caption": c.get("title") or "", "hashtags": ["#gta6", "#gtavi", "#shorts"],
            "reason": "viewers clipped it", "picker": "viewer-clip"}
    lines, cur, t0 = [], [], None
    for w in words:
        t0 = w["s"] if t0 is None else t0
        cur.append(w["w"])
        if w["e"] - t0 >= 6:
            lines.append(f"[{t0:.1f}] {' '.join(cur)}")
            cur, t0 = [], None
    if cur:
        lines.append(f"[{t0:.1f}] {' '.join(cur)}")
    prompt = HOOK_PROMPT.format(
        streamer=name, title=c.get("title") or "", views=c.get("viewCount") or 0,
        transcript="\n".join(lines) or "(no speech)", dur=dur,
        tag=re.sub(r"[^a-z0-9]", "", name.lower()) or "twitch",
        min_d=cfg["min_duration"], max_d=cfg["max_duration"])
    try:
        got = moments._parse(moments._ask_gemini(prompt, cfg))
    except Exception as exc:  # Gemini busy or out: try this clip again next run
        raise Skip(f"Gemini couldn't judge it ({str(exc)[:100]})", remember=False) from exc
    if not got:
        raise Skip("Gemini's answer wasn't readable", remember=False)
    g = got[0]
    if g.get("keep") is False:
        raise Skip(f"Gemini says skip: {str(g.get('reason') or '')[:120]}")
    try:
        if int(g.get("score") or 0) < cfg.get("viewer_clips_min_score", 70):
            raise Skip(f"Gemini scored it {g.get('score')}, under {cfg.get('viewer_clips_min_score', 70)}")
    except (TypeError, ValueError):
        pass
    try:
        start = min(max(float(g.get("start", 0.0)), 0.0), max(0.0, dur - 5))
        end = min(max(float(g.get("end", dur)), start + 5), dur)
    except (TypeError, ValueError):
        start, end = 0.0, dur
    m = dict(base, start=start, end=end)
    for k in ("kind", "hook_text", "caption", "hashtags", "score", "reason"):
        if g.get(k) not in (None, ""):
            m[k] = g[k]
    return m


def make(c, index, workdir, outdir, cfg):
    """Download one viewer clip and turn it into a finished Short. Returns render's dict."""
    url = f"https://clips.twitch.tv/{c['slug']}"
    src = workdir / f"vc_{index:02d}.mp4"
    run(["yt-dlp", "--no-warnings", "-q", "-f", "best[height<=1080]/best", "-o", str(src), url],
        timeout=600)
    info = probe(src)
    if not info["width"]:
        raise RuntimeError("the clip has no picture")
    dur = float(info["duration"] or c.get("durationSeconds") or 0)
    words, lang = scan.words_from(cfg["caption_model"], pcm(src, 16000), None)
    said = " ".join(w["w"] for w in words)
    if words and not safety.allowed(lang, cfg):
        raise Skip(f"speech is in '{lang}', not English or Hindi")
    bad = safety.unsafe(said)
    if bad:
        raise Skip(f"transcript has '{bad}'")
    m = _hook(c, safety.romanize_words(words, lang), dur, cfg)
    for k in ("hook_text", "caption"):
        m[k] = safety.roman_hindi(m.get(k) or "")
    bad = safety.unsafe(m.get("hook_text"), m.get("caption"))
    if bad:
        raise Skip(f"hook or caption has '{bad}'")
    start, end = m["start"], m["end"]
    words = [dict(w, s=round(w["s"] - start, 2), e=round(w["e"] - start, 2))
             for w in safety.romanize_words(words, lang) if start <= w["s"] < end]
    name = f"{index:02d}_{slugify(m.get('hook_text') or c['slug'])}"
    from . import layout
    p = {"index": index, "name": name, "moment": m, "part": src, "info": info,
         "offset": start, "dur": end - start, "words": words,
         "analysis": layout.analyze(src, start, end, info)}
    known = {}
    render.learn(p, cfg, known)
    out = render.finish(p, outdir, workdir, cfg, known)
    out["picker"] = "viewer-clip"
    out["language"] = lang
    return out
