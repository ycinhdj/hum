"""The hum player (Textual). A thin client: playback lives in the daemon's mpv, so closing this keeps the music."""
from __future__ import annotations

import asyncio
import bisect
import json
import time

from rich.style import Style
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.widget import Widget
from textual.widgets import ContentSwitcher, Footer, Input, OptionList, Static
from textual.widgets.option_list import Option

from . import art, config, daemon, mpv, paths, yt

ICON = dict(video="♪", album="◉", artist="☻", playlist="≡", channel="▣")
SPARK = " ▁▂▃▄▅▆▇█"
TABS = [("browse", "search"), ("queue", "queue"), ("now", "now"), ("history", "history")]


def fmt(t):
    if t is None:
        return "--:--"
    t = int(t)
    return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def peak_of(heat):
    """Where the 'most replayed' peak is, as a fraction of the track; the first 5% is skipped (every video peaks at its start)."""
    skip = len(heat) // 20
    i = max(range(skip, len(heat)), key=heat.__getitem__)
    return (i + 0.5) / len(heat)


def item_prompt(it, mark=""):
    """Two lines: the title, then artist · album · length (dim), like a phone music app."""
    kind = it.get("type", "video")
    t = Text(no_wrap=True, overflow="ellipsis")
    t.append(mark or (ICON.get(kind, "♪") + " "), "bold magenta" if mark.strip() else ("cyan" if kind == "video" else "magenta"))
    t.append(it.get("title") or it.get("id") or "?", "bold")
    t.append("\n  ")
    sub = [x for x in (it.get("sub"), it.get("album") if kind == "video" else None) if x]
    t.append(" · ".join(sub) or kind, "grey58")
    if it.get("duration"):
        t.append("  " + fmt(it["duration"]), "grey46")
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
    def render_tabs(self, current):
        t = Text(no_wrap=True, overflow="crop")
        t.append(" hum ", "bold black on magenta")
        for i, (key, label) in enumerate(TABS):
            on_ = key == current
            t.append(" ")
            t.append(f" {i + 1} {label} ", "bold reverse cyan" if on_ else "grey62")
        self.update(t)

    def on_click(self, ev: events.Click):
        x = 6
        for key, label in TABS:
            w = len(label) + 4
            if x <= ev.x < x + w:
                self.app.show(key)
                return
            x += w + 1


