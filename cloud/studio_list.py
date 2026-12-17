"""The daily Studio list: a Google Doc in your Drive with the Shorts to upload yourself in
YouTube Studio, each with its file link, title, description and a suggested time.
Used when poster is "studio", or as the fallback when YouTube upload isn't possible."""

import datetime as dt
from zoneinfo import ZoneInfo

from . import gdrive


def write(items, cfg, root_folder):
    """items: list of (when_utc, drive_file, title, description, note). Returns the Doc's id."""
    tz = ZoneInfo(cfg.get("local_timezone") or "UTC")
    first = items[0][0].astimezone(tz)
    lines = [
        f"Shorts to upload in YouTube Studio - {first:%a %d %b %Y}",
        "",
        "For each one: open the file link, download it, then in YouTube Studio click Create, "
        "Upload videos. Paste the title and description, set Made for kids to No, then under "
        "Visibility choose Schedule and pick the time. When it's done, you can delete the file "
        "from Drive or leave it; it is cleaned up after 30 days.",
        "",
    ]
    for n, (when, f, title, text, note) in enumerate(items, 1):
        local = when.astimezone(tz)
        lines += [
            "-" * 40,
            f"{n}. Post at {local:%a %d %b, %H:%M} {local.tzname()} ({when:%H:%M} UTC)",
            f"File: https://drive.google.com/file/d/{f['id']}/view",
        ] + ([f"Note: {note}"] if note else []) + [
            "",
            "Title:",
            title,
            "",
            "Description:",
            text,
            "",
        ]
    name = f"Studio list {first:%Y-%m-%d %H%M}"
    return gdrive.create_doc(name, "\n".join(lines), root_folder)
