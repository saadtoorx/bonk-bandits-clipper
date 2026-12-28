"""A free visual pass over a stream file: proposes moments from the picture itself,
on the runner's CPU, with no AI. The AI only judges the few it proposes.

What it looks for in the gameplay area (the streamer's cam and the stream overlays
are left out):
  - fail / death screens: the picture turns strongly red or goes grey-dark at once
    (GTA's FAILED and WASTED screens), the classic payoff of a fail
  - bursts of on-screen action: a few seconds of much more movement than the minutes
    around them (chases, crashes, shootouts)
  - flashes: a sudden jump in brightness (explosions, muzzle flashes, crashes)
Chat speed and loudness are never used.
"""
import subprocess

import numpy as np

from .util import log

W, H, FPS = 192, 108, 2


def _frames(video, area, start=None, duration=None):
    x0, y0, x1, y1 = area
    # skip decoding the frames nothing else depends on, and the deblocking filter: several
    # times faster, and plenty for 2 small frames a second
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-skip_frame", "noref", "-skip_loop_filter", "all",
           "-threads", "0"]
    if start is not None:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", str(video)]
    if duration is not None:
        cmd += ["-t", f"{duration:.2f}"]
    cmd += ["-an", "-sn", "-vf", f"fps={FPS},scale={W}:{H}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    size = W * H * 3
    a, b, c, d = int(x0 * W), int(x1 * W), int(y0 * H), int(y1 * H)
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(H, W, 3)[c:d, a:b]
    finally:
        proc.stdout.close()
        proc.wait()


def signals(video, cfg, start=None, duration=None):
    """Per-second signals: movement, brightness, red share, dark share."""
    area = cfg.get("visual_area", [0.22, 0.08, 0.88, 0.92])
    rows, prev = [], None
    for f in _frames(video, area, start, duration):
        f = f.astype(np.int16)
        r, g, b = f[..., 0], f[..., 1], f[..., 2]
        gray = (r * 30 + g * 59 + b * 11) // 100
        red = float(np.mean((r > 120) & (r > g * 1.7) & (r > b * 1.7)))
        dark = float(np.mean(gray < 25))
        sat = float(np.mean(np.max(f, axis=2) - np.min(f, axis=2)))
        move = float(np.mean(np.abs(gray - prev))) if prev is not None else 0.0
        rows.append((move, float(np.mean(gray)), red, dark, sat))
        prev = gray
    if not rows:
        return np.zeros((0, 5))
    arr = np.array(rows)
    n = len(arr) // FPS
    return arr[: n * FPS].reshape(n, FPS, 5).mean(axis=1)   # one row per second


def _z(x, win):
    """How far x is above the minutes around it (rolling median / spread)."""
    out = np.zeros_like(x)
    half = win // 2
    for i in range(len(x)):
        seg = x[max(0, i - half): i + half + 1]
        med = np.median(seg)
        mad = np.median(np.abs(seg - med)) + 1e-6
        out[i] = (x[i] - med) / (1.4826 * mad)
    return out


def propose(video, cfg, exclude=(), sig=None):
    """Moments worth a look, best first: [{start, end, score, kind, reason}]."""
    if sig is None:
        log("looking over the video itself for fail screens, action and flashes...", "step")
        sig = signals(video, cfg)
    n = len(sig)
    if n < 60:
        return []
    move, lum, red, dark, sat = sig.T
    move6 = np.convolve(move, np.ones(6) / 6, mode="same")
    zmove = np.clip(_z(move6, 240), 0, 8)
    jump = np.clip(np.diff(lum, prepend=lum[0]), 0, None)
    zflash = np.clip(_z(jump, 240), 0, 8)
    # fail / death: red share jumps up, or colour drains (grey screen) while not just dark
    red_on = np.clip(red - np.convolve(red, np.ones(30) / 30, mode="same"), 0, 1)
    grey_on = np.clip(np.convolve(sat, np.ones(30) / 30, mode="same") - sat, 0, None)
    zgrey = np.clip(_z(grey_on, 240), 0, 8)
    fail = np.clip(red_on * 12, 0, 8) + 0.5 * zgrey * (dark < 0.6)
    score = 1.6 * fail + 1.0 * zmove + 0.6 * zflash
    score[dark > 0.7] *= 0.2          # black loading screens and fades
    ex = [(a - 20, b + 20) for a, b in exclude]
    picks, used = [], np.zeros(n, bool)
    gap = int(cfg.get("visual_gap", 75))
    for t in np.argsort(-score):
        if len(picks) >= int(cfg.get("visual_candidates", 8)) or score[t] < cfg.get("visual_min", 2.5):
            break
        if used[t] or any(a <= t <= b for a, b in ex):
            continue
        used[max(0, t - gap): t + gap] = True
        if fail[t] >= 2:
            kind, a, b = "fail screen", t - 26, t + 4       # the run-up to the fail is the clip
        else:
            kind, a, b = "action burst" if zmove[t] >= zflash[t] else "flash", t - 18, t + 12
        picks.append({"start": float(max(0, a)), "end": float(min(n - 1, b)), "score": int(min(99, 40 + 6 * score[t])),
                      "kind": "visual", "reason": f"visual pass: {kind} at {int(t)} s (strength {score[t]:.1f})",
                      "_peak_t": int(t)})
    log(f"visual pass proposed {len(picks)} moment(s)", "ok")
    return picks
