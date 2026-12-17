"""Pixel-exact screenshots of hum: run the TUI headless, take its cell grid, and draw it.

Block and box characters are drawn as exact rectangles (crisp at any size); text uses Termux's own
font, DroidSansMono, with fallbacks for symbols. Output: framed PNGs for the README.
  python dev/shoot.py OUTDIR
"""
import asyncio
import os
import sys

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from rich.cells import cell_len

from hum.tui import HumApp

CW, CH = 18, 38                                   # cell size in px (Termux-like ~1:2.1)
FONTS = ["/system/fonts/DroidSansMono.ttf", "/system/fonts/NotoSansSymbols-Regular-Subsetted.ttf",
         "/system/fonts/NotoSansSymbols-Regular-Subsetted2.ttf", "/system/fonts/DroidSans.ttf", "/system/fonts/Roboto-Regular.ttf"]
DEFAULT_FG, DEFAULT_BG = (224, 224, 230), (18, 18, 22)


class Fonts:
    def __init__(self, size):
        self.fonts = [(ImageFont.truetype(f, size), set(TTFont(f, lazy=True).getBestCmap() or {})) for f in FONTS if os.path.exists(f)]

    def pick(self, ch):
        for font, cmap in self.fonts:
            if ord(ch) in cmap:
                return font
        return self.fonts[0][0]


QUADS = {"▘": 8, "▝": 4, "▖": 2, "▗": 1, "▀": 12, "▄": 3, "▌": 10, "▐": 5, "▚": 9, "▞": 6,
         "▙": 11, "▛": 14, "▜": 13, "▟": 7, "█": 15}
EIGHTHS = {c: i + 1 for i, c in enumerate("▁▂▃▄▅▆▇")}


def rgb(color, default):
    if color is None:
        return default
    t = color.get_truecolor()
    return (t.red, t.green, t.blue)


def draw_cell(d, fonts, x, y, w, ch, fg, bg, bold):
    X, Y = x * CW, y * CH
    d.rectangle([X, Y, X + w * CW - 1, Y + CH - 1], fill=bg)
    if ch == " ":
        return
    hw, hh = CW // 2, CH // 2
    if ch in QUADS:
        m = QUADS[ch]
        for bit, (qx, qy) in zip((8, 4, 2, 1), ((0, 0), (hw, 0), (0, hh), (hw, hh))):
            if m & bit:
                d.rectangle([X + qx, Y + qy, X + (qx + hw if qx == 0 else CW) - 1, Y + (qy + hh if qy == 0 else CH) - 1], fill=fg)
        return
    if ch in EIGHTHS and ch != "▄":
        top = Y + CH - CH * EIGHTHS[ch] // 8
        d.rectangle([X, top, X + CW - 1, Y + CH - 1], fill=fg)
        return
    if ch in "━─":
        t = 6 if ch == "━" else 2
        d.rectangle([X, Y + hh - t // 2, X + CW - 1, Y + hh + (t + 1) // 2 - 1], fill=fg)
        return
    if ch == "┃":
        d.rectangle([X + hw - 3, Y + 6, X + hw + 2, Y + CH - 7], fill=fg)
        return
    if ch == "●":
        r = min(CW, CH) // 2 - 1
        d.ellipse([X + hw - r, Y + hh - r, X + hw + r, Y + hh + r], fill=fg)
        return
    font = fonts.pick(ch)
    d.text((X + w * CW / 2, Y + hh), ch, font=font, fill=fg, anchor="mm", stroke_width=1 if bold else 0, stroke_fill=fg)


def render(app):
    w, h = app.size.width, app.size.height
    img = Image.new("RGB", (w * CW, h * CH), DEFAULT_BG)
    d = ImageDraw.Draw(img)
    fonts = Fonts(int(CW * 1.62))
    for y, strip in enumerate(app.screen._compositor.render_strips()):
        x = 0
        for seg in strip:
            st = seg.style
            fg, bg = rgb(st.color if st else None, DEFAULT_FG), rgb(st.bgcolor if st else None, DEFAULT_BG)
            if st and st.reverse:
                fg, bg = bg, fg
            if st and st.dim:
                fg = tuple((a + b) // 2 for a, b in zip(fg, bg))
            for ch in seg.text:
                cw = cell_len(ch)
                if cw == 0:
                    continue
                draw_cell(d, fonts, x, y, cw, ch, fg, bg, bool(st and st.bold))
                x += cw
    return img


def frame(shot, pad=70):
    """The terminal as a rounded window with a soft shadow, on hum's violet glow."""
    from hum import art
    W, H = shot.width + 2 * pad, shot.height + 2 * pad
    bg = art.glow_image(max(8, W // 8), max(8, H // 8)).resize((W, H), Image.BICUBIC)
    radius = 34
    mask = Image.new("L", shot.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, shot.width - 1, shot.height - 1], radius, fill=255)
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).rounded_rectangle([pad, pad + 18, pad + shot.width, pad + shot.height + 18], radius, fill=170)
    shadow = shadow.filter(ImageFilter.GaussianBlur(26))
    out = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), bg, shadow)
    out.paste(shot, (pad, pad), mask)
    return out


async def shoot(outdir, size, plans):
    app = HumApp()
    async with app.run_test(size=size) as pilot:
        await pilot.pause(3)
        for name, keys, wait in plans:
            for k in keys:
                if k.startswith("seek:") and os.environ.get("SEEK", "1") == "0":   # SEEK=0: leave playback alone
                    continue
                if k.startswith("seek:"):
                    for _ in range(60):                    # the stream may still be resolving
                        if app.st.get("duration"):
                            break
                        await pilot.pause(0.5)
                    await app.c.command("seek", float(k[5:]), "absolute")
                    await pilot.pause(1.5)
                    continue
                if k == "loop-on":                         # loop the playing chapter unless it already loops
                    from hum import chapters
                    if chapters.mode(app.st.get("loop-file"), app.st.get("ab-loop-a")) != "chapter":
                        await pilot.press("l")
                    continue
                if k.startswith("type:"):
                    await pilot.press(*k[5:])
                else:
                    await pilot.press(k)
                await pilot.pause(0.3)
            await pilot.pause(wait)
            img = render(app)
            img.save(os.path.join(outdir, f"{name}-raw.png"))
            frame(img).save(os.path.join(outdir, f"{name}.png"), optimize=True)
            print("shot", name, img.size)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "docs"
    os.makedirs(out, exist_ok=True)
    plans = [                                      # no playback keys: the shoot must not change what plays
        ("search", ["slash", "type:" + os.environ.get("QUERY", "massive attack"), "enter"], 8),
        ("player", ["escape", "3", "seek:118"], 4),
        ("lyrics", ["4", "seek:122"], 2),
        ("queue", ["2"], 2),
    ]
    if os.environ.get("PLAN") == "chapters":       # a chaptered video playing (isolated player only: `l` loops a chapter)
        at = os.environ.get("AT", "1500")
        plans = [
            ("chapters", ["seek:" + at, "6", "loop-on", "seek:" + at], 4),
            ("chapters-player", ["3"], 4),
        ]
    asyncio.run(shoot(out, (50, 40), plans))
