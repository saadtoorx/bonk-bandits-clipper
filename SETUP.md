# Setup, about 45 minutes, everything in the browser

You only need the browser. Use the **gaming Google account** wherever it says so, never saadtoorx or Orbact.
Nobody else ever needs your password: each step gives the system a key you can delete at any time.

## 1. Put the code on GitHub (5 min)

1. Sign in at github.com (make a free account if you don't have one).
2. Top right **+** → **New repository** → name `bonk-bandits-clipper` → **Public** → **Create repository**.
   Public is what makes the minutes unlimited. Your keys stay hidden in Secrets; only the code and the run
   logs are public, and the logs never print your email or keys.
3. On the empty repo page click **uploading an existing file**. Unzip `bonk-bandits-clipper.zip`, open the
   folder, select **everything inside it** (including the `.github` folder) and drag it onto the page →
   **Commit changes**. You can delete the unzipped copy afterwards.
4. Check the repo shows `.github/workflows` with 3 files. If it doesn't, drag the `.github` folder in again.

## 2. Google Cloud project on the gaming account (10 min)

1. Open console.cloud.google.com **signed in as the gaming account** (check the avatar top right).
2. Project picker → **New project** → name `bonk-bandits-clipper` → **Create**, then select it.
3. **APIs & Services → Library** → search **Google Drive API** → **Enable**.
   (Also enable **YouTube Data API v3** now; it's only used later, after the audit.)
4. **Google Auth Platform** (or **OAuth consent screen**) → **Get started**:
   app name `Bonk Bandits clipper`, support email = gaming email, audience **External**, contact = gaming
   email → **Create**.
5. **Audience** → **Publish app** → confirm, so it says **In production**.
   This matters: in "Testing" Google kills the key after 7 days and the clipper stops.
6. **Clients** → **Create client** → type **Web application** → under **Authorized redirect URIs** add
   `https://developers.google.com/oauthplayground` → **Create**.
   Copy the **Client ID** and **Client secret** somewhere for 5 minutes.

## 3. Give it access to Drive and YouTube (10 min, two keys)

Bonk Bandits is a brand channel, and brand channels have no Drive. So you make **two** refresh tokens
with the same Client ID and secret: one as **Bonk Bandits** for YouTube, one as your **main gaming
Gmail** for Drive.

**Run A: the YouTube key (as Bonk Bandits)**
1. Open developers.google.com/oauthplayground.
2. Gear icon top right → tick **Use your own OAuth credentials** → paste the Client ID and secret → close.
3. In **Step 1**, in the box at the bottom paste these two, separated by a space, → **Authorize APIs**:
   `https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly`
4. Sign in with the gaming Gmail. When Google asks which account or channel, pick **Bonk Bandits**.
   Google warns "hasn't verified this app": it's your own app, so click **Advanced → Go to Bonk Bandits
   clipper** → tick every box → **Continue**.
   - `youtube.upload`: it can upload videos to Bonk Bandits. It can't delete or edit your videos.
   - `youtube.readonly`: it can read the channel's name and check each upload went through.
5. **Step 2** → **Exchange authorization code for tokens** → copy the **Refresh token**.
6. GitHub repo → **Settings → Secrets and variables → Actions → New repository secret**:
   `GOOGLE_REFRESH_TOKEN_YOUTUBE` = that refresh token.

**Run B: the Drive key (as your main gaming Gmail)**
1. Open the Playground again in a **private/incognito window**, so Google asks for the account again.
   Set the gear the same way (your own Client ID and secret).
2. In **Step 1** paste only `https://www.googleapis.com/auth/drive.file` → **Authorize APIs**.
3. Sign in with the gaming Gmail and pick the **gaming Gmail itself**, not Bonk Bandits.
   Same "Advanced → Go to ..." → tick the box → **Continue**.
   - `drive.file`: it only sees the files it makes itself, nothing else in that Drive.
4. **Step 2** → **Exchange authorization code for tokens** → copy the **Refresh token**.
5. New repository secret `GOOGLE_REFRESH_TOKEN_DRIVE` = that refresh token.

**Then two more secrets** (once): `GOOGLE_CLIENT_ID` = Client ID, `GOOGLE_CLIENT_SECRET` = Client secret.

So the repo has four Google secrets: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
`GOOGLE_REFRESH_TOKEN_YOUTUBE`, `GOOGLE_REFRESH_TOKEN_DRIVE`. If you already added an old single
`GOOGLE_REFRESH_TOKEN`, it's only used when one of the two new ones is missing; you can delete it.
**Check setup** (step 7) shows one line per key and the channel name the YouTube key posts to: it should
say Bonk Bandits. If it names your personal channel, redo run A and pick Bonk Bandits.

To cut access later: myaccount.google.com → Security → Third-party connections → remove it (do it on
both the gaming Gmail and Bonk Bandits).
If you skip run A, nothing is uploaded: you get the daily Studio list instead (step 8).

## 4. Let Claude pick the moments (5 min, optional but best)

This uses your Claude Pro plan, so no extra cost, but clipping uses part of your Pro limits.
Skip it and the clipper uses Gemini (step 6) or loudness and chat spikes instead.

1. In your repo: green **Code** button → **Codespaces** → **Create codespace on main** (free, opens in the browser).
2. In the terminal at the bottom run `npx -y @anthropic-ai/claude-code setup-token`
   and sign in with your normal Claude account when the browser asks.
3. Copy the long token it prints → new repository secret `CLAUDE_CODE_OAUTH_TOKEN`.
4. Close the codespace: github.com/codespaces → **⋯ → Delete**.

## 5. Check the YouTube channel (2 min)

In YouTube Studio on the gaming account, check that **Bonk Bandits** is the channel you see, and under
**Settings → Upload defaults** leave visibility as you like: the clipper sets each Short's own schedule.

## 6. Optional keys

- **Twitch top live GTA 6 streams:** dev.twitch.tv/console → Register Your Application (any name, redirect
  `http://localhost`, category Other) → copy Client ID, make a secret → secrets `TWITCH_CLIENT_ID` and
  `TWITCH_CLIENT_SECRET`. Without these it only checks the watchlist in `streamers.txt`.
- **Gemini as backup picker:** aistudio.google.com/apikey (gaming account) → create key → secret `GEMINI_API_KEY`.

## 7. First run

1. Repo → **Actions** tab → if asked, **I understand my workflows, go ahead and enable them**.
2. **Check setup → Run workflow**. Open the run: every line should say `OK`. A `TODO` line names the step to redo.
3. **Clip GTA 6 streams → Run workflow** (leave links empty to let it search, or paste a Twitch VOD link).
   A first run can take 1-3 hours.
4. Open Google Drive on the gaming account → **Bonk Bandits Clips / 1 To review**. Watch each clip. Move the
   good ones to **2 Approved** (right-click → Organize → Move). Delete the bad ones.
5. **Post approved Shorts → Run workflow** with *dry run* ticked to see what it would upload. Untick to do it.
6. In YouTube Studio → **Content**, the Shorts show as **Scheduled** with their times. Check the first one
   goes public at its time.

From then on it runs by itself: clips every 6 hours, and every day at 06:00 UTC (11 AM in Pakistan) it
uploads up to 4 approved Shorts, set to go public at 14:00, 17:00, 20:00 and 23:00 UTC (7 PM, 10 PM, 1 AM,
4 AM in Pakistan; 9 AM, noon, 3 PM, 6 PM in New York). Approve clips before 11 AM your time, or run
**Post approved Shorts** by hand after approving. Change times in `config.json` → `post_times_utc`.

## Changing things

Edit files right on github.com (pencil icon) → **Commit**:
- `streamers.txt`: who to clip (`twitch:login`, one per line).
- `config.json`: clips per stream, minimum score, clip length, posting times, `auto_approve`
  (turn on only once you trust its picks; clips then go out without you watching them first),
  `youtube_privacy` (`private` for your first few posts if you want to see how they look on the channel).

## 8. If uploads don't work: the Studio list

If YouTube refuses an upload, or keeps a video private with no publish time, the post run stops uploading
and writes a Google Doc called **Studio list (date)** in the *Bonk Bandits Clips* folder instead. The
listed clips move to **4 Upload in Studio**. For each one the Doc gives the file link, the title, the
description and a time. In YouTube Studio: **Create → Upload videos**, paste the title and description,
Made for kids **No**, Visibility **Schedule** at that time. Ten minutes a day for 4 Shorts.
To always get the list and never upload, set `"poster": "studio"` in `config.json`.

## 9. Google's free API audit (only if uploads come out locked)

Google says uploads from unverified apps are no longer locked private (change dated Nov 2, 2026), so you
shouldn't need this. If the Studio list keeps saying a video was kept private:

1. Search **"YouTube API Services Audit and Quota Extension Form"** and open Google's form.
2. Have ready: your **project number** (Google Cloud console home page), your channel link, and this
   description: "Private tool that uploads my own Shorts to my own channel, Bonk Bandits. One user, my
   own account only, no other users' data. Uploads 3 to 5 videos a day with scheduled publish times."
3. Answer that it is for your own channel, with no users other than you. Attach a short screen recording
   of the Drive folders and a finished Short if the form asks to see the app.
4. Google replies by email to the gaming account; it can take weeks. Keep using the Studio list until then.


## Step 3b: let the clipper read your own streams ("0 Raw streams")

The first Drive key (drive.file) only sees files the clipper made. To clip streams you
download yourself, make the Drive key again with the full Drive permission:

1. Open the OAuth Playground the same way as step 3, signed in as your main gaming Gmail.
2. In **Step 1** paste `https://www.googleapis.com/auth/drive` → **Authorize APIs** → allow.
3. **Exchange authorization code for tokens**, copy the **Refresh token**.
4. GitHub repo → Settings → Secrets and variables → Actions → **GOOGLE_REFRESH_TOKEN_DRIVE**
   → Update → paste → Save.
5. Actions → **Check setup** → Run workflow: the line about '0 Raw streams' should be ✓.

Then drop a stream in Drive → **Bonk Bandits Clips / 0 Raw streams**. Name it
`Streamer name - stream title.mp4` so the Shorts name the right streamer. Each run clips
up to 4 hours of one stream; once the whole stream is done it goes to Drive's trash.
Keep files under about 10 GB (the free GitHub computer has limited disk).
