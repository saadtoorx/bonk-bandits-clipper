"""Bonk Bandits cloud clipper. GitHub Actions runs this on GitHub's computers on a
schedule; nothing is downloaded or saved on your laptop.

  python -m cloud.main clip    find GTA 6 streams, make Shorts, save them to your gaming Drive
  python -m cloud.main post    schedule the next approved Shorts on YouTube (or list them for Studio)
  python -m cloud.main check   test every connection and say what's missing

The clipping itself is your gta6-clipper skill (folder clipper/), unchanged except for:
cloud folders, Linux fonts, and a picker that falls back from Claude to Gemini to "signals"
(no AI) so a run never fails just because an AI limit was hit.
"""

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("GTA6_CONFIG", str(ROOT / "config.json"))
os.environ.setdefault("GTA6_WATCHLIST", str(ROOT / "streamers.txt"))
os.environ.setdefault("GTA6_HOME", str(Path(tempfile.gettempdir()) / "gta6-clips"))
sys.path.insert(0, str(ROOT))

from clipper import config, fetch, find, moments, render, safety, scan, viewer_clips  # noqa: E402
from clipper.util import Timer, hhmmss, log, minutes, probe, set_tag, slugify  # noqa: E402
from clipper.util import pcm as scan_pcm  # noqa: E402
from cloud import gdrive  # noqa: E402

STATE = ROOT / "state" / "state.json"
UTC = dt.timezone.utc


class Skip(Exception):
    pass


# ---------------------------------------------------------------- state (committed to the repo)

def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"streams": {}, "runs": []}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    state["runs"] = state.get("runs", [])[-30:]
    STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def stream_key(url):
    if fetch.is_local(url):
        return "drive:" + slugify(Path(url).stem, 40)
    m = re.search(r"twitch\.tv/videos/(\d+)", url)
    if m:
        return f"twitch:{m.group(1)}"
    m = re.search(r"(?:v=|youtu\.be/|/live/)([A-Za-z0-9_-]{11})", url)
    if m:
        return f"youtube:{m.group(1)}"
    return re.sub(r"[^A-Za-z0-9_-]", "_", url.split("://")[-1])[-80:]


def now():
    return dt.datetime.now(UTC)


# ---------------------------------------------------------------- clip

def claude_today(state):
    """How many streams Claude was asked about today (UTC); resets each day."""
    use = state.get("claude_use") or {}
    return use.get("streams", 0) if use.get("day") == now().date().isoformat() else 0


def capped(cfg, state):
    """cfg for the next stream: Claude left out once today's claude_streams_per_day is used."""
    if claude_today(state) >= int(cfg.get("claude_streams_per_day", 3)):
        return dict(cfg, _no_claude=True)
    return cfg


def note_claude(state, before):
    asked = len(moments.CLAUDE_STREAMS) - before
    if asked > 0:
        state["claude_use"] = {"day": now().date().isoformat(), "streams": claude_today(state) + asked}


def one_stream(url, cfg, done_until, from_start=False):
    """Your skill's one_stream(), but it only clips the part of the stream not clipped yet."""
    timer = Timer()
    args = fetch.base_args(url)
    work = config.HOME / "work" / stream_key(url).replace(":", "_")
    work.mkdir(parents=True, exist_ok=True)
    with timer.stage("look up"):
        info = fetch.info(url, args, work)
    set_tag(info["name"][:18])
    # A stream that is still live keeps growing, and its download never finishes;
    # it gets clipped on a later run, once it has ended.
    if info.get("is_live") or info.get("live_status") == "is_live":
        raise Skip("still live, will clip it after the stream ends")
    bad = safety.unsafe(info.get("title"))
    if bad:
        raise Skip(f"title has '{bad}'")
    if info.get("duration") and done_until and not from_start and \
            info["duration"] - float(done_until) < cfg["min_new_minutes"] * 60:
        raise Skip(f"only {minutes(info['duration'] - float(done_until))} new since last run")
    longest = float(cfg["max_stream_hours"]) * 3600
    if (info.get("duration") or 0) > longest:
        raise Skip(f"{minutes(info['duration'])} long, over max_stream_hours ({cfg['max_stream_hours']} h)")
    with timer.stage("download audio"):
        try:
            audio = fetch.audio(url, args, work, timeout=int(cfg["audio_timeout_minutes"]) * 60)
        except subprocess.TimeoutExpired:
            raise Skip(f"audio download took over {cfg['audio_timeout_minutes']} min, skipped this run")
    length = probe(audio)["duration"]
    if from_start:   # your own files: from the start, up to max_hours_per_stream a run
        lo = float(done_until or 0)
        hi = min(length, lo + cfg["max_hours_per_stream"] * 3600)
    else:
        lo = max(float(done_until or 0), length - cfg["max_hours_per_stream"] * 3600, 0.0)
        hi = length
    if hi - lo < (60 if from_start else cfg["min_new_minutes"] * 60):
        audio.unlink(missing_ok=True)
        raise Skip(f"only {minutes(hi - lo)} new since last run")
    sample = min(lo + 600, max(lo, hi - 120))
    try:
        _, lang = scan.words_from("tiny", scan_pcm(audio, sample, 120), None)
    except Exception:
        lang = None
    if not safety.allowed(lang, cfg):
        audio.unlink(missing_ok=True)
        raise Skip(f"speech is in '{lang}', not English or Hindi")
    log(f"{info['title'][:70]} · clipping {hhmmss(lo)}-{hhmmss(hi)} of {minutes(length)}", "ok")
    pick_dir = work / f"part_{int(lo)}_{int(hi)}"
    pick_dir.mkdir(exist_ok=True)
    stream = {"name": info["name"], "title": info["title"], "url": url}
    with timer.stage("listen"):
        heard = scan.transcript(audio, lo, hi, pick_dir, cfg)
        loud = scan.relative(scan.loudness(audio, work))
        chat = scan.chat_rate(url, args, work, cfg, info, lo, hi)
    with timer.stage("pick"):
        try:
            picked = moments.find(heard, loud, chat, pick_dir, cfg, stream)
        except moments.NoPicker as exc:
            raise Skip(f"no AI picker ({exc}); these hours wait for a later run")
        except RuntimeError as exc:
            log(str(exc), "warn")
            if "nothing strong enough" not in str(exc):
                moments.INCOMPLETE.append(str(exc)[:60])
            picked = []
    # Claude's final pick is the judge; the score floor only filters Gemini-only picks.
    kept = [m for m in picked if m.get("picker") == "claude"
            or int(m.get("score") or 0) >= cfg["min_score"]]
    if len(kept) < len(picked):
        log(f"{len(picked) - len(kept)} pick(s) dropped: score under {cfg['min_score']}", "info")
    picked = kept
    clean = [m for m in picked if not safety.unsafe(m.get("hook_text"), m.get("caption"), m.get("title"))]
    if len(clean) < len(picked):
        log(f"{len(picked) - len(clean)} pick(s) dropped: not clean", "info")
    picked = clean

    outdir = config.HOME / "out" / f"{slugify(info['name'], 24)}__{int(lo)}"
    outdir.mkdir(parents=True, exist_ok=True)
    made, ready, known = [], [], {}
    with timer.stage("make clips"):
        for i, m in enumerate(picked, 1):
            try:
                ready.append(render.prepare(url, args, audio, m, i, pick_dir, cfg,
                                            heard.get("language")))
            except Exception as exc:
                log(f"[clip {i}] failed: {str(exc)[:300]}", "err")
        for p in ready:
            render.learn(p, cfg, known)
        for p in ready:
            try:
                c = render.finish(p, outdir, pick_dir, cfg, known)
                c["picker"] = p["moment"].get("picker")
                made.append(c)
            except Exception as exc:
                log(f"[clip {p['index']}] failed: {str(exc)[:300]}", "err")
    audio.unlink(missing_ok=True)
    log(f"{minutes(hi - lo)} of stream -> {len(made)} clip(s) in {minutes(timer.total())}", "ok")
    set_tag("")
    return info, made, outdir, lo, hi


