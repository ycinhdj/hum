"""The full-screen player and lyrics views: the cover, blurred, fills the screen, and everything is drawn on top of it.

Textual can't put text over an image, so Stage paints into its own cell grid: background pixels are half
blocks (▀, top pixel as foreground, bottom as background); a text cell takes the average of the two pixels
it covers as its background, so words sit on the blur.
"""
from __future__ import annotations

import asyncio
import bisect
import functools
import textwrap

from rich.cells import cell_len, get_character_cell_size
from rich.style import Style
from rich.text import Text
from textual import events
from textual.widget import Widget

from . import chapters, art

WHITE = (245, 245, 248)
SOFT = (196, 196, 206)
DIM = (140, 140, 152)
FAINT = (92, 92, 104)
BASE = (16, 16, 22)
SPARK = " ▁▂▃▄▅▆▇█"


def fmt(t):
    if t is None:
        return "--:--"
    t = int(t)
    return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def _mix(a, b, t=0.5):
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


@functools.lru_cache(maxsize=4096)
def _style(fg, bg, bold):
    return Style(color=f"rgb({fg[0]},{fg[1]},{fg[2]})", bgcolor=f"rgb({bg[0]},{bg[1]},{bg[2]})", bold=bold)


class Canvas:
    def __init__(self, w, h, backdrop=None):
        self.w, self.h = w, h
        if backdrop:
            self.cells = [[["▀", t, b, False] for t, b in row] for row in backdrop]
        else:
            self.cells = [[[" ", BASE, BASE, False] for _ in range(w)] for _ in range(h)]

    def bg_at(self, x, y):
        ch, fg, bg, _ = self.cells[y][x]
        return _mix(fg, bg) if ch in art.QUAD and ch != " " else bg

    def glyphs(self, x0, y0, grid):
        for dy, row in enumerate(grid):
            y = y0 + dy
            if 0 <= y < self.h:
                for dx, (ch, fg, bg) in enumerate(row):
                    if 0 <= x0 + dx < self.w:
                        self.cells[y][x0 + dx] = [ch, fg, bg, False]

    def pixels(self, x0, y0, grid):
        for dy, row in enumerate(grid):
            y = y0 + dy
            if 0 <= y < self.h:
                for dx, (t, b) in enumerate(row):
                    if 0 <= x0 + dx < self.w:
                        self.cells[y][x0 + dx] = ["▀", t, b, False]

    def fill(self, x0, y0, w, color):
        for x in range(max(0, x0), min(self.w, x0 + w)):
            if 0 <= y0 < self.h:
                self.cells[y0][x] = [" ", color, color, False]

    def text(self, x, y, s, fg, bold=False, bg=None, maxw=None):
        """Draw s at (x, y), cut to maxw cells with an ellipsis; returns the cells used."""
        if not 0 <= y < self.h:
            return 0
        maxw = min(maxw or self.w, self.w - x)
        if cell_len(s) > maxw:
            out, used = "", 0
            for ch in s:
                cw = get_character_cell_size(ch)
                if used + cw > maxw - 1:
                    break
                out, used = out + ch, used + cw
            s = out + "…"
        cx = x
        for ch in s:
            cw = get_character_cell_size(ch)
            if cw == 0 or cx + cw > self.w:
                continue
            if cx >= 0:
                b = bg or self.bg_at(cx, y)
                self.cells[y][cx] = [ch, fg, b, bold]
                if cw == 2 and cx + 1 < self.w:
                    self.cells[y][cx + 1] = ["", fg, b, bold]
            cx += cw
        return cx - x

    def center(self, y, s, fg, bold=False, x0=0, w=None, bg=None):
        w = self.w - x0 if w is None else w
        sw = min(cell_len(s), w)
        return self.text(x0 + (w - sw) // 2, y, s, fg, bold, bg=bg, maxw=w), x0 + (w - sw) // 2

    def render(self):
        out = Text(no_wrap=True, overflow="crop", end="")
        for y, row in enumerate(self.cells):
            run, style = [], None
            for ch, fg, bg, bold in row:
                if ch == "":
                    continue
                st = _style(fg, bg, bold)
                if st is not style and run:
                    out.append("".join(run), style)
                    run = []
                style = st
                run.append(ch)
            if run:
                out.append("".join(run), style)
            if y < self.h - 1:
                out.append("\n")
        return out


class Stage(Widget):
    """mode "player": big cover, title, seek bar, buttons, a glimpse of the lyrics; mode "lyrics": the lyrics, full screen."""

    DEFAULT_CSS = "Stage { width: 1fr; height: 1fr; }"

    def __init__(self, mode="player", **kw):
        super().__init__(**kw)
        self.mode = mode
        self.hits = []                                     # [(y, x0, x1, action)] from the last frame

    # ------------------------------------------------------------ data from the app
    def _ctx(self):
        a = self.app
        st = a.st
        vid = st.get("vid")
        m = a.meta.get(vid) or {}
        path = a.covers.get(vid)
        return a, st, vid, m, path

    def render(self):
        w, h = self.size.width, self.size.height
        a, st, vid, m, path = self._ctx()
        self.hits = []
        acc = a.accent
        if not vid:
            cv = Canvas(w, h, art.glow(w, h))
            lw = max(12, min(w - 8, 44))
            top = max(0, (h - art.logo_rows(lw) - 4) // 2)
            logo = art.logo_on_glow(w, h, (w - lw) // 2, top, lw)
            cv.glyphs((w - lw) // 2, top, logo)
            cv.center(top + len(logo) + 2, "YouTube music in your terminal", SOFT)
            cv.center(top + len(logo) + 3, "/ search · enter play · r radio", FAINT)
            return cv.render()
        cv = Canvas(w, h, art.backdrop(path, w, h, 0.30 if self.mode == "lyrics" else 0.42) if path else None)
        if self.mode == "lyrics":
            self._lyrics(cv, a, st, vid, m, path, acc)
        else:
            self._player(cv, a, st, vid, m, path, acc)
        return cv.render()

    # ------------------------------------------------------------ player
    def _player(self, cv, a, st, vid, m, path, acc):
        w, h = cv.w, cv.h
        landscape = w >= 2.6 * h and h < 24
        info_rows = 11                                     # title, artist, album, gap, heat, bar, times, gap, buttons, gap, lyric
        if landscape:
            size = max(8, min(2 * (h - 2), int(w * 0.42)) // 2 * 2)
            cx, cy = 3, (h - size // 2) // 2
            tx, tw = cx + size + 4, w - (cx + size + 4) - 3
            ty = max(0, (h - info_rows) // 2)
        else:
            avail = h - info_rows - 2
            size = max(0, min(w - 6, 2 * avail, 64) // 2 * 2)
            if size < 8:
                size = 0
            cx, cy = (w - size) // 2, 1
            tx, tw = 3, w - 6
            ty = cy + size // 2 + (1 if size else 0)
        if size and path:
            cv.glyphs(cx, cy, art.cover_quads(path, size))
            self.hits.append(("rect", cy, cy + size // 2, cx, cx + size, "toggle"))
        elif size:
            for y in range(cy, cy + size // 2):
                cv.fill(cx, y, size, (40, 40, 48))
            cv.center(cy + size // 4, "♪", DIM, x0=cx, w=size)

        def line(y, s, fg, bold=False):
            if landscape:
                cv.text(tx, y, s, fg, bold, maxw=tw)
            else:
                cv.center(y, s, fg, bold, x0=tx, w=tw)

        y = ty
        line(y, m.get("title") or st.get("media-title") or vid, WHITE, True); y += 1
        line(y, m.get("sub") or "", acc); y += 1
        line(y, m.get("album") or "", DIM); y += 2

        pos, dur = st.get("time-pos"), st.get("duration") or m.get("duration")
        frac = max(0.0, min(1.0, (pos or 0) / dur)) if dur else 0.0
        heat = (a.extras.get(vid) or {}).get("heatmap")
        if heat:
            for i in range(tw):
                v = heat[min(len(heat) - 1, int(i * len(heat) / tw))]
                ch = SPARK[min(8, int(v * 8.99))]
                if ch != " ":
                    cv.text(tx + i, y, ch, _mix(acc, cv.bg_at(tx + i, y), 0.55 if i / tw <= frac else 0.82))
        y += 1
        chap = {int(c["time"] / dur * tw) for c in st.get("chapter-list") or [] if dur and c.get("time", 0) > 0}
        la, lb = st.get("ab-loop-a"), st.get("ab-loop-b")
        loop = (la, lb) if dur and isinstance(la, (int, float)) and isinstance(lb, (int, float)) else None
        knob = int(frac * (tw - 1))
        for i in range(tw):
            in_loop = loop and loop[0] / dur * tw <= i < loop[1] / dur * tw
            col = acc if i <= knob else (FAINT if not in_loop else _mix(acc, FAINT, 0.6))
            cv.text(tx + i, y, "●" if i == knob and dur else ("┃" if i in chap else "━"), WHITE if i == knob else col)
        self.hits.append(("seek", y - 1, y + 1, tx, tx + tw))
        y += 1
        cv.text(tx, y, fmt(pos), SOFT)
        right = "-" + fmt(max(0, dur - (pos or 0))) if dur else "--:--"
        cv.text(tx + tw - cell_len(right), y, right, SOFT)
        cl = st.get("chapter-list") or []
        ch = st.get("chapter")
        if isinstance(ch, int) and 0 <= ch < len(cl) and tw > 24:   # the chapter playing: tap for the list
            name = f"§{ch + 1}/{len(cl)}  " + (chapters.clean(cl[ch].get("title") or "") or f"Part {ch + 1}") + ("  ⟲" if loop else "")
            cv.center(y, name, DIM, x0=tx + 7, w=tw - 14)
            self.hits.append(("rect", y, y + 1, tx + 7, tx + tw - 7, "chapters"))
        y += 2

        # buttons: radio · prev · play/pause · next · loop · download
        paused = st.get("pause")
        play = " ▶ " if paused else " ❚❚ "
        items = [("∞", "autoplay", acc if st.get("autoplay") else DIM), ("|◀", "prev", WHITE),
                 (play, "toggle", None), ("▶|", "next", WHITE),
                 ("⟲¹" if loop else "⟲", "loop", acc if (loop or st.get("loop-file") == "inf") else DIM),
                 (a.dl_label() or ("✓" if a.song_saved() else "⤓"), "download", acc if a.dl_label() or a.song_saved() else DIM)]
        gap = 5 if tw >= 40 else 3
        total = sum(cell_len(s) for s, _, _ in items) + gap * (len(items) - 1)
        x = tx + (tw - total) // 2 if not landscape else tx
        for s, act, col in items:
            n = cell_len(s)
            if col is None:                                # the play button is a pill in the accent colour
                cv.text(x, y, s, (12, 12, 16), True, bg=acc)
            else:
                cv.text(x, y, s, col, True)
            self.hits.append(("btn", y, y + 1, x - 1, x + n + 1, act))
            x += n + gap
        y += 2

        # a glimpse of the lyrics (current line), else what comes next
        lyr = a.lyrics.get(vid) or {}
        if lyr.get("synced") and y < h:
            lines = lyr["synced"]
            ms = int((pos or 0) * 1000)
            i = bisect.bisect_right([l[0] for l in lines], ms) - 1
            if i >= 0:
                line(y, lines[i][1], WHITE, True)
            if i + 1 < len(lines) and y + 1 < h:
                line(y + 1, lines[i + 1][1], DIM)
            self.hits.append(("rect", y, y + 2, 0, w, "lyrics"))
        else:
            nxt = a.up_next()
            if nxt and y < h:
                line(y, f"up next · {nxt.get('title')}" + (f" — {nxt['sub']}" if nxt.get("sub") else ""), DIM)

    # ------------------------------------------------------------ lyrics
    def _lyrics(self, cv, a, st, vid, m, path, acc):
        w, h = cv.w, cv.h
        # header: small cover + title
        size = 8 if h >= 14 else 0
        if size and path:
            cv.glyphs(2, 1, art.cover_quads(path, size))
        hx = 2 + size + 2 if size else 2
        cv.text(hx, 1 + (1 if size else 0), m.get("title") or st.get("media-title") or vid, WHITE, True, maxw=w - hx - 2)
        cv.text(hx, 2 + (1 if size else 0), m.get("sub") or "", acc, maxw=w - hx - 2)
        top = 1 + (size // 2 if size else 3) + 1
        # thin progress line at the bottom
        pos, dur = st.get("time-pos"), st.get("duration") or m.get("duration")
        frac = (pos or 0) / dur if dur else 0
        bw = w - 4
        for i in range(bw):
            cv.text(2 + i, h - 1, "━", acc if i <= frac * bw else FAINT)
        self.hits.append(("seek", h - 1, h, 2, 2 + bw))
        area = h - 1 - top - 2                             # keep the source credit's row free
        lyr = a.lyrics.get(vid)
        tw = min(w - 6, 72)
        if lyr is None:
            cv.center(top + area // 2, "looking for lyrics…", DIM)
            return
        if lyr.get("synced"):
            lines = lyr["synced"]
            ms = int((pos or 0) * 1000)
            cur = bisect.bisect_right([l[0] for l in lines], ms) - 1
            # wrap every line, then place the current one a third of the way down
            wrapped = [textwrap.wrap(l[1] or "♪", tw) or ["♪"] for l in lines]
            anchor = top + max(1, area // 3)
            y = anchor
            for i in range(max(cur, 0), len(lines)):
                if y >= top + area:
                    break
                col = WHITE if i == cur else (_mix(SOFT, DIM, min(1.0, (i - cur - 1) / 4)) if i > cur else FAINT)
                for part in wrapped[i]:
                    if y < top + area:
                        cv.center(y, part, col, i == cur)
                    y += 1
                y += 1 if i == cur or wrapped[i] != ["♪"] else 0
            y = anchor - 2
            for i in range(cur - 1, -1, -1):
                for part in reversed(wrapped[i]):
                    if y < top:
                        break
                    cv.center(y, part, FAINT)
                    y -= 1
                y -= 1
                if y < top:
                    break
            if lyr.get("source"):
                cv.text(w - 2 - cell_len(lyr["source"]), h - 2, lyr["source"], FAINT, maxw=w - 4)
            return
        if lyr.get("plain"):
            lines = [p for l in lyr["plain"].splitlines() for p in (textwrap.wrap(l, tw) or [""])]
            off = int(frac * max(0, len(lines) - area))
            for k, ln in enumerate(lines[off: off + area]):
                cv.center(top + k, ln, SOFT)
            cv.text(2, h - 2, (lyr.get("source") or "") + " · not timed", FAINT, maxw=w - 4)
            return
        cv.center(top + area // 2, "instrumental" if lyr.get("instrumental") else "no lyrics for this one", DIM)

    # ------------------------------------------------------------ input
    def on_click(self, ev: events.Click):
        a = self.app
        for hit in self.hits:
            kind, y0, y1 = hit[0], hit[1], hit[2]
            if not y0 <= ev.y < y1:
                continue
            if kind == "seek":
                x0, x1 = hit[3], hit[4]
                dur = a.st.get("duration")
                if dur and x0 <= ev.x < x1:
                    a.cmd("seek", (ev.x - x0) / max(1, x1 - x0) * dur, "absolute")
                    return
            elif hit[3] <= ev.x < hit[4]:
                act = hit[5]
                if act == "lyrics":
                    a.show("lyrics")
                else:
                    asyncio.ensure_future(a.run_action(act))
                return
