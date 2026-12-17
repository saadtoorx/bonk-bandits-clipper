# Bonk Bandits clipper

Your gta6-clipper skill, moved to the cloud. Every 6 hours it finds big GTA 6 streams, picks the best
moments, makes 9:16 Shorts with the facecam on top, a hook bar and word-by-word captions, and saves them
to the **gaming account's Google Drive**. You watch them, move the good ones to *2 Approved*, and each
morning it uploads up to 4 of them straight to **Bonk Bandits**, each set to go public at its own time.
Nothing runs on your laptop and nothing costs money.

Setup: **[SETUP.md](SETUP.md)** (about 45 minutes, all in the browser).

## How it fits together

```
GitHub Actions (free, every 6 h)              Google Drive (gaming account)
  find streams  ─► Twitch watchlist + top live    Bonk Bandits Clips/
  listen        ─► Whisper, loudness, chat         1 To review   ◄─ new clips land here
  pick moments  ─► Claude (your Pro plan)          2 Approved    ◄─ you move the good ones here
                   ↳ Gemini ↳ loudness/chat        3 Scheduled   ◄─ uploaded, waiting for their time
  make Shorts   ─► your skill's renderer
                                                  4 Upload in Studio + "Studio list" Doc ◄─ fallback
GitHub Actions (free, daily 06:00 UTC) ─► YouTube Data API ─► @bonkbandits, 4 Shorts a day
```

| Part | Free limit it relies on |
|---|---|
| GitHub Actions, public repo | unlimited minutes, 4 CPU / 16 GB, 6 h per run; schedules pause after 60 days with no commits (each run commits its state, so it stays on) |
| Google Drive, gaming account | 15 GB; clips are ~15-30 MB each and are deleted 30 days after posting |
| Claude, your Pro plan | no extra cost, but counts toward your Pro usage limits |
| Gemini (optional backup) | free API key, free-tier daily limits |
| YouTube Data API | 100 uploads a day per project at 1 unit each, its own quota; public uploads from unverified projects allowed since Nov 2, 2026 |

## Commands (the workflows run these)

```
python -m cloud.main check            # what is connected and what is missing
python -m cloud.main clip [links]     # find streams (or clip the given links) and save to Drive
python -m cloud.main post [--dry-run] # upload approved clips to YouTube, or list them for Studio
```

Settings are in `config.json` (each `_` line explains the one under it). The watchlist is `streamers.txt`.

## Known limits, read before relying on it

- **YouTube streams are off.** YouTube blocks downloads from GitHub's servers ("confirm you're not a bot"), so
  it clips Twitch VODs. A streamer who hides VODs or makes them sub-only gets skipped.
- **YouTube's rule is new.** Google lifted the "uploads from unverified apps stay private" lock on
  Nov 2, 2026. If your uploads still come out locked, the post run notices, stops uploading and puts the
  rest on a **Studio list** Doc in Drive for you to upload by hand; then apply for the free audit (SETUP.md).
- **Posting public needs your approval first.** Only clips you move to *2 Approved* are uploaded.
- **Reused-content risk.** YouTube can demonetize channels that only re-upload others' streams. Every clip
  gets your hook, captions and a credit line, but watch each one and add your own angle where you can.
- **Not run end to end yet.** The parts were checked one by one; the first real run is the test. Read the
  Clip run's log after it finishes.