def clip(opts):
    cfg = config.load()
    state = load_state()
    started = time.time()
    if not gdrive.env_ok() and not opts.local:
        raise SystemExit("Google Drive isn't connected yet (SETUP.md step 3). "
                         "Use --local to test without Drive.")
    drive = gdrive.folders(cfg) if not opts.local else None
    target = drive and (drive["approved"] if cfg["auto_approve"] else drive["review"])

    log(f"Claude used for {claude_today(state)} of {cfg.get('claude_streams_per_day', 3)} "
        "stream(s) allowed today", "info")
    ok, why = moments.ready(capped(cfg, state))
    if not ok:
        log("No clips this run: " + why + ". Streams wait for a later run.", "warn")
        state.setdefault("runs", []).append({"at": now().isoformat(timespec="seconds"),
                                             "streams": 0, "clips": 0, "note": "no AI picker"})
        save_state(state)
        return

    total_clips = 0
    if not opts.urls and drive:
        total_clips += raw_run(cfg, state, drive, target)
        log(f"Claude requests this run: {len(moments.CLAUDE_CALLS)}"
            + (f" (cap {cfg['claude_max_calls_per_run']})" if cfg.get("claude_max_calls_per_run") else ""), "info")
    if not opts.urls and cfg.get("raw_only"):
        log("raw_only is on: only your streams in \"0 Raw streams\" are clipped, no Twitch", "info")
        state.setdefault("runs", []).append({"at": now().isoformat(timespec="seconds"),
                                             "streams": 0, "clips": total_clips, "note": "raw only"})
        save_state(state)
        log(f"done: {total_clips} clip(s) from your streams in {minutes(time.time() - started)}", "ok")
        return
    if not opts.urls and "twitch_clips" in (cfg.get("sources") or []):
        total_clips += viewer_run(cfg, state, drive, target)

    queue = [{"url": u} for u in opts.urls]
    if not queue and cfg.get("streams_per_run", 0) > 0:
        log("finding GTA 6 streams...", "step")
        queue = find.find(cfg, limit=cfg["streams_per_run"] * 4)
        for i, s in enumerate(queue, 1):
            print(f"  {i}. {s['name'][:22]:22} {s['views']:>10,} · {s['title'][:60]} ({s['source']})")
    if not queue and cfg.get("streams_per_run", 0) > 0:
        log("no GTA streams found right now (live lookup and streamers.txt)", "warn")

    done = 0
    for s in queue:
        if done >= cfg["streams_per_run"]:
            break
        if (time.time() - started) / 60 > cfg["run_budget_minutes"]:
            log("time budget for this run used up; the rest waits for the next run", "warn")
            break
        if moments.GEMINI_OUT:
            log("Gemini's free limit is used up for now; the streams wait for the next run", "warn")
            break
        url = s["url"]
        key = stream_key(url)
        mem = state["streams"].get(key, {})
        before = len(moments.CLAUDE_STREAMS)
        try:
            try:
                info, made, outdir, lo, hi = one_stream(url, capped(cfg, state), mem.get("done_until"))
            finally:
                note_claude(state, before)
        except Skip as exc:
            log(f"{s.get('name') or url}: skipped, {exc}", "info")
            continue
        except Exception as exc:
            msg = str(exc)
            if "confirm" in msg and "bot" in msg:
                msg = ("YouTube blocked GitHub's server (\"confirm you're not a bot\"). "
                       "Keep YouTube off in config.json sources, or add a cookies file (SETUP.md).")
            log(f"{url}: {msg[:400]}", "err")
            mem["last_error"] = msg[:200]
            state["streams"][key] = mem
            save_state(state)
            continue
        done += 1
        for c in made:
            meta = {"hook_text": c["hook_text"], "caption": c.get("caption") or "",
                    "hashtags": c.get("hashtags") or [], "score": c.get("score"),
                    "kind": c.get("kind"), "duration": c.get("duration"),
                    "streamer": info["name"], "stream_title": info["title"], "stream_url": url,
                    "stream_at": hhmmss(c["stream_start"]), "picker": c.get("picker"),
                    "peak": c.get("peak") or "", "action": c.get("action"),
                    "low_action": bool(c.get("low_action")),
                    "made": now().isoformat(timespec="seconds")}
            if drive:
                tag = "[Gemini only] " if c.get("picker") == "gemini-only" else ""
                name = f"{c.get('score') or 0} {tag}{info['name'][:20]} - {clean_title(c['hook_text'])[:60]}.mp4"
                tmp = outdir / name
                (outdir / c["file"]).rename(tmp)
                gdrive.upload(tmp, target, json.dumps(meta, ensure_ascii=False),
                              {"score": meta["score"], "streamer": info["name"][:40]})
                tmp.unlink(missing_ok=True)
                log(f"  saved to Drive: {name}", "ok")
            total_clips += 1
        if drive:
            shutil.rmtree(outdir, ignore_errors=True)
        mem.update(done_until=round(hi), name=info["name"], title=info["title"][:80],
                   last_clipped=now().isoformat(timespec="seconds"), last_error=None)
        mem["clips"] = mem.get("clips", 0) + len(made)
        state["streams"][key] = mem
        save_state(state)

    state.setdefault("runs", []).append({"at": now().isoformat(timespec="seconds"),
                                         "streams": done, "clips": total_clips})
    save_state(state)
    log(f"done: {total_clips} clip(s) from {done} stream(s) in {minutes(time.time() - started)}", "ok")


VIDEO_EXT = (".mp4", ".mkv", ".mov", ".webm", ".ts", ".flv", ".m4v", ".avi")


