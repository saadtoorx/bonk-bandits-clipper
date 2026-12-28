"""Settings. Defaults below; override any of them in ~/gta6-clips/config.json."""

import json
import os
from pathlib import Path

# Cloud: GTA6_HOME points at the runner's scratch folder; GTA6_CONFIG at the repo's config.json.
HOME = Path(os.environ.get("GTA6_HOME") or (Path.home() / "gta6-clips"))

DEFAULTS = {
    # --- finding streams ---
    "game": "Grand Theft Auto VI",   # Twitch category name (official API only)
    "search": "GTA 6",               # YouTube search words
    "title_words": ["gta"],          # a watchlist VOD must have one of these in its title
    "max_age_hours": 36,             # ignore watchlist VODs older than this
    "live_min_viewers": 1000,        # live lookup: only channels with this many viewers now
    "live_max_streamers": 8,         # live lookup: at most this many channels checked
    "saved_max_streams": 6,          # saved-stream lookup: at most this many finished streams
    "saved_min_views": 300,          # saved-stream lookup: skip saved streams with fewer views
    "viewer_clips_per_run": 6,       # viewer clips: Shorts made per run from Twitch viewers' clips
    "viewer_clips_min_views": 800,   # viewer clips: skip Twitch clips with fewer views
    "viewer_clips_min_score": 70,    # viewer clips: skip when Gemini scores it lower
    "viewer_clips_period": "LAST_WEEK",  # viewer clips: LAST_DAY or LAST_WEEK
    "languages": ["en", "hi"],       # only clip streamers speaking these (en = English, hi = Hindi)
    "viewer_clips_per_streamer": 2,  # viewer clips: at most this many per streamer per run
    "viewer_clips_min_seconds": 10,  # viewer clips: skip clips shorter than this
    "min_vod_minutes": 30,           # Twitch: skip saved GTA streams shorter than this

    # --- download ---
    "max_height": 1080,

    # --- listening to the stream ---
    "scan_model": "tiny",            # fast pass over the whole stream (what Claude reads)
    "caption_model": "base",         # careful pass over each chosen clip (the captions)
    "language": None,                # None = detect, or "en"
    "scan_block_minutes": 20,        # audio is decoded in blocks, so 10-hour streams fit in memory
    "loud_db": 6.0,                  # louder than the last 2 minutes by this much = a spike
    "chat": True,                    # YouTube replays: count chat messages per 5 s
    "chat_timeout": 420,
    "twitch_chat": True,             # Twitch VODs: sample chat speed from the chat replay
    "twitch_chat_step": 15,          # seconds between chat samples
    "twitch_chat_parallel": 8,

    # --- picking moments ---
    "clips_per_stream": 3,
    "min_duration": 15,
    "max_duration": 60,
    "chunk_minutes": 12,             # transcript window per Claude call
    "gemini_parallel": 1,            # Gemini calls at the same time (free tier: keep at 1)
    "gemini_retry_waits": [15, 45],  # seconds to wait before retrying a busy Gemini (503/429)
    "claude_parallel": 4,            # Claude calls at the same time (more = faster, more usage)
    "claude_model": None,            # None = your Claude Code default, or "sonnet" / "opus"
    "picker": "claude",              # claude | gemini | signals (free, no AI); falls back in that order
    "claude_streams_per_day": 3,
    "picker_mode": "order",          # order = picker_order; shortlist = Gemini shortlists, Claude picks
    "shortlist_size": 10,
    "if_claude_out": "gemini",       # shortlist mode, Claude capped/out: gemini (marked) | wait
    "without_gemini": "wait",        # shortlist mode, no Gemini key: wait | claude (reads whole streams)     # at most this many streams a day go to Claude (0 = never)
    "gemini_model": "gemini-flash-latest",
    "sources": ["twitch_top", "watchlist", "youtube"],   # where --find looks

    # --- framing ---
    "layout": "auto",                # auto | stream | face | fit
    "output_width": 1080,
    "output_height": 1920,
    "cam_height": 576,               # stream layout: facecam panel on top = 30% of 1920
    "hook_gap": 22,                  # gap between the facecam panel and the hook title under it
    "cam_face_zoom": 3.2,            # top panel is this many face-widths wide, centred on the face
    "cam_max_upscale": 2.2,          # never blow the cam up more than this (blurry past it)
    "look_filter": "unsharp=5:5:0.7:5:5:0,eq=contrast=1.06:saturation=1.18",  # crisper, less dull
    "fit_aspect": 1.7778,            # fit layout: 1.7778 keeps the whole 16:9 frame (cams sit on edges)
    "track_smoothing": 5,

    # --- hook (the title bar) ---
    "hook_font_file": "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "emoji_font_file": "/System/Library/Fonts/Apple Color Emoji.ttc",
    "emoji_strike": 160,                # Apple = 160, Noto Color Emoji (Linux) = 109
    "hook_font_size": 54,
    "hook_y": 0.09,
    "hook_margin_x": 150,

    # --- captions ---
    "font": "Arial Black",
    "font_size": 82,
    "words_per_group": 4,
    "uppercase": True,
    "text_color": "FFFFFF",
    "highlight_color": "FFE13B",
    "outline_width": 6,
    "caption_y": 0.72,
    "word_pop": True,

    # --- channel tag near the bottom of every clip ---
    "brand_text": "Bonk Bandits",    # "" = name off
    "brand_logo": "assets/logo.png", # "" = logo off; relative paths start at config.json's folder
    "brand_y": 0.985,                # where the badge's bottom edge sits (share of the height);
                                     # Shorts covers roughly the bottom 20% with its own title/buttons
    "brand_font_size": 34,
    "brand_letter_spacing": 0.14,    # extra space between letters, as a share of the font size
    "brand_color": "FFD60A",         # name
    "brand_accent_color": "FFD60A",  # pill border and logo ring
    "brand_bg_color": "0B1026",      # pill fill (navy from the logo)
    "brand_bg_opacity": 0.82,

    # --- encoding ---
    "encoder": "libx264",            # or h264_videotoolbox (Mac hardware, much faster)
    "crf": 17,
    "preset": "medium",
    "audio_bitrate": "192k",
    "loudnorm": True,
}


