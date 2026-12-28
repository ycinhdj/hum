"""The hum player (Textual). A thin client: playback lives in the daemon's mpv, so closing this keeps the music."""
from __future__ import annotations

import asyncio
import time

from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.widget import Widget
from textual.widgets import ContentSwitcher, Footer, Input, OptionList, Static
from textual.widgets.option_list import Option

from . import art, chapters, config, daemon, mpv, yt
from .fmt import clock
from .stage import Stage

ICON = dict(video="♪", album="◉", artist="☻", playlist="≡", channel="▣", **{"likes-radio": "∞"})
SPARK = " ▁▂▃▄▅▆▇█"
TABS = [("browse", "search"), ("queue", "queue"), ("now", "now"), ("lyrics", "lyrics"), ("history", "history"), ("chapters", "chapters"),
        ("saved", "saved"), ("library", "library")]
SHORT = {"browse": "find", "lyrics": "lyric", "history": "past", "chapters": "chap", "library": "lib"}     # the labels on a narrow screen


def rgb(c):
    return f"rgb({c[0]},{c[1]},{c[2]})"


def peak_of(heat):
    """Where the 'most replayed' peak is, as a fraction of the track; the first 5% is skipped (every video peaks at its start)."""
    skip = len(heat) // 20
    i = max(range(skip, len(heat)), key=heat.__getitem__)
    return (i + 0.5) / len(heat)


ACCENT = "#e650a0"                                       # the cover's colour (set_accent): the queue's ▶ wears it


def item_prompt(it, mark=""):
    """Two lines: the title, then artist · album · length (dim), like a phone music app."""
    kind = it.get("type", "video")
    t = Text(no_wrap=True, overflow="ellipsis")
    t.append(mark or (ICON.get(kind, "♪") + " "), f"bold {ACCENT}" if mark.strip() else "grey50")
    t.append(it.get("title") or it.get("id") or "?", "bold")
    t.append("\n  ")
    sub = [x for x in (it.get("sub"), it.get("album") if kind == "video" else None) if x]
    t.append(" · ".join(sub) or kind, "grey58")
    if it.get("duration"):
        t.append("  " + clock(it["duration"]), "grey46")
    return t


class YTSuggester(Suggester):
    def __init__(self):
        super().__init__(use_cache=True, case_sensitive=False)

    async def get_suggestion(self, value):
        if len(value) < 2 or yt.is_link(value):
            return None
        for s in await asyncio.to_thread(yt.suggest, value):
            if s.lower().startswith(value.lower()) and len(s) > len(value):
                return s
        return None


class SearchInput(Input):
    BINDINGS = [Binding("escape,down", "leave", "results", show=False)]

    def action_leave(self):
        self.app.query_one("#results").focus()


class Tabs(Static):
    """The tab strip; on narrow screens it drops the numbers, then the badge."""

    def layout_for(self, width):
        """(badge, numbers, gap, labels) for the widest strip that fits: drop the numbers, the badge, the gaps,
        then shorten the longer labels."""
        full = [label for _, label in TABS]
        n = len(TABS)
        for badge, numbers, gap in ((True, True, 1), (True, False, 1), (False, False, 1), (False, False, 0)):
            if (5 if badge else 0) + sum(map(len, full)) + n * (2 + (2 if numbers else 0) + gap) <= width:
                return badge, numbers, gap, full
        labels = list(full)                                # then the longest labels shortened, only as many as needed
        for i in sorted(range(n), key=lambda i: -len(full[i])):
            if sum(map(len, labels)) + n * 2 <= width:
                break
            labels[i] = SHORT.get(TABS[i][0], labels[i])
        return False, False, 0, labels

    def render_tabs(self, current):
        acc = rgb(self.app.accent)
        badge, numbers, gap, labels = self.layout_for(self.size.width or 80)
        t = Text(no_wrap=True, overflow="crop")
        if badge:
            t.append(" hum ", "bold black on " + acc)
        for i, ((key, _), label) in enumerate(zip(TABS, labels)):
            t.append(" " * gap)
            text = f" {i + 1} {label} " if numbers else f" {label} "
            t.append(text, f"bold black on {acc}" if key == current else "grey62")
        self.update(t)

    def on_resize(self):
        self.render_tabs(self.app.query_one(ContentSwitcher).current)

    def on_click(self, ev: events.Click):
        badge, numbers, gap, labels = self.layout_for(self.size.width)
        x = 5 if badge else 0
        for (key, _), label in zip(TABS, labels):
            w = len(label) + (4 if numbers else 2)
            if x + gap <= ev.x < x + gap + w:
                self.app.show(key)
                return
            x += w + gap


