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


# ---------------------------------------------------------------- full-screen player: pixels, not text
@functools.lru_cache(maxsize=8)
def _square(path):
    from PIL import Image
    im = Image.open(path).convert("RGB")
    w, h = im.size
    side = min(w, h)
    return im.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))


@functools.lru_cache(maxsize=8)
def backdrop(path, cols, rows, dim=0.42):
    """The cover blown up to fill cols x rows cells, heavily blurred and darkened: [row][col] -> (top rgb, bottom rgb)."""
    from PIL import Image, ImageEnhance, ImageFilter
    im = _square(path)
    w, h = cols, rows * 2
    side = max(w, h)
    big = im.resize((side, side), Image.BILINEAR)
    big = big.crop(((side - w) // 2, (side - h) // 2, (side - w) // 2 + w, (side - h) // 2 + h))
    big = big.filter(ImageFilter.GaussianBlur(max(2, side // 10)))
    big = ImageEnhance.Color(big).enhance(1.3)
    big = ImageEnhance.Brightness(big).enhance(dim)
    px = big.load()
    return [[(px[x, 2 * y], px[x, 2 * y + 1]) for x in range(w)] for y in range(rows)]


@functools.lru_cache(maxsize=8)
def cover(path, cols):
    """The cover as a crisp square of cols x cols/2 cells: [row][col] -> (top rgb, bottom rgb)."""
    from PIL import Image
    rows = cols // 2
    im = _square(path).resize((cols, rows * 2), Image.LANCZOS)
    px = im.load()
    return [[(px[x, 2 * y], px[x, 2 * y + 1]) for x in range(cols)] for y in range(rows)]


@functools.lru_cache(maxsize=16)
def accent(path):
    """A vivid colour from the cover, light enough to read on the dark backdrop (like YouTube Music's adaptive colour)."""
    import colorsys
    im = _square(path).resize((48, 48))
    q = im.quantize(colors=8)
    pal = q.getpalette()
    best, score = None, -1.0
    for count, idx in q.getcolors():
        r, g, b = (c / 255 for c in pal[idx * 3: idx * 3 + 3])
        h, l, s = colorsys.rgb_to_hls(r, g, b)
        sc = s * (count ** 0.5) * (0.3 if l < 0.12 or l > 0.92 else 1)
        if sc > score:
            best, score = (h, l, s), sc
    if best is None:
        return (230, 80, 160)
    h, l, s = best
    if s < 0.18:                                           # a grey cover: keep the app's magenta
        return (230, 80, 160)
    r, g, b = colorsys.hls_to_rgb(h, max(0.62, min(l, 0.75)), max(s, 0.65))
    return (int(r * 255), int(g * 255), int(b * 255))