ON_SCREEN_RULES = (
    "This is a stream file the channel owner chose. His order: FIRST find the peak moments, "
    "THEN look for action. A peak moment is something extraordinary with a payoff in the "
    "clip: a plan going badly wrong, a ridiculous fail, a crazy idea the streamer tries "
    "himself, a near miss, a twist or an absurd result. Search the transcript for those "
    "first. Then, for each peak, look for action in or right around it (shooting, firing, "
    "fighting, a police chase, crashes, explosions) and set start and end so the clip "
    "includes that action where there is some. A peak with action beats a peak without it; "
    "plain action with no peak is never a pick ('just simple action scenes with nothing "
    "extraordinary', in his words). Mark down hard: scripted mission scenes where the game's "
    "characters do the talking (NPC dialogue, orders, cutscenes) and routine mission "
    "shootouts, bank jobs and getaways where nothing goes wrong. KEPT: Speed dies in a "
    "mission from a single shot to the foot; Speed ties a stolen safe to his truck and drags "
    "it through traffic with cops behind him. JUNK: a mission drive-by shootout, a mission "
    "bank robbery with hostages, a mission motorbike getaway, a mission cartel ambush, riding "
    "bikes through a mall to rob it. [LOUD] or [CHAT] marks and yelling are never a reason "
    "on their own. No gore close-ups.")


def raw_run(cfg, state, drive, target):
    """Streams you put in Drive's "0 Raw streams" folder. Each run makes one pass over each
    part (name order), skipping time already clipped. A part is used up after
    raw_empty_passes passes in a row find nothing good; once every part in the folder is
    used up, they all go to Drive's trash and state.json raw_status says so."""
    good, _ = gdrive.can_read_yours()
    if not good:
        log("\"0 Raw streams\" can't be read yet: the Drive key only sees the clipper's own "
            "files. Make a new Drive key with the full Drive permission (SETUP.md step 3b).", "warn")
        return 0
    files = [f for f in gdrive.list_folder(drive["raw"])
             if f.get("name", "").lower().endswith(VIDEO_EXT) or
             (f.get("mimeType") or "").startswith("video/")]
    raw_state = state.setdefault("raw", {})
    if not files:
        log("no streams waiting in \"0 Raw streams\"", "info")
        _raw_status(state, [])
        return 0
    files.sort(key=lambda f: _natural(f.get("name", "")))   # part 0, part 1, part 2...
    made_total, passes = 0, 0
    for f in files:
        mem = raw_state.get(f["id"], {})
        if mem.get("skipped") or mem.get("exhausted"):
            continue
        if passes >= cfg.get("raw_streams_per_run", 2):
            break
        if moments.GEMINI_OUT and not moments.claude_ok(cfg):
            break
        size_gb = int(f.get("size") or 0) / 1e9
        free_gb = shutil.disk_usage(config.HOME.parent if config.HOME.parent.exists() else "/").free / 1e9
        if size_gb > free_gb - 4:
            log(f"{f['name']}: {size_gb:.1f} GB is too big for the free disk here "
                f"({free_gb:.0f} GB); skipped", "warn")
            continue
        work = config.HOME / "raw"
        work.mkdir(parents=True, exist_ok=True)
        local = work / re.sub(r"[^\w .()\-]", "_", f["name"])
        clipped = mem.get("clipped") or []
        log(f"your stream {f['name']} ({size_gb:.1f} GB), pass {mem.get('passes', 0) + 1}, "
            f"{len(clipped)} moment(s) already clipped: downloading from Drive...", "step")
        pcfg = dict(cfg, _video_file=str(local), _exclude=clipped, _extra_rules=ON_SCREEN_RULES,
                    chunk_minutes=cfg.get("raw_chunk_minutes", 60),
                    _skip_transcript=mem.get("passes", 0) >= int(cfg.get("transcript_passes_max", 99)))
        before = len(moments.CLAUDE_STREAMS)
        moments.INCOMPLETE.clear()
        try:
            gdrive.download(f["id"], local)
            info, made, outdir, lo, hi = one_stream(str(local), pcfg, mem.get("next_from", 0),
                                                    from_start=True)
        except Skip as exc:
            log(f"{f['name']}: skipped, {exc}", "info")
            local.unlink(missing_ok=True)
            if "not English" in str(exc) or "title has" in str(exc):
                raw_state[f["id"]] = dict(mem, skipped=str(exc)[:120], name=f["name"])
                save_state(state)
            continue      # AI busy or out: this pass doesn't count
        except Exception as exc:
            log(f"{f['name']}: {str(exc)[:300]}", "err")
            local.unlink(missing_ok=True)
            mem["last_error"] = str(exc)[:200]
            raw_state[f["id"]] = mem
            continue
        finally:
            note_claude(state, before)
            shutil.rmtree(local.parent / "frames", ignore_errors=True)
        local.unlink(missing_ok=True)
        passes += 1
        for c in made:
            meta = {"hook_text": c["hook_text"], "caption": c.get("caption") or "",
                    "hashtags": c.get("hashtags") or [], "score": c.get("score"),
                    "kind": c.get("kind"), "duration": c.get("duration"),
                    "streamer": info["name"], "stream_title": info["title"],
                    "stream_url": "Drive: 0 Raw streams/" + f["name"],
                    "stream_at": hhmmss(c["stream_start"]), "picker": c.get("picker"),
                    "peak": c.get("peak") or "", "action": c.get("action"),
                    "low_action": bool(c.get("low_action")),
                    "made": now().isoformat(timespec="seconds")}
            name = f"{c.get('score') or 0} {info['name'][:20]} - {clean_title(c['hook_text'])[:60]}.mp4"
            tmp = outdir / name
            (outdir / c["file"]).rename(tmp)
            gdrive.upload(tmp, target, json.dumps(meta, ensure_ascii=False),
                          {"score": meta["score"], "streamer": info["name"][:40]})
            tmp.unlink(missing_ok=True)
            log(f"  saved to Drive: {name}", "ok")
            clipped.append([round(c["stream_start"], 1), round(c["stream_end"], 1)])
            made_total += 1
        shutil.rmtree(outdir, ignore_errors=True)
        whole = hi >= info["duration"] - 60
        judged = not moments.INCOMPLETE
        if made:
            empty = 0
        elif judged and not cfg.get("count_empty_passes", True):
            empty = mem.get("empty_passes", 0)
            log(f"  {f['name']}: nothing good enough this run; count_empty_passes is off, "
                "so it doesn't count toward used up", "info")
        elif judged:
            empty = mem.get("empty_passes", 0) + 1
        else:   # some of it wasn't read (AI busy or out): this pass doesn't count
            empty = mem.get("empty_passes", 0)
            log(f"  {f['name']}: nothing made, but {len(moments.INCOMPLETE)} part(s) weren't "
                "judged; not counted as an empty pass", "info")
        mem.update(name=f["name"], clipped=clipped, passes=mem.get("passes", 0) + 1,
                   empty_passes=empty,
                   next_from=(0 if whole else round(hi)) if judged else mem.get("next_from", 0),
                   clips=mem.get("clips", 0) + len(made), last_error=None,
                   last_pass=now().isoformat(timespec="seconds"))
        if empty >= cfg.get("raw_empty_passes", 2) and whole:
            mem["exhausted"] = now().isoformat(timespec="seconds")
            log(f"  {f['name']}: no good moments left after {mem['passes']} pass(es), "
                f"{mem['clips']} Short(s) in all", "ok")
        raw_state[f["id"]] = mem
        save_state(state)
    left = [f for f in files if not (raw_state.get(f["id"]) or {}).get("exhausted")
            and not (raw_state.get(f["id"]) or {}).get("skipped")]
    if not left:   # every part used up: trash them all together (Saad's rule)
        for f in files:
            if (raw_state.get(f["id"]) or {}).get("exhausted") and \
                    not (raw_state.get(f["id"]) or {}).get("trashed"):
                _raw_done(f, drive, raw_state, f"{raw_state[f['id']].get('clips', 0)} clip(s)")
    _raw_status(state, files)
    return made_total


