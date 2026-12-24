"""Find the GTA 6 streams worth clipping right now, biggest first.

Sources (all free):
  1. YouTube: today's most-viewed long GTA 6 streams (public search, no key).
  2. Your watchlist (~/gta6-clips/streamers.txt): each streamer's newest VOD
     with GTA in the title, on Twitch or YouTube.
  3. Live lookup ("twitch_live"): the biggest channels playing GTA on Twitch right now
     (live_min_viewers+ viewers), clipped from their last finished GTA stream. No key needed.
  4. Saved-stream lookup ("twitch_saved"): Twitch's most-watched finished GTA streams
     from the last max_age_hours, whoever made them. No key needed.
  5. Twitch top live GTA 6 streams, only if you add your own free Twitch API key
     (TWITCH_CLIENT_ID + TWITCH_CLIENT_SECRET in ~/gta6-clips/.env).
"""

import calendar
import json
import os
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import HOME
from .fetch import base_args
from .util import log, run

# YouTube search filter: sort by view count + uploaded today + longer than 20 min.
YT_TODAY_LONG = "CAMSBAgCGAI%253D"


def _flat(url, limit, args=()):
    try:
        raw = run(["yt-dlp", "--flat-playlist", "--playlist-end", str(limit), "-J", *args, url],
                  timeout=120)
        return json.loads(raw).get("entries") or []
    except (RuntimeError, ValueError) as exc:
        log(f"could not read {url[:60]}: {str(exc).splitlines()[0][:80]}", "warn")
        return []


def youtube_today(query, limit=15):
    url = ("https://www.youtube.com/results?search_query="
           f"{urllib.parse.quote_plus(query)}&sp={YT_TODAY_LONG}")
    out = []
    for e in _flat(url, limit, base_args("youtube")):
        if e.get("_type") not in (None, "url") or not e.get("id"):
            continue
        out.append({
            "url": f"https://www.youtube.com/watch?v={e['id']}", "platform": "youtube",
            "name": e.get("channel") or "?", "title": e.get("title") or "",
            "views": e.get("view_count") or 0, "duration": e.get("duration") or 0,
            "live": e.get("live_status") == "is_live", "source": "youtube search",
        })
    return out


def watchlist_file():
    if os.environ.get("GTA6_WATCHLIST"):
        return Path(os.environ["GTA6_WATCHLIST"])
    path = HOME / "streamers.txt"
    if not path.exists():
        HOME.mkdir(parents=True, exist_ok=True)
        default = Path(__file__).resolve().parent.parent.parent / "streamers.txt"
        path.write_text(default.read_text() if default.exists() else "")
    return path


def _watch_entries():
    out = []
    for line in watchlist_file().read_text().splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        platform, _, handle = line.partition(":")
        if platform in ("twitch", "youtube", "kick") and handle:
            out.append((platform, handle.strip()))
    return out


