"""Render the channel tag pinned near the bottom of every clip.

A small rounded badge in the channel's colours: the logo as a round avatar on the
left, then the channel name in bold, letter-spaced capitals, on a see-through navy
pill with a thin yellow border. Drawn with Pillow, like the hook bar.
The logo is a file named in config.json (brand_logo), so it can be swapped
without touching code; a cut-out PNG with a transparent background works best.
"""

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SS = 3   # draw everything 3x larger, then shrink, for smooth edges


def _rgb(hexcolor):
    value = hexcolor.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _logo_path(cfg):
    name = (cfg.get("brand_logo") or "").strip()
    if not name:
        return None
    path = Path(name).expanduser()
    if not path.is_absolute():
        # Relative paths are read from the folder holding config.json (the repo).
        base = Path(os.environ.get("GTA6_CONFIG", "config.json")).resolve().parent
        path = base / path
    return path if path.exists() else None


def _avatar(path, size, ring, ring_w, fill):
    """The logo on a navy disc with a ring around it, `size` px across (at SS).
    Works with a cut-out logo (transparent background) or a square one."""
    logo = Image.open(path).convert("RGBA")
    side = min(logo.size)
    left, top = (logo.width - side) // 2, (logo.height - side) // 2
    logo = logo.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
    disc = Image.new("RGBA", (size, size), (*fill, 255))
    disc.alpha_composite(logo)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(disc, (0, 0), mask)
    ImageDraw.Draw(out).ellipse((0, 0, size - 1, size - 1), outline=ring, width=ring_w)
    return out


def render(cfg, path):
    """Draw the badge to `path`. Returns (path, width, height), or None when off."""
    text = (cfg.get("brand_text") or "").strip().upper()
    logo = _logo_path(cfg)
    if not text and not logo:
        return None
    size = int(cfg["brand_font_size"]) * SS
    font = ImageFont.truetype(cfg["hook_font_file"], size)
    track = size * float(cfg["brand_letter_spacing"])
    widths = [font.getlength(ch) for ch in text]
    text_w = sum(widths) + track * max(0, len(text) - 1)
    top, bottom = font.getbbox("BANDITS")[1:4:2]
    cap_h = bottom - top

    accent = (*_rgb(cfg["brand_accent_color"]), 255)
    border = max(2, int(size * 0.08))
    box_h = int(cap_h + 2 * size * 0.62)            # pill height
    avatar = int(box_h * 1.22)                      # logo sits a little taller than the pill
    gap = int(size * 0.45)
    pad_r = int(size * 0.85)
    pad_l = pad_r if not logo else 0
    pill_x = avatar // 2 if logo else 0             # pill starts under the logo's middle
    text_x = (avatar + gap) if logo else pad_l
    width = int(max(text_x + text_w + pad_r, avatar))
    height = max(box_h, avatar if logo else 0)
    pill_y = (height - box_h) // 2

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if text:
        bg = (*_rgb(cfg["brand_bg_color"]), int(255 * float(cfg["brand_bg_opacity"])))
        draw.rounded_rectangle((pill_x, pill_y, width - 1, pill_y + box_h - 1),
                               radius=box_h // 2, fill=bg, outline=accent, width=border)
        x, y = text_x, pill_y + (box_h - cap_h) / 2 - top
        color = (*_rgb(cfg["brand_color"]), 255)
        for ch, w in zip(text, widths):
            draw.text((x, y), ch, font=font, fill=color)
            x += w + track
    if logo:
        img.alpha_composite(_avatar(logo, avatar, accent, border, _rgb(cfg["brand_bg_color"])), (0, (height - avatar) // 2))

    img = img.resize((max(1, width // SS), max(1, height // SS)), Image.LANCZOS)
    img.save(path)
    return path, img.width, img.height