class Bar(Widget):
    """Now playing: title line, most-replayed sparkline, seek bar (chapters + loop marked), status line."""

    DEFAULT_CSS = "Bar { height: 4; padding: 0 1; }"

    def render(self):
        a = self.app
        w = max(10, self.size.width - 2)
        st = a.st
        out = Text(no_wrap=True, overflow="ellipsis")
        vid = st.get("vid")
        m = a.meta.get(vid) or {}
        if vid:
            out.append("⏸ " if st.get("pause") else "▶ ", "bold magenta")
            out.append(m.get("title") or st.get("media-title") or vid, "bold")
            if m.get("sub"):
                out.append("  " + m["sub"], "cyan")
        else:
            out.append("  nothing playing — / to search", "grey50")
        out.append("\n")
        pos, dur = st.get("time-pos"), st.get("duration") or m.get("duration")
        frac = (pos or 0) / dur if dur else 0
        heat = a.extras.get(vid, {}).get("heatmap") if vid else None
        if heat:
            line = Text(no_wrap=True)
            for i in range(w):
                v = heat[min(len(heat) - 1, int(i * len(heat) / w))]
                line.append(SPARK[min(8, int(v * 8.99))], "magenta" if i / w <= frac else "grey35")
            out.append(line)
        out.append("\n")
        chap_cols = set()
        for c in st.get("chapter-list") or []:
            if dur and c.get("time", 0) > 0:
                chap_cols.add(int(c["time"] / dur * w))
        la, lb = st.get("ab-loop-a"), st.get("ab-loop-b")
        loop = (la, lb) if isinstance(la, (int, float)) and isinstance(lb, (int, float)) and dur else None
        filled = int(frac * w)
        for i in range(w):
            ch = "┃" if i in chap_cols else "━"
            in_loop = loop and loop[0] / dur * w <= i < loop[1] / dur * w
            style = ("bold magenta" if i <= filled else "grey35") if not in_loop else ("bold yellow" if i <= filled else "yellow")
            out.append("●" if i == filled and dur else ch, style)
        out.append("\n")
        left = f"{fmt(pos)} / {fmt(dur)}"
        chap = st.get("chapter")
        cl = st.get("chapter-list") or []
        if isinstance(chap, int) and 0 <= chap < len(cl):
            left += f"  §{chap + 1}/{len(cl)} {cl[chap].get('title', '')}"
        flags = []
        if loop:
            flags.append("⟲ loop")
        if st.get("autoplay"):
            flags.append("∞ radio")
        flags.append(f"vol {int(st.get('volume') or 0)}")
        n, cnt = st.get("playlist-pos"), st.get("playlist-count") or 0
        if cnt:
            flags.append(f"{(n if n is not None and n >= 0 else 0) + 1}/{cnt}")
        right = "  ".join(flags)
        room = w - len(right) - 1
        out.append(left[:room].ljust(room), "grey70")
        out.append(" " + right, "grey62")
        return out

    def on_click(self, ev: events.Click):
        a = self.app
        dur = a.st.get("duration")
        off = ev.get_content_offset(self)
        if off and off.y in (1, 2) and dur:                  # the heatmap row and the seek bar
            frac = max(0.0, min(1.0, off.x / max(1, self.content_size.width)))
            a.cmd("seek", frac * dur, "absolute")