def _twitch_gql_vods(login, cfg, why):
    """Newest finished GTA stream of a Twitch channel, using the game Twitch recorded for
    each saved stream (so a title without "GTA" still counts). Raises if Twitch's site
    data can't be read, so the caller falls back to yt-dlp."""
    q = ('query($login: String!) { user(login: $login) { displayName '
         'stream { archiveVideo { id } } '
         'videos(first: 10, type: ARCHIVE, sort: TIME) { edges { node '
         '{ id title createdAt lengthSeconds viewCount game { name } } } } } }')
    body = json.dumps({"query": q, "variables": {"login": login}}).encode()
    req = urllib.request.Request(TWITCH_GQL, data=body, method="POST", headers={
        "Client-Id": TWITCH_WEB_CLIENT, "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode())
    if data.get("errors"):
        raise RuntimeError(str(data["errors"][0].get("message"))[:120])
    user = (data.get("data") or {}).get("user")
    if not user:
        raise RuntimeError("no such channel")
    recording = (((user.get("stream") or {}).get("archiveVideo")) or {}).get("id")
    game = cfg["game"].lower()
    words = [w.lower() for w in cfg["title_words"]]
    max_age = _max_age(cfg) * 3600
    seen_other = 0
    for e in ((user.get("videos") or {}).get("edges") or []):
        v = e.get("node") or {}
        if not v.get("id") or v["id"] == recording:
            if v.get("id"):
                why.append("newest stream still live")
            continue
        made = v.get("createdAt") or ""
        try:
            ts = calendar.timegm(time.strptime(made[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            ts = 0
        if ts and time.time() - ts > max_age:
            why.append(f"no GTA stream in the last {int(max_age / 3600)} h")
            return None
        gname = ((v.get("game") or {}).get("name") or "").lower()
        title = v.get("title") or ""
        if gname == game or "gta" in gname or any(w in title.lower() for w in words):
            if (v.get("lengthSeconds") or 0) < cfg.get("min_vod_minutes", 30) * 60:
                why.append(f"GTA stream only {int((v.get('lengthSeconds') or 0) / 60)} min long")
                continue
            return {
                "url": f"https://www.twitch.tv/videos/{v['id']}", "platform": "twitch",
                "name": user.get("displayName") or login, "title": title or cfg["game"],
                "views": v.get("viewCount") or 0, "duration": v.get("lengthSeconds") or 0,
                "live": False, "source": "watchlist", "game_ok": True,
            }
        seen_other += 1
    why.append(f"last {seen_other} saved stream(s) were other games" if seen_other else "no saved streams")
    return None


def _max_age(cfg):
    try:
        return float(os.environ.get("MAX_AGE_HOURS") or cfg["max_age_hours"])
    except ValueError:
        return float(cfg["max_age_hours"])


def _latest(platform, handle, cfg, why=None):
    if platform == "youtube" and "youtube" not in (cfg.get("sources") or ["youtube"]):
        return None   # cloud: YouTube is off unless you turn it on (it blocks cloud servers)
    """Newest VOD of one streamer, if it's recent and about GTA."""
    if platform == "twitch":
        notes = [] if why is None else why
        try:
            return _twitch_gql_vods(handle, cfg, notes)
        except Exception as exc:  # Twitch changed its site data: use yt-dlp below
            notes.append(f"Twitch game data not read ({str(exc)[:60]})")
    if platform == "twitch":
        listing = f"https://www.twitch.tv/{handle}/videos?filter=archives&sort=time"
    elif platform == "youtube":
        listing = f"https://www.youtube.com/{handle if handle.startswith('@') else '@' + handle}/streams"
    else:
        return None   # Kick needs browser cookies; paste Kick links by hand
    args = base_args(listing)
    entries = _flat(listing, 4, args)
    words = [w.lower() for w in cfg["title_words"]]
    if why is not None and not entries:
        why.append("no saved streams (VODs) to read")
    for e in entries:
        title = (e.get("title") or "")
        if words and not any(w in title.lower() for w in words) and not cfg.get("_any_title"):
            if why is not None:
                why.append(f"no GTA in title: {title[:50]}")
            continue
        url = e.get("url") or e.get("webpage_url")
        if url and not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={e.get('id')}"
        try:
            full = json.loads(run(["yt-dlp", "-J", "--no-playlist", *args, url], timeout=120))
        except (RuntimeError, ValueError):
            continue
        if full.get("is_live") or full.get("live_status") == "is_live":
            if why is not None:
                why.append("newest stream still live")
            continue   # still streaming: use their last finished GTA stream instead
        ts = full.get("timestamp") or full.get("release_timestamp") or 0
        if ts and time.time() - ts > _max_age(cfg) * 3600:
            if why is not None:
                why.append(f"last finished stream {int((time.time() - ts) / 3600)} h old")
            return None
        return {
            "url": url, "platform": platform, "name": full.get("channel") or full.get("uploader") or handle,
            "title": title, "views": full.get("view_count") or 0, "duration": full.get("duration") or 0,
            "live": full.get("live_status") == "is_live", "source": "watchlist",
        }
    return None


def watchlist(cfg):
    entries = _watch_entries()
    if not entries:
        return []
    log(f"checking {len(entries)} streamer(s) on your watchlist...", "step")
    with ThreadPoolExecutor(max_workers=6) as pool:
        got = list(pool.map(lambda e: _latest(e[0], e[1], cfg), entries))
    return [g for g in got if g]


def _env():
    vals = dict(os.environ)
    env_file = HOME / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() and v.strip():
                vals.setdefault(k.strip(), v.strip().strip('"'))
    return vals


def twitch_top(cfg, limit=10):
    """Official Twitch API (Helix) with the member's own free app key. Optional."""
    env = _env()
    cid, secret = env.get("TWITCH_CLIENT_ID"), env.get("TWITCH_CLIENT_SECRET")
    if not (cid and secret):
        return []

    def call(url, method="GET", headers=None):
        req = urllib.request.Request(url, method=method, headers=headers or {})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())

    try:
        token = call("https://id.twitch.tv/oauth2/token?" + urllib.parse.urlencode(
            {"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"}),
            method="POST")["access_token"]
        h = {"Client-Id": cid, "Authorization": f"Bearer {token}"}
        games = call("https://api.twitch.tv/helix/games?" + urllib.parse.urlencode({"name": cfg["game"]}), headers=h)
        if not games.get("data"):
            log(f"Twitch has no category called '{cfg['game']}'", "warn")
            return []
        streams = call("https://api.twitch.tv/helix/streams?" + urllib.parse.urlencode(
            {"game_id": games["data"][0]["id"], "first": limit}), headers=h)["data"]
        out = []
        for s in streams:
            vids = call("https://api.twitch.tv/helix/videos?" + urllib.parse.urlencode(
                {"user_id": s["user_id"], "type": "archive", "first": 1}), headers=h)["data"]
            if not vids:
                continue          # this streamer doesn't save VODs; nothing to clip
            out.append({
                "url": vids[0]["url"], "platform": "twitch", "name": s["user_name"],
                "title": s["title"], "views": s["viewer_count"], "duration": 0,
                "live": True, "source": "twitch top live (viewers now)",
            })
        return out
    except Exception as exc:  # network / key problems shouldn't stop the run
        log(f"Twitch API skipped: {exc}", "warn")
        return []


TWITCH_GQL = "https://gql.twitch.tv/gql"
TWITCH_WEB_CLIENT = "kimne78kx3ncx6brgo4mv6wki5h1ko"   # Twitch's own public website ID


def _bar(cfg):
    """Viewer bar: a one-run override from the Clip workflow's min_viewers box, else config."""
    try:
        return int(os.environ.get("LIVE_MIN_VIEWERS") or cfg.get("live_min_viewers", 5000))
    except ValueError:
        return int(cfg.get("live_min_viewers", 5000))


def _live_big(cfg):
    """Biggest live streams in the GTA category right now, from Twitch's public site data."""
    q = ('query($name: String!, $n: Int!) { game(name: $name) { streams(first: $n) '
         '{ edges { node { viewersCount title broadcaster { login displayName } } } } } }')
    body = json.dumps({"query": q, "variables": {"name": cfg["game"], "n": 30}}).encode()
    req = urllib.request.Request(TWITCH_GQL, data=body, method="POST", headers={
        "Client-Id": TWITCH_WEB_CLIENT, "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode())
    game = (data.get("data") or {}).get("game")
    if not game:
        raise RuntimeError(f"no Twitch category called '{cfg['game']}'"
                           + (f" ({data['errors'][0].get('message')})" if data.get("errors") else ""))
    out, top = [], []
    for e in (game.get("streams") or {}).get("edges") or []:
        n = e.get("node") or {}
        b = n.get("broadcaster") or {}
        if not b.get("login"):
            continue
        top.append(f"{b.get('displayName') or b['login']} {n.get('viewersCount') or 0:,}")
        if (n.get("viewersCount") or 0) >= _bar(cfg):
            out.append((b["login"], b.get("displayName") or b["login"], n["viewersCount"]))
    log(f"live on Twitch in {cfg['game']}: " + (", ".join(top[:5]) or "nobody"), "info")
    return out


def twitch_live(cfg):
    """Daily live lookup: big channels playing GTA on Twitch now, clipped from their
    last finished GTA stream. Needs no Twitch key."""
    try:
        big = _live_big(cfg)[: cfg.get("live_max_streamers", 8)]
    except Exception as exc:  # Twitch changed something: carry on with the watchlist
        log(f"live GTA lookup skipped: {str(exc)[:160]}", "warn")
        return []
    log(f"live GTA lookup: {len(big)} channel(s) with {_bar(cfg):,}+ "
        "viewers right now", "step")
    whys = [[] for _ in big]
    with ThreadPoolExecutor(max_workers=6) as pool:
        got = list(pool.map(lambda b, w: _latest("twitch", b[0], cfg, w), big, whys))
    out = []
    for (login, name, viewers), g, w in zip(big, got, whys):
        if not g:
            log(f"  {name}: not used ({'; '.join(w) or 'nothing found'})", "info")
        if g:
            g["views"] = max(g.get("views") or 0, viewers)
            g["source"] = f"live lookup ({viewers:,} watching now)"
            out.append(g)
    return out


def _game_videos(cfg, sort):
    q = ('query($name: String!, $sort: VideoSort) { game(name: $name) { '
         'videos(first: 100, types: [ARCHIVE], sort: $sort) { edges { node '
         '{ id title createdAt lengthSeconds viewCount owner { login displayName } } } } } }')
    body = json.dumps({"query": q, "variables": {"name": cfg["game"], "sort": sort}}).encode()
    req = urllib.request.Request(TWITCH_GQL, data=body, method="POST", headers={
        "Client-Id": TWITCH_WEB_CLIENT, "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode())
    if data.get("errors"):
        raise RuntimeError(str(data["errors"][0].get("message"))[:160])
    game = (data.get("data") or {}).get("game")
    if not game:
        raise RuntimeError(f"no Twitch category called '{cfg['game']}'")
    return [e.get("node") or {} for e in ((game.get("videos") or {}).get("edges") or [])]


def twitch_saved(cfg):
    """Saved-stream lookup: the most-watched finished GTA streams on Twitch from the last
    max_age_hours, whatever time the run starts. One per channel. Needs no Twitch key."""
    vids = {}
    for sort in ("VIEWS", "TIME"):
        try:
            for v in _game_videos(cfg, sort):
                if v.get("id"):
                    vids[v["id"]] = v
        except Exception as exc:  # Twitch changed something: carry on with the others
            log(f"saved-stream lookup ({sort.lower()}) skipped: {str(exc)[:160]}", "warn")
    now, max_age = time.time(), _max_age(cfg) * 3600
    min_len = cfg.get("min_vod_minutes", 30) * 60
    best = {}
    for v in vids.values():
        try:
            ts = calendar.timegm(time.strptime((v.get("createdAt") or "")[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            continue
        length = v.get("lengthSeconds") or 0
        if now - ts > max_age or length < min_len:
            continue
        if (v.get("viewCount") or 0) < cfg.get("saved_min_views", 300):
            continue
        if ts + length > now - 15 * 60:  # ends in the last 15 min: probably still live
            continue
        o = v.get("owner") or {}
        if not o.get("login"):
            continue
        k = o["login"].lower()
        if k not in best or (v.get("viewCount") or 0) > (best[k].get("viewCount") or 0):
            best[k] = v
    ranked = sorted(best.values(), key=lambda v: -(v.get("viewCount") or 0))
    ranked = ranked[: cfg.get("saved_max_streams", 6)]
    log(f"saved-stream lookup: {len(ranked)} finished GTA stream(s) from the last "
        f"{int(max_age / 3600)} h: " + (", ".join(
            f"{(v.get('owner') or {}).get('displayName') or v['owner']['login']} "
            f"{v.get('viewCount') or 0:,} views" for v in ranked) or "none"), "step")
    return [{
        "url": f"https://www.twitch.tv/videos/{v['id']}", "platform": "twitch",
        "name": (v.get("owner") or {}).get("displayName") or v["owner"]["login"],
        "title": v.get("title") or cfg["game"], "views": v.get("viewCount") or 0,
        "duration": v.get("lengthSeconds") or 0, "live": False, "game_ok": True,
        "source": f"saved-stream lookup ({v.get('viewCount') or 0:,} views)",
    } for v in ranked]


def find(cfg, limit=5):
    """Biggest streams first, one per streamer."""
    sources = cfg.get("sources") or ["twitch_top", "watchlist", "youtube"]
    found = []
    if "twitch_top" in sources:
        found += twitch_top(cfg)
    if "twitch_live" in sources:
        found += twitch_live(cfg)
    if "twitch_saved" in sources:
        found += twitch_saved(cfg)
    if "watchlist" in sources:
        found += watchlist(cfg)
    if "youtube" in sources:
        found += youtube_today(cfg["search"] + " stream")
    best = {}
    for s in found:
        if not s.get("game_ok") and not any(
                w.lower() in s["title"].lower() for w in cfg["title_words"]):
            continue
        from . import safety
        if safety.unsafe(s.get("title")) or not safety.allowed(s.get("language"), cfg):
            continue
        key = s["name"].lower()
        if key not in best or s["views"] > best[key]["views"]:
            best[key] = s
    ranked = sorted(best.values(), key=lambda s: -s["views"])
    return ranked[:limit]