def _raw_status(state, files):
    """A plain summary for the daily check routine: waiting parts, finished parts, and
    when the folder was last fully used up (all_done_at)."""
    raw_state = state.setdefault("raw", {})
    st = state.setdefault("raw_status", {})
    waiting = [f.get("name") for f in files
               if not (raw_state.get(f["id"]) or {}).get("exhausted")
               and not (raw_state.get(f["id"]) or {}).get("trashed")]
    st["waiting"] = waiting
    st["finished"] = ((st.get("finished") or []) + _FINISHED)[-20:]
    _FINISHED.clear()
    st["updated"] = now().isoformat(timespec="seconds")
    if files and not waiting:
        st["all_done_at"] = now().isoformat(timespec="seconds")
    elif waiting:
        st["all_done_at"] = None


def _raw_done(f, drive, raw_state, note):
    """The part has nothing good left: send it to Drive's trash."""
    st_note = f"{f['name']} ({note})"
    try:
        gdrive.trash(f["id"])
        log(f"  {f['name']}: used up ({note}); moved to Drive's trash", "ok")
        raw_state[f["id"]] = dict(raw_state.get(f["id"], {}), trashed=True)
    except Exception as exc:  # the key may read but not trash: remember it instead
        raw_state[f["id"]] = dict(raw_state.get(f["id"], {}), finished=True, note=note)
        log(f"  {f['name']}: used up ({note}) but couldn't be trashed: {str(exc)[:120]}", "warn")
    _FINISHED.append(st_note)


_FINISHED = []


def viewer_run(cfg, state, drive, target):
    """The GTA moments Twitch viewers clipped most in the last day, made into Shorts."""
    log("finding the GTA clips Twitch viewers made most in the last day...", "step")
    seen = state.setdefault("viewer_clips", {})
    cutoff = (now() - dt.timedelta(days=14)).isoformat()
    for k in [k for k, v in seen.items() if v < cutoff]:
        del seen[k]
    try:
        picks = viewer_clips.choose(viewer_clips.top_clips(cfg), cfg, seen)
    except Exception as exc:  # Twitch changed something: carry on with streams
        log(f"viewer clips skipped: {str(exc)[:200]}", "warn")
        return 0
    for i, c in enumerate(picks, 1):
        b = c.get("broadcaster") or {}
        print(f"  {i}. {(b.get('displayName') or b.get('login', ''))[:22]:22} "
              f"{c.get('viewCount') or 0:>8,} views · {(c.get('title') or '')[:60]}")
    if not picks:
        log("no new viewer clips with enough views right now", "warn")
        return 0
    work = config.HOME / "work" / "viewer_clips"
    outdir = config.HOME / "out" / "viewer_clips"
    work.mkdir(parents=True, exist_ok=True)
    outdir.mkdir(parents=True, exist_ok=True)
    made = 0
    for i, c in enumerate(picks, 1):
        b = c.get("broadcaster") or {}
        who = b.get("displayName") or b.get("login") or "Twitch"
        set_tag(who)
        try:
            out = viewer_clips.make(c, i, work, outdir, cfg)
        except viewer_clips.Skip as exc:
            log(f"{who}: skipped, {exc}", "info")
            if exc.remember:
                seen[c["slug"]] = now().isoformat(timespec="seconds")
            continue
        except Exception as exc:
            log(f"viewer clip {c.get('slug')}: {str(exc)[:300]}", "err")
            continue
        finally:
            set_tag("")
        url = f"https://clips.twitch.tv/{c['slug']}"
        meta = {"hook_text": out["hook_text"], "caption": out.get("caption") or "",
                "hashtags": out.get("hashtags") or [], "score": out.get("score"),
                "kind": out.get("kind"), "duration": out.get("duration"), "streamer": who,
                "stream_title": c.get("title") or "", "stream_url": url,
                "stream_at": "viewer clip", "picker": "viewer-clip",
                "twitch_clip_views": c.get("viewCount"),
                "made": now().isoformat(timespec="seconds")}
        if drive:
            name = f"{out.get('score') or 0} {who[:20]} - {clean_title(out['hook_text'])[:60]}.mp4"
            tmp = outdir / name
            (outdir / out["file"]).rename(tmp)
            gdrive.upload(tmp, target, json.dumps(meta, ensure_ascii=False),
                          {"score": meta["score"], "streamer": who[:40]})
            tmp.unlink(missing_ok=True)
            log(f"  saved to Drive: {name}", "ok")
        seen[c["slug"]] = now().isoformat(timespec="seconds")
        save_state(state)
        made += 1
    if drive:
        shutil.rmtree(outdir, ignore_errors=True)
    log(f"viewer clips: {made} Short(s) made from {len(picks)} pick(s)", "ok")
    return made


# ---------------------------------------------------------------- post

EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d]")


def yt_text(meta, name, cfg):
    """The YouTube title, description and tags a Short goes up with."""
    title = clean_title(meta.get("hook_text") or name)[:95]
    tags = meta.get("hashtags") or ["#gta6"]
    credit = ""
    if cfg.get("credit_streamer", True) and meta.get("streamer"):
        where = meta.get("stream_url") or ""
        where = "" if where.startswith("Drive:") or not where.startswith("http") else ": " + where
        credit = f"\n\nClip from {meta['streamer']}'s stream{where}"
    text = (meta.get("caption") or title) + credit + "\n\n" + " ".join(dict.fromkeys(tags + ["#shorts"]))
    return title, text, tags


