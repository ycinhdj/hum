"""Cover art: download once, draw with half blocks (two pixels per cell, works in any truecolor terminal)."""
from __future__ import annotations

import functools
import os
import re
import urllib.request

from rich.style import Style
from rich.text import Text

from . import paths, yt


_best = {}


def best_url(vid, url=None):
    """The sharpest cover URL for a track: YouTube Music art at 544 px, else the video's 1280x720 frame
    (maxresdefault, which not every video has), else its 480x360 one."""
    if url and "googleusercontent" in url:
        return re.sub(r"=w\d+-h\d+.*$", "=w544-h544-l90-rj", url)
    if vid in _best:
        return _best[vid]
    for name in ("maxresdefault", "hqdefault"):
        u = f"https://i.ytimg.com/vi/{vid}/{name}.jpg"
        try:
            req = urllib.request.Request(u, method="HEAD", headers=yt.UA)
            with urllib.request.urlopen(req, timeout=6) as r:
                if r.status == 200:
                    _best[vid] = u
                    return u
        except Exception:
            continue
    return url or yt.vthumb(vid)


def fetch(vid, url=None):
    """Path of the cached cover for a video (sharpest available), or None."""
    f = paths.cache("covers", f"{vid}.jpg")
    if os.path.exists(f):
        return f
    for u in dict.fromkeys(filter(None, [best_url(vid, url), url, f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"])):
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
    from PIL import Image, ImageChops
    im = Image.open(path).convert("RGB")
    box = ImageChops.difference(im, Image.new("RGB", im.size, (0, 0, 0))).convert("L").point(lambda v: 255 if v > 24 else 0).getbbox()
    if box and (box[2] - box[0]) * (box[3] - box[1]) > im.size[0] * im.size[1] * 0.4:
        im = im.crop(box)                                  # drop black letterbox bars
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


# ---------------------------------------------------------------- quadrant blocks: 2x2 pixels per cell
# mask bits: top-left 8, top-right 4, bottom-left 2, bottom-right 1 -> glyph drawn in the foreground colour
QUAD = " ▗▖▄▝▐▞▟▘▚▌▙▀▜▛█"
_MASKS = list(range(1, 15))


def _fit(px):
    """Best two-colour split of a cell's four pixels: (glyph, fg, bg)."""
    best = None
    for mask in _MASKS:
        on = [px[i] for i in range(4) if mask & (8 >> i)]
        off = [px[i] for i in range(4) if not mask & (8 >> i)]
        fg = tuple(sum(c[k] for c in on) // len(on) for k in range(3))
        bg = tuple(sum(c[k] for c in off) // len(off) for k in range(3))
        err = sum((c[k] - fg[k]) ** 2 for c in on for k in range(3)) + sum((c[k] - bg[k]) ** 2 for c in off for k in range(3))
        if best is None or err < best[0]:
            best = (err, QUAD[mask], fg, bg)
            if err == 0:
                break
    return best[1:]


@functools.lru_cache(maxsize=16)
def cover_quads(path, cols, rows=None):
    """The cover, sharpened, as cols x rows cells of quadrant blocks: [row][col] -> (glyph, fg, bg)."""
    from PIL import Image, ImageFilter
    rows = rows or cols // 2
    im = _square(path).resize((cols * 2, rows * 2), Image.LANCZOS)
    im = im.filter(ImageFilter.UnsharpMask(radius=1.2, percent=70, threshold=2))
    px = im.load()
    return [[_fit((px[2 * x, 2 * y], px[2 * x + 1, 2 * y], px[2 * x, 2 * y + 1], px[2 * x + 1, 2 * y + 1]))
             for x in range(cols)] for y in range(rows)]


@functools.lru_cache(maxsize=32)
def render_quads(path, cols, rows):
    """cover_quads as rich Text (the mini cover in the bar)."""
    out = Text(no_wrap=True, overflow="crop")
    for y, row in enumerate(cover_quads(path, cols, rows)):
        for ch, fg, bg in row:
            out.append(ch, Style(color=f"rgb{fg}", bgcolor=f"rgb{bg}"))
        if y < rows - 1:
            out.append("\n")
    return out


# ---------------------------------------------------------------- brand
LOGO = os.path.join(os.path.dirname(__file__), "assets", "logo.png")


@functools.lru_cache(maxsize=8)
def glow_image(w, h):
    """The app icon's backdrop at w x h pixels: deep violet with a pink glow up-left."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    im = Image.new("RGB", (w, h), (13, 11, 20))
    d = ImageDraw.Draw(im)
    for i in range(h):
        t = i / max(1, h - 1)
        d.line([(0, i), (w, i)], fill=(int(42 - 29 * t), int(18 - 7 * t), int(64 - 44 * t)))
    blob = Image.new("RGB", (w, h), (0, 0, 0))
    ImageDraw.Draw(blob).ellipse([w * 0.05, -h * 0.2, w * 0.6, h * 0.55], fill=(150, 40, 100))
    blob = blob.filter(ImageFilter.GaussianBlur(max(3, w // 6)))
    return ImageChops.add(im, blob)


@functools.lru_cache(maxsize=8)
def glow(cols, rows):
    px = glow_image(cols, rows * 2).load()
    return [[(px[x, 2 * y], px[x, 2 * y + 1]) for x in range(cols)] for y in range(rows)]


def logo_rows(cols):
    return max(1, round(cols * 58 / 132 / 2))


@functools.lru_cache(maxsize=8)
def logo_on_glow(cols, rows, x0, y0, lw):
    """The gradient wordmark, lw cells wide at cell (x0, y0), blended into the glow backdrop of a cols x rows screen."""
    from PIL import Image
    lh = logo_rows(lw)
    # the glow at quadrant resolution (2 px per cell each way), same picture as glow() draws
    bg = glow_image(cols, rows * 2).resize((cols * 2, rows * 2), Image.BILINEAR)
    region = bg.crop((x0 * 2, y0 * 2, (x0 + lw) * 2, (y0 + lh) * 2)).convert("RGBA")
    src = Image.open(LOGO).convert("RGBA").resize(region.size, Image.LANCZOS)
    im = Image.alpha_composite(region, src).convert("RGB")
    px = im.load()
    return [[_fit((px[2 * x, 2 * y], px[2 * x + 1, 2 * y], px[2 * x, 2 * y + 1], px[2 * x + 1, 2 * y + 1]))
             for x in range(lw)] for y in range(lh)]


def _font(size):
    from PIL import ImageFont
    for f in ("/system/fonts/Roboto-Regular.ttf", "/system/fonts/DroidSans.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def now_card(path, pos, dur, heat=None, colour=None, marks=(), loop=None):
    """The picture for the Termux:API notification (it can't show a seek bar or a small cover, only one picture):
    a wide card with the blurred cover behind, the cover small on the left, and the progress over the 'most replayed'
    heatmap in the cover's colour. Written atomically; returns its path."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
    S = 2                                                  # drawn at 2x, then scaled down: smooth edges
    W, H = 1080 * S, 360 * S
    sq = _square(path)
    colour = colour or accent(path)
    bg = sq.resize((W, W), Image.BILINEAR).crop((0, (W - H) // 2, W, (W + H) // 2)).filter(ImageFilter.GaussianBlur(40 * S))
    bg = ImageEnhance.Brightness(ImageEnhance.Color(bg).enhance(1.3)).enhance(0.42)
    # the cover, rounded, with a soft shadow
    c, x0, y0 = 280 * S, 40 * S, 40 * S
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).rounded_rectangle([x0, y0 + 10 * S, x0 + c, y0 + c + 10 * S], 28 * S, fill=150)
    bg = Image.composite(Image.new("RGB", (W, H)), bg, shadow.filter(ImageFilter.GaussianBlur(18 * S)))
    mask = Image.new("L", (c, c), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, c - 1, c - 1], 28 * S, fill=255)
    bg.paste(sq.resize((c, c), Image.LANCZOS), (x0, y0), mask)
    d = ImageDraw.Draw(bg, "RGBA")                         # RGBA ink on an RGB image: translucent fills blend
    # the right side: heatmap, progress line and knob, times
    left, right = 360 * S, 1040 * S
    frac = max(0.0, min(1.0, pos / dur)) if dur else 0.0
    base, hh = 244 * S, 80 * S
    if heat:
        n, span = len(heat), right - left
        for i, v in enumerate(heat):
            xa, xb = left + span * i // n, left + span * (i + 1) // n - S
            on = (i + 0.5) / n <= frac
            d.rectangle([xa, base - 6 * S - max(2 * S, int(hh * v)), xb, base - 6 * S], fill=(*colour, 120) if on else (255, 255, 255, 34))
    y = base + 8 * S
    d.rounded_rectangle([left, y - 3 * S, right, y + 3 * S], 3 * S, fill=(255, 255, 255, 64))
    xk = left + int((right - left) * frac)
    d.rounded_rectangle([left, y - 3 * S, max(left + 6 * S, xk), y + 3 * S], 3 * S, fill=(*colour, 255))
    if dur:
        if loop and all(isinstance(v, (int, float)) for v in loop):   # the looped chapter: a bright band over the bar
            xa, xb = (left + int((right - left) * max(0.0, min(1.0, v / dur))) for v in loop)
            d.rounded_rectangle([xa, y - 7 * S, max(xa + 4 * S, xb), y + 7 * S], 5 * S, outline=(255, 255, 255, 200), width=2 * S)
        for t in marks:                                    # chapter starts: gaps in the bar
            xm = left + int((right - left) * max(0.0, min(1.0, t / dur)))
            d.rectangle([xm - 2 * S, y - 5 * S, xm + 2 * S, y + 5 * S], fill=(0, 0, 0, 200))
    d.ellipse([xk - 9 * S, y - 9 * S, xk + 9 * S, y + 9 * S], fill=(255, 255, 255, 255))
    f = _font(42 * S)
    fmt = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"
    d.text((left, y + 16 * S), fmt(pos), font=f, fill=(255, 255, 255, 210))
    if dur:
        d.text((right, y + 16 * S), "-" + fmt(max(0, dur - pos)), font=f, fill=(255, 255, 255, 150), anchor="ra")
    # the logo, top right
    try:
        logo = Image.open(LOGO).convert("RGBA")
        lw = 120 * S
        logo = logo.resize((lw, lw * logo.height // logo.width), Image.LANCZOS)
        logo.putalpha(logo.getchannel("A").point(lambda a: a * 0.85))
        bg.paste(logo, (right - lw, 44 * S), logo)
    except OSError:
        pass
    out = paths.cache("notify", "card.png")
    bg.resize((W // S, H // S), Image.LANCZOS).save(out + ".tmp", "PNG")
    os.replace(out + ".tmp", out)
    return out