class Lyrics(Widget):
    DEFAULT_CSS = "Lyrics { height: 1fr; padding: 0 1; text-align: center; }"

    def render(self):
        a = self.app
        vid = a.st.get("vid")
        lyr = a.lyrics.get(vid) if vid else None
        h, w = self.size.height, self.size.width - 2
        t = Text(justify="center", overflow="fold")
        if not vid:
            return t
        if lyr is None:
            return Text("\n♪ looking for lyrics…", "grey50", justify="center")
        if lyr.get("synced"):
            lines = lyr["synced"]
            ms = int((a.st.get("time-pos") or 0) * 1000)
            cur = bisect.bisect_right([l[0] for l in lines], ms) - 1
            top = max(0, cur - h // 2 + 1)
            for i in range(top, min(len(lines), top + h - 1)):
                style = "bold magenta" if i == cur else ("grey62" if i > cur else "grey42")
                t.append((lines[i][1] or "♪")[: max(1, w)] + "\n", style)
            t.append(lyr.get("source") or "", "grey35 italic")
            return t
        if lyr.get("plain"):
            lines = lyr["plain"].splitlines()
            dur = a.st.get("duration") or 1
            off = int((a.st.get("time-pos") or 0) / dur * max(0, len(lines) - h + 2))
            for ln in lines[off: off + h - 1]:
                t.append(ln + "\n", "grey70")
            t.append((lyr.get("source") or "") + " · not timed", "grey35 italic")
            return t
        return Text("\n" + ("instrumental" if lyr.get("instrumental") else "no lyrics found"), "grey50", justify="center")


class Now(Widget):
    DEFAULT_CSS = """
    Now { layout: vertical; }
    Now > Horizontal { height: auto; }
    #art { width: auto; height: auto; margin: 1 1 0 1; }
    #meta { width: 1fr; height: auto; margin: 1 1 0 1; }
    """

    def compose(self):
        with Horizontal():
            yield Static(id="art")
            yield Static(id="meta")
        yield Lyrics()

    def art_size(self):
        w, h = self.size.width, self.size.height
        cols = max(8, min(w * 2 // 5 if w >= 70 else w // 3, (h // 2) * 2, 48))
        return cols, cols // 2

    def update_view(self):
        a = self.app
        vid = a.st.get("vid")
        m = a.meta.get(vid) or {}
        cols, rows = self.art_size()
        f = a.covers.get(vid)
        self.query_one("#art", Static).update(art.render(f, cols, rows) if f else art.placeholder(cols, rows))
        t = Text()
        if vid:
            t.append((m.get("title") or a.st.get("media-title") or vid) + "\n", "bold")
            if m.get("sub"):
                t.append(m["sub"] + "\n", "cyan")
            if m.get("album"):
                t.append(m["album"] + "\n", "grey62")
            ex = a.extras.get(vid) or {}
            if ex.get("heatmap"):
                t.append(f"\nmost replayed ≈ {fmt(peak_of(ex['heatmap']) * (a.st.get('duration') or ex.get('duration') or 0))}  (m)\n", "grey50")
            cl = a.st.get("chapter-list") or []
            if cl:
                t.append(f"{len(cl)} chapters  (c)\n", "grey50")
            if a.skips.get(vid):
                t.append(f"SponsorBlock: {len(a.skips[vid])} non-music part(s) skipped\n", "grey50")
            t.append(f"\nyoutu.be/{vid}", "grey35")
        self.query_one("#meta", Static).update(t)
        self.query_one(Lyrics).refresh()

    def on_resize(self):
        self.update_view()


class Chapters(ModalScreen):
    DEFAULT_CSS = """
    Chapters { align: center middle; }
    Chapters > OptionList { width: 90%; max-width: 80; height: auto; max-height: 80%; border: round magenta; }
    """
    BINDINGS = [Binding("escape,c,q", "dismiss", "close"), Binding("l", "loop", "loop chapter")]

    def __init__(self, chapters, current):
        super().__init__()
        self.chapters, self.current = chapters, current

    def compose(self):
        ol = OptionList(*[Option(Text.assemble((f"{fmt(c.get('time'))}  ", "grey50"), (c.get("title") or f"part {i + 1}", "bold" if i == self.current else "")))
                          for i, c in enumerate(self.chapters)])
        ol.border_title = "chapters · enter jump · l loop"
        yield ol

    def on_mount(self):
        if isinstance(self.current, int) and self.current >= 0:
            self.query_one(OptionList).highlighted = self.current

    @on(OptionList.OptionSelected)
    def jump(self, ev):
        self.app.cmd("seek", self.chapters[ev.option_index]["time"], "absolute")
        self.dismiss()

    def action_loop(self):
        i = self.query_one(OptionList).highlighted
        if i is not None:
            self.app.loop_chapter(i)
        self.dismiss()


class HumApp(App):
    TITLE = "hum"
    CSS = """
    Screen { background: $background; }
    Tabs { height: 1; padding: 0 0; }
    ContentSwitcher { height: 1fr; }
    #browse, #queue, #history { layout: vertical; }
    #search { border: round $primary 50%; height: 3; margin: 0 0; }
    #search:focus { border: round magenta; }
    .head { height: 1; padding: 0 1; color: $text-muted; text-wrap: nowrap; text-overflow: ellipsis; }
    OptionList { height: 1fr; border: none; padding: 0 0; background: $background; text-wrap: nowrap; text-overflow: ellipsis; }
    OptionList:focus { border: none; }
    Bar { border-top: solid magenta 40%; height: 5; }
    """
    BINDINGS = [
        Binding("space", "toggle", "play/pause"),
        Binding("full_stop,]", "next", "next"),
        Binding("comma,[", "prev", "prev"),
        Binding("slash", "search", "search"),
        Binding("1", "show('browse')", "search", show=False),
        Binding("2", "show('queue')", "queue", show=False),
        Binding("3", "show('now')", "now", show=False),
        Binding("4", "show('history')", "history", show=False),
        Binding("tab", "cycle_tab", "tab", show=False, priority=True),
        Binding("left", "seek(-10)", "-10s", show=False),
        Binding("right", "seek(10)", "+10s", show=False),
        Binding("plus,equals_sign", "vol(5)", "vol+", show=False),
        Binding("minus", "vol(-5)", "vol-", show=False),
        Binding("r", "radio", "radio"),
        Binding("R", "autoplay", "autoplay", show=False),
        Binding("c", "chapters", "chapters", show=False),
        Binding("L", "loop", "loop", show=False),
        Binding("m", "most_replayed", "most replayed", show=False),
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
        self.skips: dict = {}
        self.scope = self.cfg["scope"]
        self.stack: list = []                    # browse history: [(view, highlighted)]
        self.view = None
        self.rows: list = []                     # items behind the browse list's options (None = header)
        self.hist_rows: list = []
        self.queue_rows: list = []
        self.dirty = set()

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
            yield Now(id="now")
            with Vertical(id="history"):
                yield Static("recently played · enter play · a add · n next · r radio", classes="head")
                yield OptionList(id="history-list")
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
        for p in ("path", "pause", "duration", "volume", "playlist", "playlist-pos", "playlist-count", "media-title",
                  "chapter-list", "chapter", "ab-loop-a", "ab-loop-b", mpv.META, "user-data/hum/autoplay"):
            await self.c.observe(p, self.on_prop)
        await self.c.observe("time-pos", self.on_time)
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
        key = "autoplay" if name == "user-data/hum/autoplay" else name
        self.st[key] = value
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
        self.dirty.add("bar")

    def on_time(self, _, value):
        self.st["time-pos"] = value

    def tick(self):
        bar = self.query_one(Bar)
        bar.refresh()
        if self.query_one(ContentSwitcher).current == "now":
            self.query_one(Lyrics).refresh()
        if "queue" in self.dirty:
            self.fill_queue()
        if "now" in self.dirty:
            self.query_one(Now).update_view()
        self.dirty.clear()

    def track_changed(self, vid):
        self.fetch_track_extras(vid)

    @work(group="extras")
    async def fetch_track_extras(self, vid):
        m = self.meta.get(vid) or {}
        async def cover():
            self.covers[vid] = await asyncio.to_thread(art.fetch, vid, m.get("thumb"))
            self.dirty.add("now")
        async def lyr():
            if vid not in self.lyrics:
                try:
                    self.lyrics[vid] = await asyncio.to_thread(yt.lyrics, vid, m.get("title"), m.get("sub"), m.get("duration"))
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
        target = dict(browse="#results", queue="#queue-list", history="#history-list").get(key)
        if key == "history":
            self.fill_history()
        if key == "now":
            self.query_one(Now).update_view()
        if target:
            self.query_one(target).focus()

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
                if kind == "video":
                    await self.enqueue([v], "play")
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

    def recent(self, n):
        seen, out = set(), []
        for line in reversed(daemon._tail(paths.state("history.jsonl"), 500)):
            try:
                h = json.loads(line)
            except ValueError:
                continue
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
        rows = {"results": self.rows, "history-list": self.hist_rows, "queue-list": self.queue_rows}.get(f.id)
        if rows is None or f.highlighted >= len(rows):
            return None
        return rows[f.highlighted]

    @on(OptionList.OptionSelected, "#results")
    def results_selected(self, ev):
        it = self.rows[ev.option_index]
        if it:
            self.activate(it)

    @on(OptionList.OptionSelected, "#history-list")
    def history_selected(self, ev):
        self.activate(self.hist_rows[ev.option_index])

    def activate(self, it):
        t = it.get("type", "video")
        if t == "video":
            asyncio.create_task(self.enqueue([it], "play"))
        else:
            self.open_item(it)

    @work(exclusive=True, group="browse")
    async def open_item(self, it):
        self.query_one("#browse-head", Static).update(Text(f"opening {it.get('title')}…", "grey50"))
        fn = dict(album=yt.album, artist=yt.artist, playlist=yt.playlist, channel=yt.channel)[it["type"]]
        try:
            v = await asyncio.to_thread(fn, it["id"])
        except Exception as e:
            self.notify(f"could not open: {e}", severity="error")
            self.fill_browse(self.query_one("#results", OptionList).highlighted)
            return
        self.show("browse")
        self.open_view(v)

    def on_key(self, ev: events.Key):
        f = self.focused
        if isinstance(f, Input):
            return
        lid = f.id if isinstance(f, OptionList) else None
        key = ev.character if ev.character and ev.character.isprintable() else ev.key
        handled = True
        if lid in ("results", "history-list"):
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
            f"{n} tracks · {fmt(left)} left · enter play · d remove · J/K move · s shuffle · C clear" if n else "queue empty", "grey50"))

    @on(OptionList.OptionSelected, "#queue-list")
    def queue_selected(self, ev):
        self.cmd("playlist-play-index", ev.option_index)
        self.cmd("set_property", "pause", False)

    async def shuffle_upcoming(self):
        pos = self.st.get("playlist-pos") or 0
        cnt = self.st.get("playlist-count") or 0
        import random
        idx = list(range(pos + 1, cnt))
        random.shuffle(idx)
        # move each picked entry to the end, in the shuffled order
        for k, i in enumerate(idx):
            await self.c.command("playlist-move", i - sum(1 for j in idx[:k] if j < i), cnt)
        self.notify("shuffled upcoming tracks", timeout=2)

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
        self.cmd("playlist-next", "force")

    def action_prev(self):
        if (self.st.get("time-pos") or 0) > 5:
            self.cmd("seek", 0, "absolute")
        else:
            self.cmd("playlist-prev", "force")

    def action_seek(self, s):
        self.cmd("seek", s, "relative")

    def action_vol(self, d):
        self.cmd("add", "volume", d)

    def action_autoplay(self):
        on_ = not self.st.get("autoplay")
        self.cmd("set_property", "user-data/hum/autoplay", on_)
        self.notify("radio autoplay " + ("on: the queue never runs dry" if on_ else "off"), timeout=2)

    @work(group="radio")
    async def action_radio(self):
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
        if it:
            await self.enqueue([seed] + tracks, "replace")
        else:
            await self.c.command("playlist-clear")
            await self.enqueue(tracks, "append")

    def action_chapters(self):
        cl = self.st.get("chapter-list") or []
        if not cl:
            self.notify("no chapters in this track", timeout=2)
            return
        self.push_screen(Chapters(cl, self.st.get("chapter")))

    def loop_chapter(self, i):
        cl = self.st.get("chapter-list") or []
        a = cl[i]["time"]
        b = cl[i + 1]["time"] if i + 1 < len(cl) else self.st.get("duration")
        self.cmd("set_property", "ab-loop-a", a)
        self.cmd("set_property", "ab-loop-b", b)
        self.cmd("seek", a, "absolute")
        self.notify(f"looping {cl[i].get('title') or f'part {i + 1}'} · L to stop", timeout=3)

    def action_loop(self):
        if isinstance(self.st.get("ab-loop-a"), (int, float)):
            self.cmd("set_property", "ab-loop-a", "no")
            self.cmd("set_property", "ab-loop-b", "no")
            self.notify("loop off", timeout=2)
            return
        ch = self.st.get("chapter")
        if isinstance(ch, int) and ch >= 0 and self.st.get("chapter-list"):
            self.loop_chapter(ch)
        else:
            self.cmd("set_property", "loop-file", "inf" if self.st.get("loop-file") != "inf" else "no")
            self.st["loop-file"] = "inf" if self.st.get("loop-file") != "inf" else "no"
            self.notify("repeat track " + ("on" if self.st["loop-file"] == "inf" else "off"), timeout=2)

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
                await self.c.command("quit")
            except mpv.MpvError:
                pass
        self.exit()


def run():
    HumApp().run()