def preview(opts):
    """Print the YouTube title and description each Short in "1 To review" would get."""
    cfg = config.load()
    for f in gdrive.list_folder(gdrive.folders(cfg)["review"]):
        meta = gdrive.meta_of(f)
        title, text, _ = yt_text(meta, f["name"], cfg)
        print(f"=== {f['name']}\nMADE: {meta.get('made', '')}  LENGTH: {meta.get('duration', '')} s  "
              f"FROM: {meta.get('stream_url', '')} at {meta.get('stream_at', '')}\n"
              f"PEAK: {meta.get('peak') or '-'}{'  (low on action)' if meta.get('low_action') else ''}\nTITLE: {title}\nDESCRIPTION:\n{text}\n")


def clean_title(text):
    return re.sub(r"\s+", " ", EMOJI.sub("", text or "")).strip()


def due_slots(cfg, taken):
    out = []
    today = now().date()
    for day in (today, today + dt.timedelta(days=1)):
        for hhmm in cfg["post_times_utc"]:
            h, m = (int(x) for x in hhmm.split(":"))
            when = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=UTC)
            if now() + dt.timedelta(minutes=20) < when <= now() + dt.timedelta(hours=26):
                if when.strftime("%Y-%m-%dT%H:%M") not in taken:
                    out.append(when)
    return out[: cfg["posts_per_day"]]


def post(opts):
    cfg = config.load()
    drive = gdrive.folders(cfg)
    approved = gdrive.list_folder(drive["approved"])
    scheduled = gdrive.list_folder(drive["scheduled"])
    studio = gdrive.list_folder(drive["studio"])
    taken = {(gdrive.meta_of(f).get("due") or "")[:16] for f in scheduled + studio}
    cutoff = now() - dt.timedelta(days=cfg["max_clip_age_days"])

    def fresh(f):
        made = gdrive.meta_of(f).get("made") or f.get("createdTime", "")
        try:
            return dt.datetime.fromisoformat(made.replace("Z", "+00:00")) >= cutoff
        except ValueError:
            return True

    ready = [f for f in approved if fresh(f)]
    ready.sort(key=lambda f: (-int(gdrive.meta_of(f).get("score") or 0), f.get("createdTime", "")))
    slots = due_slots(cfg, taken)
    mode = cfg["poster"]
    log(f"{len(ready)} approved clip(s) waiting, {len(slots)} free post slot(s), mode: {mode}", "step")
    from cloud import youtube_poster
    listed = []
    for when, f in zip(slots, ready):
        note = ""
        meta = gdrive.meta_of(f)
        due = when.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        title, text, tags = yt_text(meta, f["name"], cfg)
        if opts.dry_run:
            log(f"[dry run] {mode}: '{title}' at {due}", "info")
            continue
        if mode == "youtube":
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    path = gdrive.download(f["id"], Path(tmp) / "clip.mp4")
                    video_id, due = youtube_poster.post(path, title, text, tags, due, cfg)
                meta.update(posted_via="youtube", post_id=video_id, due=due)
                gdrive.move(f["id"], drive["scheduled"], drive["approved"],
                            json.dumps(meta, ensure_ascii=False))
                log(f"uploaded '{title}', YouTube publishes it at {due}", "ok")
                continue
            except youtube_poster.NoPermission as exc:
                log(f"{exc}. Putting the rest on today's Studio list instead.", "warn")
            except youtube_poster.Locked as exc:
                note = (f"YouTube already has this one as a private video (id {exc}) with no "
                        "publish time. If Studio lets you schedule it, do that; if it shows as locked, delete it and upload this file.")
                log(f"YouTube kept video {exc} private with no publish time. Check it in "
                    "YouTube Studio. Putting the rest on today's Studio list instead.", "warn")
            except (RuntimeError, SystemExit) as exc:
                log(f"YouTube upload failed: {str(exc)[:300].rstrip('.')}. Putting the rest on today's "
                    "Studio list instead.", "warn")
            mode = "studio"
        listed.append((when, f, title, text, note))
        meta.update(posted_via="studio list", due=due)
        gdrive.move(f["id"], drive["studio"], drive["approved"],
                    json.dumps(meta, ensure_ascii=False))
    if listed:
        from cloud import studio_list
        studio_list.write(listed, cfg, drive["root"])
        log(f"wrote today's Studio list with {len(listed)} Short(s) in '{cfg['drive_root']}'", "ok")
    cleanup(cfg, drive, scheduled + studio)


def cleanup(cfg, drive, scheduled):
    """Trash old clips so the free 15 GB never fills (Drive keeps trash for 30 days)."""
    def older(f, days, key):
        stamp = gdrive.meta_of(f).get(key) or f.get("createdTime", "")
        try:
            when = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return False
        return when < now() - dt.timedelta(days=days)

    gone = 0
    for f in scheduled:
        if older(f, cfg["keep_days_after_post"], "due"):
            gdrive.trash(f["id"])
            gone += 1
    for f in gdrive.list_folder(drive["review"]):
        if older(f, cfg["keep_unreviewed_days"], "made"):
            gdrive.trash(f["id"])
            gone += 1
    if gone:
        log(f"moved {gone} old clip(s) to Drive's trash", "info")


# ---------------------------------------------------------------- check

