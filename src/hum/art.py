"""Cover art: download once, draw with half blocks (two pixels per cell, works in any truecolor terminal)."""
from __future__ import annotations

import functools
import os
import urllib.request

from rich.style import Style
from rich.text import Text

from . import paths, yt


def fetch(vid, url=None):
    """Path of the cached cover for a video (its YouTube Music art when known), or None."""
    f = paths.cache("thumbs", f"{vid}.jpg")
    if os.path.exists(f):
        return f
    for u in filter(None, [url, f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"]):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=yt.UA), timeout=8) as r:
                data = r.read()
            with open(f + ".tmp", "wb") as out:
                out.write(data)
            os.replace(f + ".tmp", f)
            return f
        except Exception:
            continue
    return None


@functools.lru_cache(maxsize=32)
def render(path, cols, rows):
    """The image at path, center-cropped to a square, as rows of half-block cells."""
    from PIL import Image
    im = Image.open(path).convert("RGB")
    w, h = im.size
    # video thumbs are 16:9 with the art in the middle (and often black bars): crop the center square
    side = min(w, h)
    im = im.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
    im = im.resize((cols, rows * 2), Image.LANCZOS)
    px = im.load()
    out = Text(no_wrap=True, overflow="crop")
    for y in range(rows):
        for x in range(cols):
            top, bot = px[x, 2 * y], px[x, 2 * y + 1]
            out.append("▀", Style(color=f"rgb{top}", bgcolor=f"rgb{bot}"))
        if y < rows - 1:
            out.append("\n")
    return out


def placeholder(cols, rows):
    t = Text(no_wrap=True, overflow="crop")
    for y in range(rows):
        t.append(("♪" if y == rows // 2 else " ").center(cols), Style(color="grey35", bgcolor="grey11"))
        if y < rows - 1:
            t.append("\n")
    return t