# Cloud system (cloud/main.py). The repo's config.json overrides these.
CLOUD_DEFAULTS = {
    "streams_per_run": 3,
    "max_hours_per_stream": 4,
    "max_stream_hours": 16,          # skip streams longer than this (24 h marathons stall the download)
    "audio_timeout_minutes": 45,     # give up on a stream's audio download after this long
    "min_new_minutes": 25,
    "min_score": 60,
    "run_budget_minutes": 240,
    "auto_approve": False,
    "drive_root": "Bonk Bandits Clips",
    "drive_folders": {"review": "1 To review", "approved": "2 Approved",
                      "scheduled": "3 Scheduled", "studio": "4 Upload in Studio",
                      "raw": "0 Raw streams"},
    "raw_only": False,               # True: clip only "0 Raw streams", skip every Twitch source
    "raw_streams_per_run": 3,        # parts in "0 Raw streams" gone over per run (one pass each)
    "raw_chunk_minutes": 60,         # your streams: transcript window per Gemini call (fewer calls)
    "raw_empty_passes": 3,           # a part is used up after this many passes in a row find nothing
    "claude_chunk_minutes": 60,      # Claude backup reads the transcript in parts this long
    "story_scan": False,             # your own streams: Gemini looks through the whole part in stills + words
    "story_model": "gemini-flash-lite-latest",  # free model for the story scan (its own daily allowance)
    "story_min": 70,                 # peak score (0-100) a story moment needs to be proposed
    "story_candidates": 8,           # story moments proposed per part
    "sheet_step": 3,                 # seconds between stills on a contact sheet
    "sheets_per_request": 6,         # contact sheets (16 stills each) per Gemini request
    "visual_pass": True,             # your own streams: also look over the video itself for moments (free, no AI)
    "visual_candidates": 8,          # moments the visual pass proposes per part
    "transcript_passes_max": 99,     # after this many runs over a part, skip the AI transcript reading
    "claude_max_calls_per_run": 0,   # 0 = no cap on Claude requests per run
    "screen_tail": 4,                # stills run this many seconds past a moment's end, to catch the payoff
    "screen_frames": 10,              # frames per shortlisted moment that Gemini (or Claude) looks at
    "screen_min_action": 0,          # frame check: minimum action score (0 = action only ranks the peaks)
    "low_action_below": 50,          # a kept peak under this action score is marked "low on action"
    "count_empty_passes": True,      # False: a run that makes nothing doesn't bring a part closer to the trash
    "screen_min_score": 70,          # keep a moment only if the on-screen action scores this or more
    "poster": "youtube",
    "posts_per_day": 3,
    "post_times_utc": ["14:00", "17:00", "20:00"],
    "local_timezone": "Asia/Karachi",
    "max_clip_age_days": 4,
    "credit_streamer": True,
    "youtube_category_id": "20",
    "youtube_privacy": "public",
    "made_for_kids": False,
    "keep_days_after_post": 30,
    "keep_unreviewed_days": 10,
}
DEFAULTS.update(CLOUD_DEFAULTS)


def load(overrides=None):
    cfg = dict(DEFAULTS)
    paths = [HOME / "config.json"]
    if os.environ.get("GTA6_CONFIG"):
        paths.append(Path(os.environ["GTA6_CONFIG"]))
    for path in paths:
        if path.exists():
            try:
                cfg.update({k: v for k, v in json.loads(path.read_text()).items()
                            if not k.startswith("_")})
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path} is not valid JSON: {exc}")
    for key, value in (overrides or {}).items():
        if value is not None:
            cfg[key] = value
    return cfg