def check(opts):
    cfg = config.load()
    ok = True

    def line(good, text):
        nonlocal ok
        ok = ok and good
        print(("OK   " if good else "TODO ") + text)

    line(bool(shutil.which("ffmpeg")), "ffmpeg installed")
    from cloud import google_auth, youtube_poster

    def which(kind):
        secret = google_auth.token_secret(kind)
        return f" (using the old {secret})" if secret == google_auth.FALLBACK else ""

    # Drive token: your main gaming Gmail
    if gdrive.env_ok():
        try:
            good, _have = gdrive.scope_ok()
            if not good:
                line(False, "Drive token: no Drive permission. Make GOOGLE_REFRESH_TOKEN_DRIVE "
                            "again with drive.file, signed in as your main gaming Gmail "
                            "(SETUP.md step 3, run B)")
            else:
                gdrive.connected()
                f = gdrive.folders(cfg)
                line(True, f"Drive token{which('drive')}: folders ready under '{cfg['drive_root']}' "
                           f"({len(gdrive.list_folder(f['review']))} to review, "
                           f"{len(gdrive.list_folder(f['approved']))} approved)")
                yours, _ = gdrive.can_read_yours()
                if yours:
                    raw = sorted(gdrive.list_folder(f["raw"]), key=lambda x: x.get("createdTime", ""))
                    print(f"     '0 Raw streams' has {len(raw)} file(s), oldest first:")
                    for r in raw:
                        nm = r.get("name", "")
                        who = nm.split(" - ", 1)[0] if " - " in nm else "stream (no ' - ' in the name)"
                        print(f"       {r.get('createdTime', '')[:16]}  {int(r.get('size') or 0) / 1e9:.2f} GB  "
                              f"{nm}  -> streamer: {who}")
                line(yours, "Drive token can read '0 Raw streams' (your own uploads)" if yours else
                     "Drive token can't see files you upload to '0 Raw streams' yet: make "
                     "GOOGLE_REFRESH_TOKEN_DRIVE again with https://www.googleapis.com/auth/drive "
                     "(SETUP.md step 3b)")
        except BaseException as exc:
            line(False, f"Drive token{which('drive')}: {str(exc)[:200]}")
    else:
        miss = [k for k in google_auth.CLIENT if not os.environ.get(k)]
        miss += [] if google_auth.token_secret("drive") else ["GOOGLE_REFRESH_TOKEN_DRIVE"]
        line(False, f"Drive token: missing secret(s) {', '.join(miss)} (SETUP.md step 3)")

    # YouTube token: the Bonk Bandits channel
    if cfg["poster"] == "youtube":
        if youtube_poster.env_ok():
            try:
                have = youtube_poster.scopes()
                name = youtube_poster.channel_name() if youtube_poster.can_read(have) else None
                if not youtube_poster.can_upload(have):
                    line(False, f"YouTube token{which('youtube')}: no upload permission. Make "
                                "GOOGLE_REFRESH_TOKEN_YOUTUBE again with youtube.upload and "
                                "youtube.readonly, picking Bonk Bandits (SETUP.md step 3, run A). "
                                "Until then Shorts go on the daily Studio list")
                elif not name:
                    line(False, f"YouTube token{which('youtube')}: upload allowed, but I can't read "
                                "the channel name, so I can't confirm it's Bonk Bandits. Add "
                                "youtube.readonly and make the token again (SETUP.md step 3, run A)")
                else:
                    line(True, f"YouTube token{which('youtube')}: uploads go to channel '{name}'"
                               " (if that isn't Bonk Bandits, redo SETUP.md step 3, run A)")
            except BaseException as exc:
                line(False, f"YouTube token{which('youtube')}: {str(exc)[:200]}")
        else:
            line(False, "YouTube token: missing secret GOOGLE_REFRESH_TOKEN_YOUTUBE (SETUP.md "
                        "step 3). Until then Shorts go on the daily Studio list")
    elif cfg["poster"] == "studio":
        print("INFO poster is studio: you get a daily Studio list in Drive, nothing is uploaded")
    if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") and shutil.which("claude"):
        try:
            from clipper.util import clean_env
            out = subprocess.run(["claude", "-p", "Reply with the single word OK"], timeout=180,
                                 capture_output=True, text=True, env=clean_env())
            said = (out.stderr or out.stdout or "").strip()
            answered = "OK" in (out.stdout or "") and len(out.stdout) < 40
            if not answered and moments.is_limit(said):
                print("INFO Claude's sign-in works, but your Claude usage limit is reached (it said: "
                      + said[:160] + "). Claude only makes the final pick, at most "
                      + str(cfg.get("claude_streams_per_day", 3)) + " short request(s) a day")
            else:
                why = "" if answered else " (it said: " + said[:160] + \
                    ". Make a new token with `claude setup-token`, SETUP.md step 4)"
                line(answered, "Claude (your Pro plan) answers" + why)
        except Exception as exc:
            line(False, f"Claude: {str(exc)[:200]}")
    else:
        print("INFO Claude not connected: moments are picked by Gemini or by loudness/chat")
    if cfg.get("picker_mode") == "shortlist":
        if os.environ.get("GEMINI_API_KEY"):
            try:  # one tiny request, so a wrong key shows here and not in the morning run
                said = moments._ask_gemini("Reply with the single word OK.", cfg).strip()
                good = bool(said)
                line(good, "Gemini key works: Gemini shortlists, Claude makes the final pick"
                     if good else "Gemini key: Gemini answered with nothing")
            except Exception as exc:
                msg = re.sub(r"key=[^&\s]+", "key=***", str(exc))[:200]
                line(False, f"Gemini key: Gemini refused it ({msg}). Make a new key at "
                            "aistudio.google.com/apikey and paste it as GEMINI_API_KEY, on one line")
        else:
            line(False, "Gemini key: missing secret GEMINI_API_KEY. Gemini makes the shortlist, so "
                        "no clips are made until it's added (aistudio.google.com/apikey)")
    else:
        print(("INFO " if os.environ.get("GEMINI_API_KEY") else "INFO no ") + "Gemini key (optional backup picker)")
    tw = os.environ.get("TWITCH_CLIENT_ID") and os.environ.get("TWITCH_CLIENT_SECRET")
    print("INFO Twitch top-live list " + ("on" if tw else "off (optional, SETUP.md step 6)"))
    print(f"INFO sources: {', '.join(cfg['sources'])} · poster: {cfg['poster']} · "
          f"auto_approve: {cfg['auto_approve']} · posts/day: {cfg['posts_per_day']}")
    if not ok:
        raise SystemExit(1)


def rename_raw(opts):
    """Rename one file in "0 Raw streams" (exact current name -> new name). Touches nothing else."""
    cfg = config.load()
    raw = gdrive.folders(cfg)["raw"]
    hits = [f for f in gdrive.list_folder(raw) if f.get("name") == opts.old]
    if len(hits) != 1:
        raise SystemExit(f"expected exactly one file named '{opts.old}' in 0 Raw streams, found {len(hits)}")
    got = gdrive.rename(hits[0]["id"], opts.new)
    log(f"renamed '{opts.old}' -> '{got.get('name')}'", "ok")
    for f in sorted(gdrive.list_folder(raw), key=lambda x: _natural(x.get("name", ""))):
        print(f"  {int(f.get('size') or 0) / 1e9:.2f} GB  {f.get('name')}")


def _b64_frame(path, label):
    import base64
    print(f"FRAME-BEGIN {label}")
    data = base64.b64encode(Path(path).read_bytes()).decode()
    for i in range(0, len(data), 200):
        print("B64 " + data[i:i + 200])
    print(f"FRAME-END {label}")