class Bar(Widget):
    """The mini player under the lists: cover, title, most-replayed sparkline, seek bar, status line."""

    DEFAULT_CSS = "Bar { height: 5; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }"
    THUMB = 8

    def thumb_cols(self):
        a = self.app
        return self.THUMB if self.size.width >= 40 and a.covers.get(a.st.get("vid")) else 0

    def render(self):
        a = self.app
        st = a.st
        acc = rgb(a.accent)
        tc = self.thumb_cols()
        w = max(10, self.content_size.width - (tc + 2 if tc else 0))
        vid = st.get("vid")
        m = a.meta.get(vid) or {}
        lines = [Text(no_wrap=True, overflow="ellipsis") for _ in range(4)]
        t0, t1, t2, t3 = lines
        if vid:
            t0.append("⏸ " if st.get("pause") else "▶ ", "bold " + acc)
            t0.append(m.get("title") or st.get("media-title") or vid, "bold")
            if m.get("sub"):
                t0.append("  " + m["sub"], acc)
        else:
            t0.append("nothing playing — / to search", "grey50")
        pos, dur = st.get("time-pos"), st.get("duration") or m.get("duration")
        frac = (pos or 0) / dur if dur else 0
        heat = a.extras.get(vid, {}).get("heatmap") if vid else None
        if heat:
            for i in range(w):
                v = heat[min(len(heat) - 1, int(i * len(heat) / w))]
                t1.append(SPARK[min(8, int(v * 8.99))], acc if i / w <= frac else "grey30")
        chap_cols = {int(c["time"] / dur * w) for c in st.get("chapter-list") or [] if dur and c.get("time", 0) > 0}
        la, lb = st.get("ab-loop-a"), st.get("ab-loop-b")
        loop = (la, lb) if isinstance(la, (int, float)) and isinstance(lb, (int, float)) and dur else None
        filled = int(frac * (w - 1))
        for i in range(w):
            ch = "┃" if i in chap_cols else "━"
            in_loop = loop and loop[0] / dur * w <= i < loop[1] / dur * w
            style = ("bold " + acc if i <= filled else "grey30") if not in_loop else ("bold yellow" if i <= filled else "yellow")
            t2.append("●" if i == filled and dur else ch, "bold white" if i == filled else style)
        left = f"{clock(pos)} / {clock(dur)}"
        chap = st.get("chapter")
        cl = st.get("chapter-list") or []
        chap_no = chap_name = ""
        if isinstance(chap, int) and 0 <= chap < len(cl):
            chap_no, chap_name = f"  §{chap + 1}/{len(cl)}", chapters.clean(cl[chap].get("title") or "")
        flags = []
        dl = a.dl_label()
        if dl:
            flags.append(dl)
        sp = st.get("stream-path")
        if isinstance(sp, str) and sp.startswith("/") and a.st.get("vid"):
            flags.append("✓ offline")                         # playing the saved copy, not the stream
        if st.get("even"):
            flags.append("≈ even")                            # even volume: loud and quiet songs levelled
        if st.get("sleep"):
            flags.append(st["sleep"])                         # the sleep timer: ☾ 29m, ☾ song
        if loop:
            flags.append("⟲ chapter")
        elif st.get("loop-file") == "inf":
            flags.append("⟲ track")
        if st.get("autoplay"):
            flags.append("∞ likes" if st.get("radio-from") == "likes" else "∞ radio")
        flags.append(f"vol {int(st.get('volume') or 0)}")
        n, cnt = st.get("playlist-pos"), st.get("playlist-count") or 0
        if cnt:
            flags.append(f"{(n if n is not None and n >= 0 else 0) + 1}/{cnt}")
        right = "  ".join(flags)
        room = max(0, w - len(right) - 1)
        full = left + chap_no + " " + chap_name if chap_name else left + chap_no
        if len(full) <= room:
            left = full
        elif chap_name and room - len(left + chap_no) - 1 >= 8:      # the name, cut short with an ellipsis
            left = (left + chap_no + " " + chap_name)[:room - 1] + "…"
        elif len(left + chap_no) <= room:                            # too narrow for the name: just §7/18
            left += chap_no
        t3.append(left[:room].ljust(room), "grey70")
        t3.append(" " + right, "grey58")
        if tc:
            thumb = art.render_quads(a.covers[vid], tc, 4).split("\n")
            for i, ln in enumerate(lines):
                lines[i] = Text.assemble(thumb[i], "  ", ln, no_wrap=True, overflow="ellipsis")
        return Text("\n").join(lines)

    def on_click(self, ev: events.Click):
        a = self.app
        off = ev.get_content_offset(self)
        if off is None:
            return
        tc = self.thumb_cols()
        if tc and off.x < tc:
            a.show("now")
            return
        x = off.x - (tc + 2 if tc else 0)
        w = max(1, self.content_size.width - (tc + 2 if tc else 0))
        dur = a.st.get("duration")
        if off.y in (1, 2) and dur and x >= 0:             # the heatmap row and the seek bar
            a.cmd("seek", max(0.0, min(1.0, x / w)) * dur, "absolute")
        elif off.y == 3 and a.st.get("chapter-list"):      # the time line names the chapter: open the list
            a.action_chapters()
        elif off.y == 0:
            a.show("now")


class ChapterList(OptionList):
    """The chapters tab's list; a press on the ⟲ or ⤓ columns at the left loops or saves that chapter."""

    press = None

    def on_mouse_down(self, ev: events.MouseDown):
        self.press = "loop" if ev.x < 3 else "download" if ev.x < 6 else None

    def on_key(self, ev: events.Key):
        self.press = None                          # the keyboard means the row itself


class Download(ModalScreen):
    """⤓: this chapter, this song (the whole video), or the whole queue? choices: [(kind, label, detail)]"""
    BINDINGS = [Binding("escape,q", "dismiss", "close")]

    def __init__(self, choices):
        super().__init__()
        self.choices = choices

    def compose(self):
        ol = OptionList(*[Option(Text.assemble((label + "  ", "bold"), (detail, "grey62"))) for _, label, detail in self.choices])
        ol.border_title = "download to Music/hum"
        yield ol

    @on(OptionList.OptionSelected)
    def pick(self, ev):
        self.dismiss(self.choices[ev.option_index][0])