def _recall(spec, raw, cfg):
    """file|start|end|label; ... : run the visual pass over each file WITHOUT telling it about
    these known good scenes, and print where they rank among its proposals. Read only."""
    from clipper import visual
    work = config.HOME / "recall"
    work.mkdir(parents=True, exist_ok=True)
    by_file = {}
    for fname, a, b, label in [j.split("|") for j in spec.split(";") if j.strip()]:
        by_file.setdefault(fname.strip(), []).append((float(a), float(b), label.strip()))
    for fname, known in sorted(by_file.items()):
        local = work / "part.mp4"
        local.unlink(missing_ok=True)
        gdrive.download(raw[fname]["id"], local)
        t0 = time.time()
        sig = visual.signals(local, cfg)
        log(f"{fname}: {len(sig)} s of video looked over in {minutes(time.time() - t0)}", "ok")
        import base64, io, numpy as np
        bio = io.BytesIO()
        np.save(bio, sig.astype(np.float16))
        data = base64.b64encode(__import__("zlib").compress(bio.getvalue(), 9)).decode()
        print(f"SIG-BEGIN {fname}")
        for i in range(0, len(data), 200):
            print("B64 " + data[i:i + 200])
        print("SIG-END")
        props = visual.propose(local, dict(cfg, visual_candidates=25), sig=sig)
        print(f"RECALL {fname}")
        for i, p in enumerate(props, 1):
            hit = [lab for a, b, lab in known if p["start"] - 10 <= b and a <= p["end"] + 10]
            print(f"  #{i:2d} {hhmmss(p['start'])}-{hhmmss(p['end'])}  {p['reason']}"
                  + (f"   <== {', '.join(hit)}" if hit else ""))
        for a, b, lab in known:
            ranks = [i for i, p in enumerate(props, 1) if p["start"] - 10 <= b and a <= p["end"] + 10]
            print(f"  {lab}: {'rank ' + str(ranks[0]) if ranks else 'NOT in top 25'}")


def _storytest(spec, raw, cfg):
    """file|start|end|label; ... : run the story scan over each stretch, with no hint of what is
    in it, and print what Gemini proposes, how many requests and tokens it took. Read only."""
    from clipper import sheets
    from clipper.util import pcm as _pcm
    work = config.HOME / "storytest"
    work.mkdir(parents=True, exist_ok=True)
    have = None
    total = {"requests": 0, "failed": 0, "prompt_tokens": 0, "total_tokens": 0, "seconds": 0.0, "video": 0}
    items = [j for j in spec.split(";") if j.strip()]
    if items and items[0].strip().startswith("model="):
        cfg = dict(cfg, gemini_model=items.pop(0).strip()[len("model="):])
        log(f"story scan with {cfg['gemini_model']}", "info")
    for fname, a, b, label in [j.split("|") for j in items]:
        fname, a, b = fname.strip(), float(a), float(b)
        local = work / "part.mp4"
        if have != fname:
            local.unlink(missing_ok=True)
            gdrive.download(raw[fname]["id"], local)
            have = fname
        t = time.time()
        words, _ = scan.words_from("base", _pcm(local, 16000, a, b - a), "en", offset=a)
        log(f"{label}: words in {minutes(time.time() - t)}", "info")
        found, st = sheets.scan(local, a, b, words, cfg)
        for k in st:
            total[k] += st[k]
        total["video"] += b - a
        print(f"STORY {label} ({hhmmss(a)}-{hhmmss(b)}): {len(found)} proposed; "
              f"{st['requests']} requests ({st['failed']} failed), {st['prompt_tokens']} prompt tokens, "
              f"{st['total_tokens']} total, {st['seconds']:.0f} s waiting")
        for m in found:
            print(f"  {hhmmss(m['start'])}-{hhmmss(m['end'])} peak {m['score']}: {m['reason']}")
    if total["video"]:
        k = 10800 / total["video"]
        print(f"STORY per 3 h part (estimate): {total['requests'] * k:.0f} requests, "
              f"{total['total_tokens'] * k:.0f} tokens, {total['seconds'] * k / 60:.0f} min waiting")


def _calibrate(spec, raw, cfg):
    """file|start|end|label; ... : put known moments through the stills check, old way and
    new way, and print a table of action and peak scores. Read only."""
    from clipper.util import pcm as _pcm
    work = config.HOME / "calibrate"
    work.mkdir(parents=True, exist_ok=True)
    items = [j.split("|") for j in spec.split(";") if j.strip()]
    by_file = {}
    for fname, a, b, label in items:
        by_file.setdefault(fname.strip(), []).append((float(a), float(b), label.strip()))
    table = []
    for fname, moms in sorted(by_file.items()):
        local = work / re.sub(r"[^\w .()\-]", "_", fname)
        for other in work.glob("*.mp4"):
            other.unlink()
        log(f"downloading {fname}...", "step")
        gdrive.download(raw[fname]["id"], local)
        short = []
        for a, b, label in moms:
            words, _ = scan.words_from("base", _pcm(local, 16000, a - 2, b - a + 8), "en", offset=a - 2)
            short.append({"start": a, "end": b, "label": label,
                          "said": " ".join(w["w"] for w in words)})
        stream = {"name": "IShowSpeed", "title": fname}
        variants = {"old (6 stills, no words)": dict(cfg, _video_file=str(local), screen_frames=6,
                                                     screen_tail=0, screen_with_words=False, _no_notes=True),
                    "new (10 stills +4 s, words)": dict(cfg, _video_file=str(local), _no_notes=True)}
        for vname, vcfg in variants.items():
            moments.GEMINI_OUT = False
            try:
                kept = moments._on_screen([dict(m) for m in short], vcfg, stream)
            except Exception as exc:
                log(f"{vname}: {str(exc)[:200]}", "err")
                continue
            keptset = {round(m["start"]) for m in kept}
            for m in short:
                table.append((vname, m["label"], round(m["start"]) in keptset))
    print("CALIBRATION (kept = passed the peak bar)")
    for row in table:
        print("  ", row)


def _inspect(spec, raw, work):
    """inspect|file|t1,t2 : print small frames (base64 in the log) of a part, to check the layout."""
    _, fname, times = spec.split("|", 2)
    local = work / "inspect.mp4"
    local.parent.mkdir(parents=True, exist_ok=True)
    gdrive.download(raw[fname.strip()]["id"], local)
    print("SIZE", probe(local)["width"], probe(local)["height"])
    for t in times.split(","):
        for tag, vf in (("full", "scale=960:-2"), ("cam", "crop=760:620:0:300")):
            out = work / f"i_{tag}_{t}.jpg"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", t, "-i", str(local), "-frames:v", "1",
                            "-vf", vf, "-q:v", "5", str(out)])
            if out.exists():
                _b64_frame(out, f"{tag}_{t}")


def rerender(opts):
    """Make Shorts again from parts in "0 Raw streams" with the current look.
    opts.jobs: "file|start|end|words in the old Short's name; ..." The old Short in
    "1 To review" with those words is replaced (its caption and details are kept, the old
    file goes to Drive's trash). opts.trash: words of Shorts in "1 To review" to trash.
    A frame of each new Short goes to $FRAMES_DIR for checking. Clipped memory is unchanged."""
    cfg = config.load()
    if opts.layout:
        cfg["layout"] = opts.layout
    drive = gdrive.folders(cfg)
    review = gdrive.list_folder(drive["review"])
    for words in [w.strip() for w in (opts.trash or "").split(";") if w.strip()]:
        exact = words.lower().endswith(".mp4")   # a full file name: that file only
        for x in review:
            name = x.get("name", "").lower()
            if (name == words.lower()) if exact else (words.lower() in name):
                gdrive.trash(x["id"])
                log(f"moved to Drive's trash: {x['name']}", "ok")
    if opts.jobs.strip() == "none":
        return
    raw = {x["name"]: x for x in gdrive.list_folder(drive["raw"])}
    if opts.jobs.startswith("approve|"):
        # approve|words;words : move those Shorts from "1 To review" to "2 Approved"
        for words in [w.strip() for w in opts.jobs[8:].split(";") if w.strip()]:
            hits = [x for x in review if words.lower() in x.get("name", "").lower()]
            if len(hits) != 1:
                log(f"'{words}': {len(hits)} Shorts match in \"1 To review\", none moved", "err")
                continue
            gdrive.move(hits[0]["id"], drive["approved"], drive["review"])
            log(f"moved to \"2 Approved\": {hits[0]['name']}", "ok")
        return
    if opts.jobs.startswith("frames|"):
        # frames|words;words : print 2 small frames of those Shorts in "1 To review" (read only)
        work = config.HOME / "frames_check"
        work.mkdir(parents=True, exist_ok=True)
        for n, words in enumerate([w.strip() for w in opts.jobs[7:].split(";") if w.strip()], 1):
            hit = next((x for x in review if words.lower() in x.get("name", "").lower()), None)
            if not hit:
                log(f"'{words}': not in \"1 To review\"", "err")
                continue
            local = gdrive.download(hit["id"], work / f"s{n}.mp4")
            dur = probe(local)["duration"]
            for k, frac in enumerate((0.3, 0.7)):
                shot = work / f"s{n}_{k}.jpg"
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{dur * frac:.1f}", "-i", str(local),
                                "-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "5", str(shot)])
                if shot.exists():
                    _b64_frame(shot, f"s{n}_{k}")
        return
    if opts.jobs.startswith("recall|"):
        _recall(opts.jobs[len("recall|"):], raw, cfg)
        return
    if opts.jobs.startswith("story|"):
        _storytest(opts.jobs[len("story|"):], raw, cfg)
        return
    if opts.jobs.startswith("calibrate|"):
        _calibrate(opts.jobs[len("calibrate|"):], raw, cfg)
        return
    if opts.jobs.startswith("inspect|"):
        _inspect(opts.jobs, raw, config.HOME / "rerender")
        return
    frames = Path(os.environ.get("FRAMES_DIR") or (config.HOME / "frames"))
    frames.mkdir(parents=True, exist_ok=True)
    jobs = [j.split("|") for j in opts.jobs.split(";") if j.strip()]
    work = config.HOME / "rerender"
    for n, (fname, start, end, words) in enumerate(sorted(jobs), 1):
        fname, words = fname.strip(), words.strip()
        old = next((x for x in review if words.lower() in x.get("name", "").lower()), None)
        if fname not in raw:
            log(f"no file called {fname!r} in \"0 Raw streams\"", "err")
            continue
        meta = gdrive.meta_of(old) if old else {}
        hook = meta.get("hook_text") or words
        local = work / re.sub(r"[^\w .()\-]", "_", fname)
        local.parent.mkdir(parents=True, exist_ok=True)
        if not local.exists():
            for other in local.parent.glob("*.mp4"):
                other.unlink()
            for other in local.parent.glob("audio.*"):
                other.unlink()
            log(f"downloading {fname} from Drive...", "step")
            gdrive.download(raw[fname]["id"], local)
        url, args = str(local), []
        info = fetch.info(url, args, work)
        audio = fetch.audio(url, args, work)
        m = {"start": float(start), "end": float(end), "hook_text": hook, "title": hook,
             "caption": meta.get("caption") or "", "score": meta.get("score") or 0,
             "kind": meta.get("kind") or "action", "hashtags": meta.get("hashtags") or []}
        pdir = work / f"clip{n}"
        pdir.mkdir(exist_ok=True)
        p = render.prepare(url, args, audio, m, n, pdir, cfg, "en")
        known = {}
        render.learn(p, cfg, known)
        outdir = pdir / "out"
        outdir.mkdir(exist_ok=True)
        c = render.finish(p, outdir, pdir, cfg, known)
        name = old["name"] if old else f"{m['score']} {info['name'][:20]} - {clean_title(hook)[:60]}.mp4"
        tmp = outdir / name
        (outdir / c["file"]).rename(tmp)
        shot = frames / f"{n}_{slugify(hook, 30)}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{c.get('duration', 20) / 2:.1f}", "-i", str(tmp),
                        "-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "5", str(shot)])
        if shot.exists():
            _b64_frame(shot, f"short{n}")
        meta = dict(meta, remade=now().isoformat(timespec="seconds"), layout=c.get("layout"))
        gdrive.upload(tmp, drive["review"], json.dumps(meta, ensure_ascii=False),
                      dict((old or {}).get("appProperties") or {}, streamer=info["name"][:40]))
        if old:
            gdrive.trash(old["id"])
        log(f"saved to Drive: {name}" + (" (old one to trash)" if old else ""), "ok")


def trash_review(opts):
    """Move Shorts in "1 To review" to Drive's trash, except those from --keep streamer(s)."""
    cfg = config.load()
    review = gdrive.folders(cfg)["review"]
    keep = [k.lower() for k in opts.keep]
    gone, kept = 0, []
    for f in gdrive.list_folder(review):
        who = (gdrive.meta_of(f).get("streamer") or (f.get("appProperties") or {}).get("streamer") or "")
        if any(k in who.lower() or k in f.get("name", "").lower() for k in keep):
            kept.append(f.get("name"))
            continue
        gdrive.trash(f["id"])
        gone += 1
    log(f"moved {gone} Short(s) to Drive's trash; kept {len(kept)}", "ok")
    for k in kept:
        print(f"  kept: {k}")


def _natural(name):
    """Sort key: 'part 2' before 'part 10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def main():
    p = argparse.ArgumentParser(prog="cloud.main")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("clip")
    c.add_argument("urls", nargs="*")
    c.add_argument("--local", action="store_true", help="keep clips here, no Drive (testing)")
    q = sub.add_parser("post")
    q.add_argument("--dry-run", action="store_true")
    sub.add_parser("check")
    sub.add_parser("preview")
    rr = sub.add_parser("rerender")
    rr.add_argument("--jobs", required=True)
    rr.add_argument("--trash", default="")
    rr.add_argument("--layout", default="")
    t = sub.add_parser("trash-review")
    t.add_argument("--keep", action="append", default=[])
    r = sub.add_parser("rename")
    r.add_argument("old")
    r.add_argument("new")
    opts = p.parse_args()
    {"clip": clip, "post": post, "check": check, "rename": rename_raw,
     "trash-review": trash_review, "rerender": rerender, "preview": preview}[opts.cmd](opts)


if __name__ == "__main__":
    main()