class HumApp(App):
    TITLE = "hum"
    CSS = """
    * { scrollbar-color: $hum-accent 60%; scrollbar-color-hover: $hum-accent; scrollbar-color-active: $hum-accent-lit;
        scrollbar-background: $background; scrollbar-background-hover: $background; scrollbar-background-active: $background;
        scrollbar-size-vertical: 1; }
    Screen { background: $background; }
    Tabs { height: 1; padding: 0 0; }
    ContentSwitcher { height: 1fr; }
    #browse, #queue, #history, #chapters, #saved, #library { layout: vertical; }
    #search { border-title-color: $hum-accent; border-subtitle-color: $hum-accent 70%; border: round $hum-accent 50%; height: 3; margin: 0 0; }
    #search:focus { border: round magenta; }
    .head { height: 1; padding: 0 1; color: $text-muted; text-wrap: nowrap; text-overflow: ellipsis; }
    OptionList { height: 1fr; border: none; padding: 0 0; background: $background; text-wrap: nowrap; text-overflow: ellipsis; }
    OptionList:focus { border: none; }
    OptionList > .option-list--option-highlighted { background: $hum-accent 30%; text-style: none; }
    OptionList:focus > .option-list--option-highlighted { background: $hum-accent 45%; }
    Bar { border-top: solid rgb(230,80,160); height: 5; }
    Download { align: center middle; background: $background 70%; }
    Download > OptionList { width: 90%; max-width: 64; height: auto; border: round $hum-accent; padding: 0 1;
                            border-title-color: $hum-accent; background: $panel; }
    Download > OptionList:focus { border: round $hum-accent; }
    """
    BINDINGS = [
        Binding("space", "toggle", "play/pause"),
        Binding("full_stop", "next", "next"),             # in a mix: the next chapter (twice quickly: the next video)
        Binding("comma", "prev", "prev"),
        Binding("right_square_bracket", "next_track", "next video", show=False),
        Binding("left_square_bracket", "prev_track", "previous video", show=False),
        Binding("slash", "search", "search"),
        Binding("1", "show('browse')", "search", show=False),
        Binding("2", "show('queue')", "queue", show=False),
        Binding("3", "show('now')", "now", show=False),
        Binding("4", "show('lyrics')", "lyrics", show=False),
        Binding("5", "show('history')", "history", show=False),
        Binding("6", "show('chapters')", "chapters", show=False),
        Binding("7", "show('saved')", "saved", show=False),
        Binding("8", "show('library')", "library", show=False),
        Binding("tab", "cycle_tab", "tab", show=False, priority=True),
        Binding("left", "seek(-10)", "-10s", show=False),
        Binding("right", "seek(10)", "+10s", show=False),
        Binding("plus,equals_sign", "vol(5)", "vol+", show=False),
        Binding("minus", "vol(-5)", "vol-", show=False),
        Binding("r", "radio", "radio"),
        Binding("R", "autoplay", "autoplay", show=False),
        Binding("c", "chapters", "chapters"),           # in the footer only when the video has chapters
        Binding("L", "loop", "loop", show=False),
        Binding("D", "download", "download", show=False),
        Binding("m", "most_replayed", "most replayed", show=False),
        Binding("z", "sleep", "sleep timer", show=False),
        Binding("V", "even", "even volume", show=False),
        Binding("l", "like", "like", show=False),
        Binding("q", "quit", "quit"),
        Binding("Q", "quit_all", "stop & quit", show=False),
    ]

    def __init__(self):
        super().__init__()
        self.cfg = config.load()
        self.c: mpv.AsyncClient | None = None
        self.st: dict = {}
        self.meta: dict = {}
        self.lyrics: dict = {}
        self.extras: dict = {}
        self.covers: dict = {}
        self.saved_rows: list = []
        self.saved_armed = None
        self.lib_rows: list = []                 # items behind the library list (None = a section title)
        self.lib_at = 0.0                        # when the library was fetched
        self.skips: dict = {}
        self.scope = self.cfg["scope"]
        self.stack: list = []                    # browse history: [(view, highlighted)]
        self.view = None
        self.rows: list = []                     # items behind the browse list's options (None = header)
        self.hist_rows: list = []
        self.queue_rows: list = []
        self.dirty = set()
        self.accent = (230, 80, 160)

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Tabs()
        with ContentSwitcher(initial="browse"):
            with Vertical(id="browse"):
                yield SearchInput(placeholder="search YouTube Music, or paste a link", id="search", suggester=YTSuggester())
                yield Static(classes="head", id="browse-head")
                yield OptionList(id="results")
            with Vertical(id="queue"):
                yield Static(classes="head", id="queue-head")
                yield OptionList(id="queue-list")
            yield Stage("player", id="now")
            yield Stage("lyrics", id="lyrics")
            with Vertical(id="history"):
                yield Static("recently played · enter play · a add · n next · r radio", classes="head")
                yield OptionList(id="history-list")
            with Vertical(id="chapters"):
                yield Static(classes="head", id="chapters-head")
                yield ChapterList(id="chapter-list")
            with Vertical(id="saved"):
                yield Static(classes="head", id="saved-head")
                yield OptionList(id="saved-list")
            with Vertical(id="library"):
                yield Static(classes="head", id="library-head")
                yield OptionList(id="library-list")
        yield Bar()
        yield Footer(compact=True, show_command_palette=False)

    async def on_mount(self):
        self.query_one(Tabs).render_tabs("browse")
        self.set_scope_label()
        ok = await asyncio.to_thread(daemon.ensure)
        if not ok:
            self.exit(message="hum: could not start mpv (see ~/.local/state/hum/mpv.log)")
            return
        self.c = await mpv.AsyncClient().connect()
        if await self.c.get(daemon.COMPANION) is False and self.cfg["companion"]:
            daemon.wake_companion()                        # we are on screen: Android allows the launch
        for p in ("path", "pause", "duration", "volume", "playlist", "playlist-pos", "playlist-count", "media-title",
                  "chapter-list", "chapter", "ab-loop-a", "ab-loop-b", "loop-file", mpv.META, "user-data/hum/autoplay",
                  "user-data/hum/download", "stream-path", "user-data/hum/sleep", "user-data/hum/even",
                  "user-data/hum/radio-from"):
            await self.c.observe(p, self.on_prop)
        self.time_due = True                               # read time-pos at the next tick (it isn't observed:
        self.c.on_event(self.on_message)                   # mpv would send it ~20 times a second)
        self.set_interval(0.25, self.tick)
        self.load_home()
        self.query_one("#results" if any(self.rows) else "#search").focus()
        asyncio.create_task(self.watch_mpv())

    async def watch_mpv(self):
        await self.c.closed.wait()
        self.exit(message="hum: playback stopped")

    # ------------------------------------------------------------------ mpv state
    def on_prop(self, name, value):
        if name == mpv.META:
            self.meta = value or {}
            self.dirty |= {"bar", "queue", "now"}
            return
        key = {"user-data/hum/autoplay": "autoplay", "user-data/hum/download": "download",
               "user-data/hum/sleep": "sleep", "user-data/hum/even": "even",
               "user-data/hum/radio-from": "radio-from"}.get(name, name)
        self.st[key] = value
        if name in ("path", "pause", "duration"):
            self.time_due = True
        if name == "path":
            vid = yt.vid_of(value or "")
            if vid != self.st.get("vid"):
                self.st["vid"] = vid
                if vid:
                    self.track_changed(vid)
            self.dirty |= {"now", "queue"}
        if name in ("playlist", "playlist-pos"):
            self.dirty.add("queue")
        if name in ("chapter-list",):
            self.dirty.add("now")
            self.refresh_bindings()
        if name in ("chapter-list", "chapter", "ab-loop-a", "loop-file", "duration", "user-data/hum/download"):
            self.dirty.add("chapters")
        self.dirty.add("bar")

    def on_message(self, ev):
        """The daemon's download news (script-message hum-status text level)."""
        a = ev.get("args") or []
        if ev.get("event") == "playback-restart":          # a seek (also while paused): the clock moved
            self.time_due = True
        if ev.get("event") == "client-message" and len(a) >= 2 and a[0] == "hum-status":
            level = a[2] if len(a) > 2 else "info"
            self.notify(a[1], severity="error" if level == "error" else "information", timeout=4 if level != "info" else 3)

    def on_time(self, _, value):
        old = self.st.get("time-pos")
        self.st["time-pos"] = value
        if (old is None) != (value is None) or value is not None and int(old) != int(value):
            self.dirty.add("bar")                          # the clock moved on (a redraw a second, not four)

    async def tick(self):
        """4 times a second: redraw what changed (paused and idle: nothing). Lyrics follow the song closely."""
        cur = self.query_one(ContentSwitcher).current
        self.ticks = getattr(self, "ticks", 0) + 1         # (the lyrics follow the song 4 times a second; elsewhere
        playing = self.st.get("path") and not self.st.get("pause")     # the clock shows seconds: 2 reads do)
        if self.time_due or playing and (cur == "lyrics" or self.ticks % 2 == 0):
            self.time_due = False
            self.on_time(None, await self.c.get("time-pos"))
        singing = cur == "lyrics" and not self.st.get("pause") and self.st.get("time-pos") is not None
        if "bar" in self.dirty or singing:
            self.query_one(Bar).refresh()
            if cur in ("now", "lyrics"):
                self.query_one(f"#{cur}", Stage).refresh()
        later = set()                                      # lists out of sight are filled when they are shown
        for name, fill in (("queue", self.fill_queue), ("chapters", self.fill_chapters)):
            if name in self.dirty:
                if cur == name:
                    fill()
                else:
                    later.add(name)
        if "now" in self.dirty:
            self.set_accent()
        self.dirty = later

    def track_changed(self, vid):
        self.fetch_track_extras(vid)

    @work(group="extras")
    async def fetch_track_extras(self, vid):
        m = self.meta.get(vid) or {}
        async def cover():
            f = await asyncio.to_thread(art.fetch, vid, m.get("thumb"))
            if f:
                await asyncio.to_thread(art.accent, f)     # warm the caches off the UI thread
                await asyncio.to_thread(art.backdrop, f, self.size.width, max(1, self.size.height - 2), 0.42)
            self.covers[vid] = f
            self.dirty.add("now")
        async def lyr():
            if vid not in self.lyrics:
                from . import download
                saved = await asyncio.to_thread(download.file_lyrics, vid, self.cfg)   # a saved song: no network
                try:
                    self.lyrics[vid] = saved or await asyncio.to_thread(yt.lyrics, vid, m.get("title"), m.get("sub"), m.get("duration"))
                except Exception:
                    self.lyrics[vid] = dict(synced=None, plain=None)
                self.dirty.add("now")
        async def extras():
            if vid not in self.extras:
                try:
                    self.extras[vid] = await asyncio.to_thread(yt.media, vid)
                except Exception:
                    self.extras[vid] = {}
                self.dirty |= {"now", "bar"}
        async def sb():
            if self.cfg["sponsorblock"] and vid not in self.skips:
                self.skips[vid] = await asyncio.to_thread(yt.sponsor_segments, vid)
                self.dirty.add("now")
        await asyncio.gather(cover(), lyr(), extras(), sb(), return_exceptions=True)

    def cmd(self, *args):
        if self.c:
            asyncio.create_task(self._cmd(args))

    async def _cmd(self, args):
        try:
            await self.c.command(*args)
        except mpv.MpvError as e:
            self.notify(str(e), severity="warning")

    async def enqueue(self, items, mode):
        items = [i for i in items if i.get("type", "video") == "video"]
        if not items:
            return
        await mpv.aenqueue(self.c, items, mode)
        if mode in ("play", "replace"):
            await self.c.command("set_property", "pause", False)
        word = dict(play="playing", next="playing next", append="queued", replace="playing")[mode]
        self.notify(f"{word}: {items[0].get('title')}" + (f" (+{len(items) - 1})" if len(items) > 1 else ""), timeout=2)

    # ------------------------------------------------------------------ tabs
    def action_show(self, key):
        self.show(key)

    def show(self, key):
        self.query_one(ContentSwitcher).current = key
        self.query_one(Tabs).render_tabs(key)
        target = dict(browse="#results", queue="#queue-list", history="#history-list", chapters="#chapter-list",
                      saved="#saved-list", library="#library-list").get(key)
        if key == "queue" and "queue" in self.dirty:
            self.dirty.discard("queue")
            self.fill_queue()
        if key == "history":
            self.fill_history()
        if key == "saved":
            self.fill_saved()
        if key == "library" and time.time() - self.lib_at > 600:   # (fetched again after 10 min; u: now)
            self.fill_library()
        if key == "chapters":
            self.dirty.discard("chapters")
            self.fill_chapters()
            ol = self.query_one("#chapter-list", ChapterList)
            cur = self.st.get("chapter")
            if isinstance(cur, int) and 0 <= cur < ol.option_count:
                ol.highlighted = cur
                self.call_after_refresh(lambda: ol.scroll_to(y=max(0, cur - ol.size.height // 2), animate=False))
        self.query_one(Bar).display = key not in ("now", "lyrics")
        if target:
            self.query_one(target).focus()
        else:                                              # now / lyrics: no list, so keys (and a closed dialog's
            self.screen.set_focus(None)                    # focus) must not land in the hidden search box

    def get_css_variables(self):
        """$hum-accent follows the cover: the list highlight, scrollbars and search box wear the song's colour."""
        acc = getattr(self, "accent", None) or (230, 80, 160)
        lit = tuple(c + (255 - c) // 3 for c in acc)
        return {**super().get_css_variables(), "hum-accent": "#%02x%02x%02x" % acc, "hum-accent-lit": "#%02x%02x%02x" % lit}

    def set_accent(self):
        f = self.covers.get(self.st.get("vid"))
        acc = art.accent(f) if f else (230, 80, 160)
        if acc != self.accent:
            self.accent = acc
            self.query_one(Bar).styles.border_top = ("solid", rgb(acc))
            self.query_one(Tabs).render_tabs(self.query_one(ContentSwitcher).current)
            global ACCENT
            ACCENT = "#%02x%02x%02x" % acc
            self.refresh_css(animate=False)
            self.fill_queue()
            self.fill_chapters()

    def up_next(self):
        pos, pl = self.st.get("playlist-pos"), self.st.get("playlist") or []
        if pos is None or pos < 0 or pos + 1 >= len(pl):
            return None
        vid = yt.vid_of(pl[pos + 1].get("filename", ""))
        return dict(self.meta.get(vid) or {}, id=vid)

    def action_cycle_tab(self):
        keys = [k for k, _ in TABS]
        cur = self.query_one(ContentSwitcher).current
        self.show(keys[(keys.index(cur) + 1) % len(keys)])

    # ------------------------------------------------------------------ browse
    def set_scope_label(self):
        inp = self.query_one("#search", Input)
        inp.border_title = "♫ YouTube Music" if self.scope == "music" else "▶ YouTube"
        inp.border_subtitle = "ctrl+t: switch"

    def key_ctrl_t(self):
        self.scope = "video" if self.scope == "music" else "music"
        self.set_scope_label()
        q = self.query_one("#search", Input).value.strip()
        if q and not yt.is_link(q):
            self.run_search(q, push=False)

    def action_search(self):
        self.show("browse")
        inp = self.query_one("#search", Input)
        inp.focus()
        inp.select_all() if hasattr(inp, "select_all") else None

    @on(Input.Submitted, "#search")
    def submitted(self, ev):
        q = ev.value.strip()
        if q:
            self.run_search(q)

    @work(exclusive=True, group="browse")
    async def run_search(self, q, push=True):
        self.query_one("#browse-head", Static).update(Text(f"searching {q}…", "grey50"))
        try:
            if yt.is_link(q):
                kind, v = await asyncio.to_thread(yt.resolve, q)
                if isinstance(v, dict) and kind != "video":
                    v.setdefault("kind", kind)                 # a playlist link: its songs are its queue
                if kind == "video":
                    await self.play_alone(v)
                    self.query_one("#browse-head", Static).update(Text(f"playing {v.get('title')}", "grey50"))
                    return
            else:
                v = await asyncio.to_thread(yt.search, q, self.scope)
        except Exception as e:
            self.query_one("#browse-head", Static).update(Text(f"failed: {e}", "red"))
            return
        self.open_view(v, push)
        self.query_one("#results").focus()

    def open_view(self, v, push=True):
        if push and self.view is not None:
            self.stack.append((self.view, self.query_one("#results", OptionList).highlighted))
        self.view = v
        self.fill_browse()

    def fill_browse(self, highlight=None):
        v = self.view
        ol = self.query_one("#results", OptionList)
        ol.clear_options()
        self.rows = []
        opts = []
        for s in v["sections"]:
            if s.get("title"):
                opts.append(Option(Text(("" if not opts else "\n") + s["title"].upper(), "bold grey50"), disabled=True))
                self.rows.append(None)
            for it in s["items"]:
                opts.append(Option(item_prompt(it)))
                self.rows.append(it)
        ol.add_options(opts)
        head = Text(no_wrap=True, overflow="ellipsis")
        if self.stack:
            head.append("← esc  ", "grey42")
        head.append(v.get("title") or "", "bold")
        if v.get("sub"):
            head.append("  " + v["sub"], "grey50")
        if v.get("playable"):
            head.append("  · P play all", "grey42")
        self.query_one("#browse-head", Static).update(head)
        first = next((i for i, r in enumerate(self.rows) if r), None)
        ol.highlighted = highlight if highlight is not None else first

    def load_home(self):
        items = self.recent(30)
        self.view = yt.view("home", "tab: switch view", [dict(title="recently played", items=items)]) if items else \
            yt.view("home", "type to search YouTube Music · ctrl+t for YouTube · paste any YouTube link", [])
        self.fill_browse()
        from . import account
        if account.signed_in():
            self.load_account_home(self.view)

    @work(exclusive=True, group="account-home")
    async def load_account_home(self, home):
        """Signed in: your library and the home feed made for you, under what you played lately."""
        try:
            mine = await asyncio.to_thread(yt.my_home)
        except Exception as e:
            self.notify(f"YouTube Music account: {e}", severity="warning", timeout=4)
            return
        if self.view is not home or self.stack:            # (you went somewhere meanwhile: leave it be)
            return
        recent = [s for s in home["sections"] if s["items"]][:1]
        for s in recent:
            s["items"] = s["items"][:8]
        self.view = yt.view(mine["title"], "tab: switch view · l: like the song playing", recent + mine["sections"], playable=[])
        self.fill_browse(self.query_one("#results", OptionList).highlighted)

    def recent(self, n):
        seen, out = set(), []
        for h in reversed(daemon._history(1000)):          # (plays and their listening times)
            if h.get("id") and h["id"] not in seen:
                seen.add(h["id"])
                out.append(dict(type="video", id=h["id"], title=h.get("title"), sub=h.get("sub"), duration=h.get("duration"),
                                thumb=h.get("thumb"), album=h.get("album"), artists=h.get("artists")))
            if len(out) >= n:
                break
        return out

    def current_item(self):
        """The highlighted item in whichever list has focus."""
        f = self.focused
        if not isinstance(f, OptionList) or f.highlighted is None:
            return None
        rows = {"results": self.rows, "history-list": self.hist_rows, "queue-list": self.queue_rows,
                "saved-list": [self.saved_play(e) for e in self.saved_rows], "library-list": self.lib_rows}.get(f.id)
        if rows is None or f.highlighted >= len(rows):
            return None
        return rows[f.highlighted]

    @on(OptionList.OptionSelected, "#results")
    def results_selected(self, ev):
        it = self.rows[ev.option_index]
        if it:
            self.activate(it, from_view=True)

    @on(OptionList.OptionSelected, "#history-list")
    def history_selected(self, ev):
        self.activate(self.hist_rows[ev.option_index])

    def activate(self, it, from_view=False):
        """enter on an item: a song from an album or a playlist plays that list as the queue, from it; a song on
        its own (a search, history, an artist's page) starts a fresh queue: the song, then its radio."""
        t = it.get("type", "video")
        if t == "likes-radio":
            self.cmd("script-message", "hum-likes-radio")
            self.notify("radio from your likes: looking up songs…", timeout=3)
            return
        if t != "video":
            self.open_item(it)
            return
        if from_view and (self.view or {}).get("kind") in ("album", "playlist"):
            songs = self.playable()
            at = next((k for k, x in enumerate(songs) if x is it), None)
            if at is not None:
                asyncio.create_task(self.play_list(songs, at))
                return
        asyncio.create_task(self.play_alone(it))

    async def play_alone(self, it):
        await mpv.aplay(self.c, [it], radio=True)
        self.notify(f"{it.get('title') or it['id']} · its radio follows", timeout=2)

    async def play_list(self, songs, at):
        await mpv.aplay(self.c, songs, at)

    @work(exclusive=True, group="browse")
    async def open_item(self, it):
        self.query_one("#browse-head", Static).update(Text(f"opening {it.get('title')}…", "grey50"))
        fn = dict(album=yt.album, artist=yt.artist, playlist=yt.playlist, channel=yt.channel)[it["type"]]
        try:
            v = await asyncio.to_thread(fn, it["id"])
            v.setdefault("kind", it["type"])
        except Exception as e:
            self.notify(f"could not open: {e}", severity="error")
            self.fill_browse(self.query_one("#results", OptionList).highlighted)
            return
        self.show("browse")
        self.open_view(v)
        self.query_one("#library-head", Static).update(Text("your library · enter open · a add · n next · u refresh", "grey50"))

    def on_key(self, ev: events.Key):
        f = self.focused
        if isinstance(f, Input):
            return
        lid = f.id if isinstance(f, OptionList) else None
        key = ev.character if ev.character and ev.character.isprintable() else ev.key
        handled = True
        if lid == "saved-list" and key in ("x", "delete", "P"):
            self.saved_key(key, f.highlighted)
        elif lid == "library-list" and key == "u":
            self.fill_library()
        elif lid == "library-list" and key in ("a", "n") and self.current_item() and self.current_item().get("type") != "likes-radio":
            self.add_container(self.current_item(), "append" if key == "a" else "next")
        elif lid in ("results", "history-list", "saved-list"):
            it = self.current_item()
            if key == "escape" or key == "backspace":
                if lid == "results" and self.stack:
                    self.view, hl = self.stack.pop()
                    self.fill_browse(hl)
                elif lid == "results":
                    self.query_one("#search").focus()
                else:
                    handled = False
            elif key == "a" and it:
                asyncio.create_task(self.enqueue([it], "append")) if it.get("type") == "video" else self.add_container(it, "append")
            elif key == "n" and it:
                asyncio.create_task(self.enqueue([it], "next")) if it.get("type") == "video" else self.add_container(it, "next")
            elif key == "P" and lid == "results":
                asyncio.create_task(self.enqueue(self.playable(), "replace"))
            elif key == "A" and lid == "results":
                asyncio.create_task(self.enqueue(self.playable(), "append"))
            elif key == "s" and lid == "results":
                self.key_ctrl_t()
            else:
                handled = False
        elif lid == "queue-list":
            ol = f
            i = ol.highlighted
            if key in ("d", "delete", "x") and i is not None:
                self.cmd("playlist-remove", i)
            elif key in ("J", "shift+down") and i is not None and i + 1 < len(self.queue_rows):
                self.cmd("playlist-move", i, i + 2)
                ol.highlighted = i + 1
            elif key in ("K", "shift+up") and i:
                self.cmd("playlist-move", i, i - 1)
                ol.highlighted = i - 1
            elif key == "C":
                self.cmd("playlist-clear")
            elif key == "s":
                asyncio.create_task(self.shuffle_upcoming())
            else:
                handled = False
        elif lid == "chapter-list":
            i = f.highlighted
            if key == "l" and i is not None:
                self.loop_chapter(i, toggle=True)
            elif key == "d" and i is not None:
                self.download("chapter", i)
            else:
                handled = False
        else:
            handled = False
        if handled:
            ev.stop()
            ev.prevent_default()

    def playable(self):
        ids = set(self.view.get("playable") or [])
        return [r for r in self.rows if r and r.get("type") == "video" and (not ids or r["id"] in ids)]

    @work(group="add")
    async def add_container(self, it, mode):
        fn = dict(album=yt.album, artist=yt.artist, playlist=yt.playlist, channel=yt.channel)[it["type"]]
        v = await asyncio.to_thread(fn, it["id"])
        ids = set(v.get("playable") or [])
        items = [i for s in v["sections"] for i in s["items"] if i["type"] == "video" and i["id"] in ids]
        await self.enqueue(items, mode)

    # ------------------------------------------------------------------ queue
    def fill_queue(self):
        ol = self.query_one("#queue-list", OptionList)
        pl = self.st.get("playlist") or []
        rows = []
        opts = []
        for i, e in enumerate(pl):
            vid = yt.vid_of(e.get("filename", ""))
            m = dict(self.meta.get(vid) or {}, id=vid, type="video")
            if not m.get("title"):
                m["title"] = e.get("title") or e.get("filename")
            rows.append(m)
            opts.append(Option(item_prompt(m, "▶ " if e.get("current") else "  ")))
        keep = ol.highlighted
        self.queue_rows = rows
        ol.clear_options()
        ol.add_options(opts)
        if rows:
            cur = next((i for i, e in enumerate(pl) if e.get("current")), 0)
            ol.highlighted = keep if keep is not None and keep < len(rows) and self.focused is ol else cur
        n = len(rows)
        cur = self.st.get("playlist-pos")
        left = sum((r.get("duration") or 0) for r in rows[(cur or 0):]) if rows else 0
        self.query_one("#queue-head", Static).update(Text(
            f"{n} tracks · {clock(left)} left · enter play · d remove · J/K move · s shuffle · C clear" if n else "queue empty", "grey50"))

    @on(OptionList.OptionSelected, "#queue-list")
    def queue_selected(self, ev):
        self.cmd("playlist-play-index", ev.option_index)
        self.cmd("set_property", "pause", False)

    async def shuffle_upcoming(self):
        pos = self.st.get("playlist-pos") or 0
        cnt = self.st.get("playlist-count") or 0
        import random
        # Fisher-Yates in place: for each spot after the current track, move a random later entry there.
        # The commands go out together (mpv runs them in order): one round trip, not one per track.
        moves = []
        for t in range(pos + 1, cnt - 1):
            r = random.randrange(t, cnt)
            if r != t:
                moves.append(self.c.command("playlist-move", r, t))
        failed = sum(isinstance(r, Exception) for r in await asyncio.gather(*moves, return_exceptions=True))
        if failed:                                         # (the queue changed meanwhile, from the widget or the CLI)
            self.notify(f"shuffled, but {failed} move{'s' * (failed > 1)} failed: the queue changed meanwhile", severity="warning")
        else:
            self.notify("shuffled upcoming tracks", timeout=2)

    # ------------------------------------------------------------------ library
    @work(exclusive=True, group="library")
    async def fill_library(self):
        from . import account
        head = self.query_one("#library-head", Static)
        ol = self.query_one("#library-list", OptionList)
        if not account.signed_in():
            ol.clear_options()
            self.lib_rows = []
            head.update(Text("your YouTube Music library: sign in first, with  hum login  in a shell", "grey50"))
            return
        head.update(Text("your library: loading…", "grey50"))
        try:
            sections = await asyncio.to_thread(yt.library)
        except Exception as e:
            head.update(Text(f"your library: {e} · u: try again", "red"))
            return
        self.lib_at = time.time()
        keep = ol.highlighted
        ol.clear_options()
        rows, opts = [], []
        for s in sections:
            if not s["items"]:
                continue
            opts.append(Option(Text(("" if not opts else "\n") + f"{s['title'].upper()}  {len(s['items'])}", "bold grey50"), disabled=True))
            rows.append(None)
            for it in s["items"]:
                opts.append(Option(item_prompt(it)))
                rows.append(it)
        self.lib_rows = rows
        ol.add_options(opts)
        ol.highlighted = keep if keep is not None and keep < len(rows) and rows[keep] else next((i for i, r in enumerate(rows) if r), None)
        head.update(Text("your library · enter open · a add · n next · u refresh", "grey50"))

    @on(OptionList.OptionSelected, "#library-list")
    def library_selected(self, ev):
        it = self.lib_rows[ev.option_index]
        if it:
            if it.get("type") not in ("video", "likes-radio"):   # (it opens in the search tab, once loaded)
                self.query_one("#library-head", Static).update(Text(f"opening {it.get('title')}…", "grey50"))
            self.activate(it)

    # ------------------------------------------------------------------ saved
    @work(exclusive=True, group="saved")
    async def fill_saved(self, keep=None):
        """Music/hum, newest first: songs (they play offline), and chapters (they play their mix from there)."""
        from . import download
        rows = await asyncio.to_thread(download.library, self.cfg)
        self.saved_rows, self.saved_armed = rows, None
        ol = self.query_one("#saved-list", OptionList)
        hl = ol.highlighted
        ol.clear_options()
        acc = ACCENT
        for e in rows:
            t = Text(no_wrap=True, overflow="ellipsis")
            t.append("✓ " if e["start"] is None else "§ ", acc if e["start"] is None else "grey50")
            t.append(e["title"], "bold")
            t.append("\n  ")
            if e["start"] is None:
                t.append(" · ".join(x for x in (e["artist"], e["album"]) if x) or "song", "grey58")
            else:
                t.append(" · ".join(x for x in (e["artist"], "from " + (e["album"] or "a mix")) if x), "grey58")
            if e["duration"]:
                t.append("  " + clock(e["duration"]), "grey46")
            ol.add_option(Option(t))
        if rows:
            ol.highlighted = min(keep if keep is not None else (hl or 0), len(rows) - 1)
        songs = sum(e["start"] is None for e in rows)
        mb = sum(e["size"] for e in rows) / 1e6
        self.query_one("#saved-head", Static).update(Text(
            f"{songs} songs · {len(rows) - songs} chapters · {mb:.0f} MB · enter play · P all songs · a add · n next · x delete"
            if rows else
            "nothing saved yet · ⤓ (D) saves the song playing, the widget's SAVE ALL everything up next", "grey50"))

    def saved_play(self, e):
        """The queue item for a saved row: the song (offline), or a chapter's mix from that chapter."""
        if e["start"] is None:
            return dict(type="video", id=e["vid"], title=e["title"], sub=e["artist"], album=e["album"], duration=e["duration"])
        m = self.meta.get(e["vid"]) or {}                  # the mix as hum knows it, else from the file's tags
        return dict(type="video", id=e["vid"], title=m.get("title") or e["album"] or e["title"],
                    sub=m.get("sub") or e["albumartist"] or e["artist"], start=e["start"])

    @on(OptionList.OptionSelected, "#saved-list")
    def saved_selected(self, ev):
        e = self.saved_rows[ev.option_index]
        if e["start"] is not None and self.st.get("vid") == e["vid"]:
            self.cmd("seek", e["start"], "absolute")       # that mix is playing: just go there (and play)
            self.cmd("set_property", "pause", False)
            return
        if e["start"] is None:                             # a saved song: the saved songs are the playlist, from it
            songs = [r for r in self.saved_rows if r["start"] is None]
            asyncio.create_task(self.play_list([self.saved_play(r) for r in songs], songs.index(e)))
            return
        asyncio.create_task(self.play_alone(self.saved_play(e)))

    def saved_key(self, key, i):
        if key == "P":                                     # every saved song, as the queue: an offline playlist
            songs = [self.saved_play(e) for e in self.saved_rows if e["start"] is None]
            if songs:
                asyncio.create_task(self.play_list(songs, 0))
                self.notify(f"playing your {len(songs)} saved songs, offline")
            return
        if i is None or i >= len(self.saved_rows):
            return
        e = self.saved_rows[i]
        armed = self.saved_armed
        if not armed or armed[0] != e["key"] or time.monotonic() - armed[1] > 3:   # x twice (within 3 s): no undo
            self.saved_armed = (e["key"], time.monotonic())
            self.notify(f"press x again to delete {e['file']}", timeout=3)
            return
        self.saved_armed = None
        self.delete_saved(e, i)

    @work(group="saved-delete")
    async def delete_saved(self, e, i):
        """Off the UI thread: the media scan that follows a delete can take a while."""
        from . import download
        try:
            await asyncio.to_thread(download.delete, e["key"], self.cfg)
            self.notify(f"deleted {e['file']}")
        except Exception as ex:
            self.notify(f"could not delete {e['file']}: {ex}", severity="error")
        self.cmd("script-message", "hum-saved")            # the player streams it again; ✓ turns back to ⤓
        self.fill_saved(keep=i)

    # ------------------------------------------------------------------ history
    def fill_history(self):
        ol = self.query_one("#history-list", OptionList)
        self.hist_rows = self.recent(200)
        ol.clear_options()
        ol.add_options([Option(item_prompt(h)) for h in self.hist_rows])
        if self.hist_rows:
            ol.highlighted = 0

    # ------------------------------------------------------------------ actions
    def action_toggle(self):
        self.cmd("cycle", "pause")

    def action_next(self):
        self.cmd("script-message", "hum-skip", "next")    # the daemon knows the chapters (and ⏭ twice)

    def action_prev(self):
        self.cmd("script-message", "hum-skip", "prev")

    @work(group="like")
    async def action_like(self):
        """l: like the song playing on YouTube Music (signed in)."""
        from . import account
        if not account.signed_in():
            self.notify("sign in first: hum login", timeout=3)
            return
        vid = yt.vid_of(await self.c.get("path") or "")
        if not vid:
            return
        try:
            await asyncio.to_thread(yt.rate, vid, "like")
            self.notify("♥ liked on YouTube Music", timeout=2)
            self.cmd("script-message", "hum-liked", vid, "like")   # (the widget's ♥ lights up)
        except Exception as e:
            self.notify(f"could not like it: {e}", severity="error", timeout=4)

    def action_even(self):
        """V: even volume on / off (loud and quiet songs levelled to a similar loudness)."""
        self.cmd("script-message", "hum-even", "toggle")

    def action_sleep(self):
        """z: the sleep timer, off → 15 → 30 → 60 min → the end of this song → off."""
        self.cmd("script-message", "hum-sleep", "cycle")

    def action_next_track(self):
        self.cmd("script-message", "hum-skip", "next", "track")

    def action_prev_track(self):
        self.cmd("script-message", "hum-skip", "prev", "track")

    def action_seek(self, s):
        self.cmd("seek", s, "relative")

    def action_vol(self, d):
        self.cmd("add", "volume", d)

    def action_autoplay(self):
        """R: off → the last song's radio → your likes (signed in) → off."""
        from . import account
        on_, frm = self.st.get("autoplay"), self.st.get("radio-from") or "song"
        if not on_:
            nxt = ("song", True)
        elif frm == "song" and account.signed_in():
            nxt = ("likes", True)
        else:
            nxt = ("song", False)
        self.cmd("set_property", "user-data/hum/radio-from", nxt[0])
        self.cmd("set_property", "user-data/hum/autoplay", nxt[1])
        self.notify("autoplay off" if not nxt[1] else "autoplay: the last song's radio, the queue never runs dry"
                    if nxt[0] == "song" else "autoplay: your likes, and songs like them", timeout=2)

    @work(group="radio", exclusive=True)                    # (a newer r replaces one still looking)
    async def action_radio(self):
        if self.focused and self.focused.id == "library-list" and (self.current_item() or {}).get("type") == "likes-radio":
            self.activate(self.current_item())
            return
        it = self.current_item() if self.focused and self.focused.id in ("results", "history-list") else None
        if it and it.get("type") != "video":
            it = None
        seed = it or (dict(self.meta.get(self.st.get("vid")) or {}, id=self.st.get("vid")) if self.st.get("vid") else None)
        if not seed:
            self.notify("pick a song first", severity="warning")
            return
        self.notify(f"radio from {seed.get('title') or seed['id']}…", timeout=2)
        try:
            tracks = await asyncio.to_thread(yt.radio, seed["id"])
        except Exception as e:
            self.notify(f"radio failed: {e}", severity="error")
            return
        if not tracks:
            self.notify("no radio for that one", severity="warning")
            return
        if not it and self.st.get("vid") != seed["id"]:
            return                                         # another song started meanwhile: its queue stays
        if it:
            await self.enqueue([seed] + tracks, "replace")
        else:
            await self.c.command("playlist-clear")
            await self.enqueue(tracks, "append")

    def chapter_list(self):
        return chapters.parse(self.st.get("chapter-list"), self.st.get("duration"))

    def check_action(self, action, parameters):
        if action == "chapters":                          # hide "c chapters" from the footer when there are none
            return bool(self.st.get("chapter-list"))
        return True

    def action_chapters(self):
        self.show("chapters")

    def fill_chapters(self):
        ol = self.query_one("#chapter-list", ChapterList)
        chs = self.chapter_list()
        cur = self.st.get("chapter")
        cur = cur if isinstance(cur, int) else -1
        looping = chapters.mode(self.st.get("loop-file"), self.st.get("ab-loop-a")) == "chapter"
        acc = rgb(self.accent)
        w = len(str(len(chs)))
        tw = max((len(clock(c["start"])) for c in chs), default=4)
        d = self.st.get("download")
        saving = d.get("i", -1) if isinstance(d, dict) and d.get("vid") == self.st.get("vid") else -1
        from . import download
        vid = self.st.get("vid")
        opts = []
        for i, c in enumerate(chs):
            now = i == cur
            lit = now and looping
            opts.append(Option(Text.assemble(
                (" ⟲ ", "bold " + acc if lit else "grey50"), (" ✓  " if i != saving and download.saved(vid, c, self.cfg) else " ⤓  ",
                 "bold " + acc if i == saving else acc if download.saved(vid, c, self.cfg) else "grey50"),
                ("▶ " if now else "  ", "bold " + acc),
                (f"{i + 1:>{w}}  ", "grey85" if now else "grey58"), (f"{clock(c['start']):>{tw}}  ", "grey85" if now else "grey58"),
                (c["title"], "bold " + acc if now else ""), (f"  {clock(c['end'] - c['start'])}", "grey85" if now else "grey50"),
                (f"  ⤓ {d.get('pct', 0)}%" if i == saving and d.get("stage") == "fetching" else "  ⤓ saving" if i == saving else "",
                 "bold " + acc))))
        keep = ol.highlighted
        ol.clear_options()
        ol.add_options(opts)
        if chs:
            ol.highlighted = keep if keep is not None and keep < len(chs) and self.focused is ol else max(cur, 0)
        title = (self.meta.get(self.st.get("vid")) or {}).get("title") or self.st.get("media-title") or ""
        if chs:
            head = f"{len(chs)} chapters{' · looping ' + str(cur + 1) if looping and cur >= 0 else ''} · enter play · l loop · d save"
        else:
            head = "this track has no chapters" + (f" · {title}" if title else "")
        self.query_one("#chapters-head", Static).update(Text(head, "grey50"))

    @on(OptionList.OptionSelected, "#chapter-list")
    def chapter_selected(self, ev):
        ol = self.query_one("#chapter-list", ChapterList)
        press, ol.press = ol.press, None
        if press == "loop":
            self.loop_chapter(ev.option_index, toggle=True)
            return
        if press == "download":
            self.download("chapter", ev.option_index)
            return
        for c in chapters.jump(self.chapter_list(), ev.option_index):
            self.cmd(*c)

    def dl_label(self):
        """"⤓ 42%" while a download runs ("⤓ saving" at the end, "+1" when another waits), else ""."""
        d = self.st.get("download")
        if not isinstance(d, dict):
            return ""
        return ("⤓ " + (f"{d.get('pct', 0)}%" if d.get("stage") == "fetching" else "saving")
                + (f" {d['batch'][0]}/{d['batch'][1]}" if d.get("batch") else "") + (f" +{d['queued']}" if d.get("queued") else ""))

    def song_saved(self):
        """Is the song playing in Music/hum already? (the now view's ⤓ turns into ✓)"""
        from . import download
        vid = self.st.get("vid")
        return bool(vid) and download.saved(vid, cfg=self.cfg)

    def download(self, kind, i=None):
        """Ask the daemon to save the song or chapter i to Music/hum (it reports back via hum-status)."""
        self.cmd("script-message", "hum-download", kind, "" if i is None else str(i))

    def action_download(self):
        chs = self.chapter_list()
        cur = self.st.get("chapter")
        title = (self.meta.get(self.st.get("vid")) or {}).get("title") or self.st.get("media-title") or ""
        choices = []
        if chs and isinstance(cur, int) and 0 <= cur < len(chs):
            choices.append(("chapter", "⤓ this chapter", f"{cur + 1}. {chapters.clean(chs[cur]['title'])}"))
        choices.append(("song", "⤓ the whole video" if choices else "⤓ this song", title))
        pl = self.st.get("playlist") or []
        pos = next((k for k, e in enumerate(pl) if e.get("current")), 0)
        from . import download
        left = download.to_save(mpv._ids(pl[pos:]), self.cfg)   # up next (this one included) not saved yet
        n = len(left)
        d = self.st.get("download")
        if isinstance(d, dict) and d.get("batch"):
            choices.append(("queue", "■ stop the queue download", f"at {d['batch'][0]} of {d['batch'][1]}"))
        elif left and left != [self.st.get("vid")]:        # (more than this song alone: its own ⤓ covers that)
            choices.append(("queue", "⤓ everything up next", f"{n} song{'s' * (n > 1)} not saved yet, from this one on"))
        if len(choices) == 1:
            self.download("song")
            return
        vid = self.st.get("vid")

        def done(kind):
            self.refocus()                                 # Textual would focus the hidden search box
            if kind and kind != "queue" and self.st.get("vid") != vid:
                self.notify("the song changed meanwhile: nothing saved", severity="warning")
            elif kind:
                self.download(kind, cur if kind == "chapter" else None)
        self.push_screen(Download(choices), done)

    def refocus(self):
        """Give the view's own list the keys again (none on now / lyrics)."""
        key = self.query_one(ContentSwitcher).current
        target = dict(browse="#results", queue="#queue-list", history="#history-list", chapters="#chapter-list",
                      saved="#saved-list").get(key)
        self.call_after_refresh(lambda: self.query_one(target).focus() if target else self.screen.set_focus(None))

    def loop_chapter(self, i, toggle=False):
        chs = self.chapter_list()
        if not 0 <= i < len(chs):
            return
        if toggle and chapters.mode(self.st.get("loop-file"), self.st.get("ab-loop-a")) == "chapter" and self.st.get("chapter") == i:
            self.set_loop("off")
            return
        self.set_loop("chapter", i)
        for c in chapters.jump(chs, i):
            self.cmd(*c)

    def set_loop(self, new, i=None):
        chs = self.chapter_list()
        i = self.st.get("chapter") if i is None else i
        for c in chapters.set_mode(new, chs, i if isinstance(i, int) else -1):
            self.cmd(*c)
        self.st["loop-file"] = "inf" if new == "track" else "no"
        self.notify({"off": "loop off", "track": "repeat track · L for off",
                     "chapter": f"looping {chs[i]['title'] if chs and isinstance(i, int) and 0 <= i < len(chs) else 'chapter'} · L for the track"}[new], timeout=3)

    def action_loop(self):
        ch = self.st.get("chapter")
        has = isinstance(ch, int) and ch >= 0 and bool(self.st.get("chapter-list"))
        self.set_loop(chapters.next_mode(chapters.mode(self.st.get("loop-file"), self.st.get("ab-loop-a")), has))

    def action_most_replayed(self):
        vid = self.st.get("vid")
        h = (self.extras.get(vid) or {}).get("heatmap")
        dur = self.st.get("duration")
        if not h or not dur:
            self.notify("no 'most replayed' data for this track", timeout=2)
            return
        self.cmd("seek", peak_of(h) * dur, "absolute")

    async def action_quit_all(self):
        if self.c:
            try:
                await self.c.command("script-message", "hum-quit")   # the player saves its spot, then stops
            except mpv.MpvError:
                pass
        self.exit()


def run():
    HumApp().run()
