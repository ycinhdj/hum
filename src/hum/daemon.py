"""The background half of hum: it owns mpv and keeps playing when the TUI is closed.

It starts mpv (idle, audio only, JSON IPC), then watches it:
  * autoplay: when the last track in the queue starts, it appends that track's YouTube Music radio
  * SponsorBlock: skips the non-music parts of music videos (intros, talking, outros)
  * Android: a media notification (lock screen controls, cover art) and a wake lock while playing
  * history: every track that plays is appended to history.jsonl
The daemon exits when mpv does (`hum quit`).
"""
from __future__ import annotations

import asyncio
import bisect
import collections
import fcntl
import hmac
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import art, chapters, config, control, download, mpv, paths, resolve, yt


from .control import (COMPANION, NOTE_ID, ensure, mpv_args, quit, running, saved_volume,  # noqa: F401
                      wait_gone, wake_companion, ytdlp_path)                     # (moved: hum's CLI loads only them)


class Daemon:
    def __init__(self):
        self.cfg = config.load()
        self.c: mpv.AsyncClient | None = None
        self.tasks = set()
        self.vid = None
        self.paused = True
        self.skips = {}
        self.radio_done = set()
        self.liked_cache = (0.0, [])                       # (when, your liked songs): for the radio from your likes
        self.liked_ids = set()                             # (their ids: the ♥ on the widget and the media card)
        self.yours = (0.0, [])                             # (when, your YouTube Music library): the widget's YOURS
        self.account_job = None
        self.wakelock = False
        self.notify_task = None
        self.notify_line = None
        self.has_api = bool(shutil.which("termux-notification"))
        self.saved_t = 0.0
        self.woke_at = 0.0
        self.card_step = -1
        self.accents = {}
        self.paused_at = time.monotonic()
        self.companions = set()                            # connected Android companion apps (stream writers)
        self.caps = {}                                     # writer -> what that app said it understands (hello)
        self.duration = None
        self.restoring = False
        self.dl_lock = asyncio.Lock()                      # one download at a time
        self.dl_busy = set()
        self.dl_state = None                               # the download under way: {name, stage, pct, queued}
        self.dl_cancel = {}                                # (vid, i) -> threading.Event: a second tap calls it off
        self.batch = None                                  # the queue download: {k, n, vid, cancel}
        self._lib = (None, [])                             # the saved songs, and what they were read from
        self.last_next = 0.0                               # ⏭ twice quickly: past the chapters, the next video
        self.listen = None                                 # the play going on: {id, t, secs, last, dur}
        self.closing = False
        self.counted = None                                # for auto_save: {(vid, start)} plays that count, and
        self.times = collections.Counter()                 # how many each song has (read from history once)
        self.heard_now = collections.Counter()             # (vid, start) -> seconds, for plays since then
        self.rewound = None                                # (pos, where it restarted, the spot saved before)
        self.restored = None                               # the song a restart came back on
        self.even = False                                  # even volume (a dynaudnorm filter) on
        self.lyr = {}                                      # vid -> ([ms], [line]): its timed lyrics, for the widget
        self.lyr_line = None                               # the line on the widget now
        self.swapping = None                               # the song being reloaded from its saved file
        self.sleep = None                                  # the sleep timer: {"at": monotonic deadline} or {"song": vid}
        self.fading = False                                # the sleep timer's fade: its volumes are not the user's
        self.old_app = [-1e9, -1e9]                       # an unpaired app: last turned away, last told to update
        self.ckey = self.cover_key = ""
        self.speed = 1.0
        self.retried = set()
        self.loading = [None, None]                        # [the playlist entry loading, has it made a sound]
        self.resolver = None
        self.ahead_timer = None                               # playlist entries given a second try after an error
        self.wake_gap = 60                                 # seconds between tries to start a missing companion
        self.tick = asyncio.Event()                        # wakes the clock early: play, pause, a new song, a seek
        self.bcast_again = False
        self.saver = None                                  # the queue save on its way
        self.save_again = False
        self.bcast = None                                  # the state broadcast on its way (bursts become one)

    # -------------------------------------------------------------- lifecycle
    async def run(self):
        sock = paths.socket()
        if running():
            print("hum: already running", file=sys.stderr)
            return
        try:
            os.unlink(sock)
        except FileNotFoundError:
            pass
        self.resolver = resolve.Resolver(control.ytdlp_path())
        try:
            self.ytdl_server = await self.resolver.serve()
            ytdl = self.resolver.wrapper()
        except OSError as e:                               # (no look-ahead: mpv runs yt-dlp itself, as before)
            print(f"hum daemon: no look-ahead ({e})", flush=True)
            self.resolver, ytdl = None, None
        proc = await asyncio.create_subprocess_exec(*mpv_args(sock, ytdl), stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for sig in (signal.SIGTERM, signal.SIGHUP):          # a plain kill: mpv goes too, and the cleanup runs
            asyncio.get_running_loop().add_signal_handler(sig, lambda: proc.returncode is None and proc.terminate())
        if not await asyncio.to_thread(mpv.wait_socket, sock, 15):
            proc.kill()
            raise SystemExit("hum: mpv did not start (see mpv.log)")
        self.c = await mpv.AsyncClient(sock).connect()
        await self.c.command("set_property", "user-data/hum/autoplay", self.cfg["autoplay"])
        await self.c.command("set_property", "user-data/hum/radio-from", self.cfg["autoplay_from"])
        await self.c.command("set_property", mpv.META, {})
        await self.publish_offline()
        await self.set_even(self.even_saved(), keep=False)
        await self.restore()
        self.spawn(self.auto_save_pending())
        await self.c.command("set_property", "user-data/hum/ready", True)
        await self.c.observe("path", self.on_path)
        await self.c.observe("pause", self.on_pause)
        await self.c.observe("idle-active", self.on_idle)
        await self.c.observe("volume", self.on_volume)
        await self.c.observe("playlist", lambda *_: (self.save_soon(), self.spawn(self.broadcast()), self.look_ahead()))
        await self.c.observe("playlist-pos", lambda *_: (self.save_soon(), self.spawn(self.broadcast())))
        await self.c.observe("playlist-pos", lambda *_: self.spawn(self.check_autoplay()))
        await self.c.observe("playlist-count", lambda *_: self.spawn(self.check_autoplay()))
        await self.c.observe(mpv.META, lambda *_: self.spawn(self.broadcast()))
        await self.c.observe("user-data/hum/autoplay", lambda *_: self.spawn(self.broadcast()))
        await self.c.observe("user-data/hum/radio-from", lambda *_: self.spawn(self.check_autoplay()))
        await self.c.observe("loop-file", lambda *_: self.spawn(self.broadcast()))
        await self.c.observe("chapter", self.on_chapter)
        for p in ("chapter-list", "ab-loop-a", "ab-loop-b"):
            await self.c.observe(p, lambda *_: (self.spawn(self.broadcast()), self.spawn(self.notify())))
        await self.c.observe("duration", self.on_duration)
        self.c.on_event(self.on_restart)
        await self.c.observe("speed", self.on_speed)
        self.spawn(self.clock())
        self.c.on_event(self.on_message)
        self.c.on_event(self.on_end_file)
        await self.start_companion()
        print(f"hum daemon: mpv pid {proc.pid}, socket {sock}", flush=True)
        await asyncio.wait([asyncio.create_task(proc.wait()), asyncio.create_task(self.c.closed.wait())],
                           return_when=asyncio.FIRST_COMPLETED)
        if proc.returncode is None:
            proc.terminate()
        self.cleanup()

    def cleanup(self):
        self.closing = True                                # (no auto-save from the last flush: the player is gone)
        self.flush_listen()
        if self.has_api:
            subprocess.run(["termux-notification-remove", NOTE_ID], timeout=10)
        try:
            self.set_wakelock(False, wait=True)
        except subprocess.TimeoutExpired:
            pass
        for f in (paths.socket(), paths.state("ytdl.sock")):
            try:
                os.unlink(f)
            except FileNotFoundError:
                pass

    def spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self.tasks.add(t)                                  # the loop keeps only weak references: a job nobody holds
        t.add_done_callback(self.tasks.discard)            # can be swept away half-done
        t.add_done_callback(_report)

    # -------------------------------------------------------------- events
    def on_path(self, _, path):
        vid = yt.vid_of(path) if path else None
        if self.swapping and vid in (None, self.swapping):  # the same song, reloaded from its file: not a new track
            return
        if self.sleep and self.sleep.get("song") and vid and vid != self.sleep["song"]:
            if self.sleep.get("due"):                      # "the end of this song": it played to its end
                self.sleep = None
                self.spawn(self.c.command("set_property", "pause", True))
                print("hum daemon: sleep timer: stopped at the end of the song", flush=True)
                self.spawn(self.sleep_changed())
            else:                                          # skipped by hand: the timer is about the new one
                self.sleep["song"] = vid
        if self.restored and vid and vid != self.restored:
            self.restored = None                           # the restart's song never started: nothing to skip
        if vid != self.vid:
            self.flush_listen()                            # the last play ended
            self.lyr_line = None                           # (its lyric line goes with it)
            for cmd in chapters.set_mode("off")[:3]:       # a chapter loop belongs to its video: never trap the next one
                self.spawn(self.c.command(*cmd))
        self.vid = vid
        self.tick.set()
        if self.vid:
            self.spawn(self.track_started(self.vid))
        self.spawn(self.notify())
        self.spawn(self.broadcast())
        self.update_wakelock()

    def on_pause(self, _, paused):
        was = self.paused
        self.paused = bool(paused)
        self.tick.set()
        if not self.paused and was:
            self.look_ahead()                              # (a pause can have covered the moment it was due)
        if self.paused:
            self.paused_at = time.monotonic()
            if not was:
                self.spawn(self.settle())
            self.save_soon()                               # the spot, now (a quit or a crash later keeps it)
        elif was and self.vid and time.monotonic() - self.paused_at >= 30:
            # Android's OpenSL ES output can come back silent after a long pause: reopen it first
            self.spawn(self.reload_audio("resumed after a long pause"))
        self.spawn(self.notify())
        self.spawn(self.broadcast())
        self.update_wakelock()

    def on_volume(self, _, v):
        if v is not None and not self.fading:
            with open(paths.state("volume"), "w") as f:
                f.write(str(int(v)))

    def on_idle(self, _, idle):
        if idle:
            self.vid = None
            if self.sleep and self.sleep.get("due"):       # "the end of this song", and it was the last one
                self.spawn(self.sleep_at_end())
            self.update_wakelock()
            self.spawn(self.notify())
            self.spawn(self.broadcast())

    async def sleep_at_end(self):
        """The song the timer waited for ended the queue: done, unless autoplay is about to go on with its radio
        (then the next song's start pauses it, as usual). Left armed, it would pause whatever is picked later."""
        if not await self.c.get("user-data/hum/autoplay") and self.sleep and self.sleep.get("due") and not self.vid:
            self.sleep = None
            print("hum daemon: sleep timer: the queue ended with the song", flush=True)
            await self.sleep_changed()

    async def load_lyrics(self, vid, meta):
        """The song's timed lyrics, for the widget's line: from its saved file (offline), else as the TUI gets them."""
        lyr = await asyncio.to_thread(download.file_lyrics, vid, self.cfg)
        if not lyr:
            try:
                lyr = await asyncio.to_thread(yt.lyrics, vid, meta.get("title"), meta.get("sub"), meta.get("duration"))
            except Exception:
                lyr = None
        lines = (lyr or {}).get("synced") or []
        self.lyr[vid] = ([ms for ms, _ in lines], [x for _, x in lines])
        self.tick.set()                                    # (the clock times the next line from them)
        if len(self.lyr) > 50:
            self.lyr.pop(next(iter(self.lyr)))

    def lyric_at(self, t):
        """The lyric line at t seconds ("" before the first one, and for songs without timed lyrics)."""
        ms, lines = self.lyr.get(self.vid) or ([], [])
        i = bisect.bisect_right(ms, t * 1000 + 300) - 1       # (a hair early: it reads as sung)
        return lines[i] if 0 <= i < len(lines) and lines[i] != "♪" else ""

    def flush_listen(self):
        """How long the last play really played (paused and skipped-over time left out), for hum wrapped:
        a line {"end": vid, "t": the play's start, "secs": n} after its history line."""
        p, self.listen = self.listen, None
        if not p:
            return                                         # (under a second is written too: 0 s, not a guess)
        try:
            with open(paths.state("history.jsonl"), "a") as f:
                f.write(json.dumps(dict(end=p["id"], t=p["t"], secs=int(p["secs"]))) + "\n")
        except OSError:
            return
        if self.cfg.get("auto_save") and p["secs"] >= 5:
            if not self.closing:
                self.spawn(self.auto_save(p))
            else:                                          # the player is going: look at this play next time
                try:
                    with open(paths.state("auto_save_pending.jsonl"), "a") as f:
                        f.write(json.dumps(p) + "\n")
                except OSError:
                    pass

    async def auto_save_pending(self):
        """The plays that ended as the player quit (their auto-save never ran): now."""
        f = paths.state("auto_save_pending.jsonl")
        try:
            with open(f) as fh:
                ps = [json.loads(x) for x in fh if x.strip()]
            os.remove(f)
        except (OSError, ValueError):
            return
        if self.cfg.get("auto_save"):
            for p in ps:
                await self.auto_save(p)

    async def auto_save(self, p):
        """A song played auto_save times (30 s or more, as hum wrapped counts a play) is saved for offline.
        Not a long mix (a big download nobody asked for), not when it is saved or on its way already."""
        from . import wrapped
        if self.counted is None:                           # once: every play so far (this one included)
            ps = await asyncio.to_thread(wrapped.plays)
            if self.counted is None:
                self.counted = {(q["id"], q["t"]) for q in ps}
                self.times.update(q["id"] for q in ps)
        else:
            k = (p["id"], p["t"])
            self.heard_now[k] += int(p["secs"])            # (a play paused across a restart: its parts add up)
            if k not in self.counted and self.heard_now[k] >= wrapped.MIN_PLAY:
                self.counted.add(k)
                self.times[p["id"]] += 1
        vid = p["id"]
        if self.times[vid] < int(self.cfg.get("auto_save") or 0) or (vid, -1) in self.dl_busy \
                or vid in download.have(self.cfg) or vid in await asyncio.to_thread(download.unsaved):
            return
        dur = p.get("dur") or (await self.meta(vid)).get("duration") or 0
        if not dur or dur >= wrapped.MIX:                  # a long mix, or a length nobody knows: not by itself
            return
        print(f"hum daemon: auto-save: played {self.times[vid]} times: {vid}", flush=True)
        await self.download("song", src="auto", vid=vid)

    async def clock(self):
        """Read time-pos only when something is due: once a second while playing, or right at the next lyric
        line or SponsorBlock segment. (Observing it, mpv sent it ~20 times a second: the daemon's main cost.)"""
        while True:
            delay = None                                   # paused, or nothing playing: sleep until told
            if self.vid and not self.paused:
                try:
                    t = await self.c.get("time-pos")
                    if t is not None:
                        self.on_time(t)
                        delay = self.next_due(t)
                    else:
                        delay = 0.5                        # (still loading)
                except Exception:                          # one bad tick must not stop the clock for good
                    import traceback
                    traceback.print_exc(file=sys.stdout)
                    sys.stdout.flush()
                    delay = 1.0
            elif self.vid and self.lyric_apps():           # paused, and moved (a seek) or a new song: only the
                t = await self.c.get("time-pos")           # widget's lyric line follows (nothing counted or skipped)
                if t is not None:
                    self.lyric_now(t)
            try:
                await asyncio.wait_for(self.tick.wait(), delay)
            except asyncio.TimeoutError:
                pass
            self.tick.clear()

    def next_due(self, t):
        """Seconds until the clock should look again (≤ 1 s; sooner for a lyric line or a part to skip)."""
        sp = self.speed or 1.0
        due = 1.0 * sp                                     # (in the song's seconds; at 2x they pass twice as fast)
        if self.cfg.get("widget_lyrics", True) and self.lyric_apps():
            ms = (self.lyr.get(self.vid) or ([], []))[0]
            i = bisect.bisect_right(ms, t * 1000 + 300)
            if i < len(ms):
                due = min(due, (ms[i] - 300) / 1000 - t)
        for s in (self.skips.get(self.vid) or ()) if self.cfg["sponsorblock"] else ():
            if s["start"] > t:
                due = min(due, s["start"] - t)
        return max(0.05, due / sp)

    def lyric_now(self, t):
        """The widget's line of the lyrics, at t (sent when it changed)."""
        if self.cfg.get("widget_lyrics", True) and self.lyric_apps():
            line = self.lyric_at(t)
            if line != self.lyr_line:
                self.lyr_line = line
                self.spawn(self.push(dict(lyric=line, vid=self.vid), need="lyrics"))

    def accrue(self, t):
        """The seconds that played: time-pos moving on by itself (it stands still while paused; a seek is a jump,
        and resets the count's starting point). Counted in real seconds: at 1.5x speed, 1 s of music is 0.67 s."""
        p = self.listen
        if p and p["id"] == self.vid:
            sp = self.speed or 1.0
            if p["last"] is not None and 0 < t - p["last"] < 2 * sp + 0.5:
                p["secs"] += (t - p["last"]) / sp
            p["last"] = t
            if not p.get("told") and p["secs"] >= min(30, (p["dur"] or 60) / 2):
                p["told"] = True                           # (once a play: a replay is a new play)
                self.spawn(self.tell_history(p["id"]))

    async def tell_history(self, vid):
        """A real listen: it goes in the account's YouTube Music history too (when signed in, and wanted)."""
        from . import account
        if not self.cfg.get("yt_history") or not account.signed_in():
            return
        try:
            await asyncio.to_thread(yt.add_history, vid)
        except Exception as e:
            print(f"hum daemon: YouTube Music history: {e}", flush=True)

    async def settle(self):
        """Paused: count the part since the clock's last look (up to a second, else lost at every pause)."""
        t = await self.c.get("time-pos")
        if t is not None:
            self.accrue(t)

    def on_restart(self, ev):
        if ev.get("event") == "start-file":
            self.loading = [ev.get("playlist_entry_id"), False]
        if ev.get("event") == "playback-restart":          # a seek (or a new file) landed: start counting afresh
            if self.loading[1] is not True:                # this song's sound has started: look up the next one
                # (also the song restored at start, loaded before this handler was listening)
                self.loading[1] = True
                self.look_ahead()
            if self.listen:
                self.listen["last"] = None
            self.tick.set()
            self.spawn(self.broadcast())

    def on_speed(self, _, v):
        self.speed = float(v or 1.0)
        self.tick.set()

    def on_time(self, t):
        if t is None or not self.vid:
            return
        self.accrue(t)
        self.lyric_now(t)
        if int(t // 15) != self.card_step and not self.companions:   # move the fallback notification's progress
            self.card_step = int(t // 15)
            self.spawn(self.notify())
        if abs(t - self.saved_t) >= 10:
            self.saved_t = t
            self.save_soon()
        for s in (self.skips.get(self.vid) or ()) if self.cfg["sponsorblock"] else ():
            if s["start"] <= t < s["end"] - 1:
                self.spawn(self.c.command("seek", s["end"], "absolute"))
                self.spawn(self.c.command("show-text", "skipped non-music part"))
                break

    # -------------------------------------------------------------- queue survives restarts
    async def quit(self):
        try:
            await self.save()
        finally:
            await self.c.command("quit")

    def save_soon(self):
        """Save the queue after a burst of changes (a shuffle moves every track: one save, not a hundred)."""
        self.save_again = True                             # (a save under way may have read the old queue)
        if self.saver is None or self.saver.done():
            self.saver = asyncio.ensure_future(self._save_soon())
            self.saver.add_done_callback(_report)

    async def _save_soon(self):
        while self.save_again:
            self.save_again = False
            await asyncio.sleep(0.3)
            await self.save()

    async def save(self):
        if self.restoring:
            return
        pl = await self.c.get("playlist", [])
        if not pl:
            # mpv empties its playlist while quitting: only an empty queue that outlives that is real
            await asyncio.sleep(1.5)
            if self.c.closed.is_set() or await self.c.get("playlist", None) != []:
                return
        pos = await self.c.get("playlist-pos", -1)
        if pl and (pos is None or pos < 0):
            # quitting, mpv first lets go of the current track (playlist-pos -1), then empties the list: keep the
            # saved spot unless a queue with nothing playing outlives that (it ran out)
            await asyncio.sleep(1.5)
            if self.c.closed.is_set():
                return
            pos = await self.c.get("playlist-pos", -1)
            if pos is not None and pos >= 0:
                return                                     # (playing again: the observer saves that)
        meta = await self.c.get(mpv.META, {}) or {}
        ids = [yt.vid_of(e.get("filename", "")) for e in pl]
        t = await self.c.get("time-pos", 0) or 0
        if self.rewound and self.rewound[0] == pos and abs(t - self.rewound[1]) < 1:
            t = self.rewound[2]                            # not played since the restart: the spot it had (no 2 s drift)
        state = dict(pos=pos, time=t,
                     items=[dict(id=v, **(meta.get(v) or {})) for v in ids if v])
        paths.write_json(paths.state("queue.json"), state)

    async def restore(self):
        """Reload the last queue, paused at the same spot."""
        try:
            with open(paths.state("queue.json")) as f:
                st = json.load(f)
        except (OSError, ValueError):
            return
        items, pos = st.get("items") or [], st.get("pos", -1)
        if not items:
            return
        self.restoring = True
        if 0 <= pos < len(items):
            self.restored = items[pos].get("id")           # its start is a restart, not a new play (history)
        try:
            await self.c.command("set_property", "pause", True)
            cmds = mpv.enqueue_cmds(items, "replace")
            await self.c.run([c for c in cmds if not isinstance(c, dict)])     # metadata first
            loads = [c for c in cmds if isinstance(c, dict)]
            for i, c in enumerate(loads):
                c["flags"] = "append"
                if i == pos and st.get("time"):
                    back = max(0, int(st["time"]) - 2)     # a little before: you hear where you were
                    c["options"] = dict(c["options"], start=str(back))
                    self.rewound = (pos, back, st["time"])
                await self.c.command(c)
            if 0 <= pos < len(items):
                await self.c.command("playlist-play-index", pos)
        finally:
            self.restoring = False

    async def track_started(self, vid):
        meta = await self.meta(vid)
        if not meta.get("title"):                          # queued by URL only (e.g. `hum play <link>`): look it up
            try:
                it = await asyncio.to_thread(yt.info, vid)
                meta = mpv._meta_of(it)
                await self.c.command("set_property", f"{mpv.META}/{vid}", meta)
                self.spawn(self.notify())
            except Exception:
                pass
        start = int(time.time())
        if vid == self.restored:
            self.restored = None                           # (the song the player came back on: already in history)
            for r in reversed(_history(20)):               # its listening adds to that play
                if r.get("id") == vid and r.get("t"):
                    start = r["t"]
                    break
        else:
            with open(paths.state("history.jsonl"), "a") as f:
                f.write(json.dumps(dict(id=vid, t=start, **meta, m=1), ensure_ascii=False) + "\n")   # m: measured
        if vid == self.vid:
            self.flush_listen()
            self.listen = dict(id=vid, t=start, secs=0.0, last=None, dur=meta.get("duration") or 0)
        if self.cfg.get("widget_lyrics", True) and self.lyric_apps() and vid not in self.lyr:
            self.spawn(self.load_lyrics(vid, meta))
        if self.cfg["sponsorblock"] and vid not in self.skips:
            self.skips[vid] = await asyncio.to_thread(yt.sponsor_segments, vid)

    async def meta(self, vid):
        m = await self.c.get(f"{mpv.META}/{vid}")
        return m if isinstance(m, dict) else {}

    async def check_autoplay(self):
        pos, count = await self.c.get("playlist-pos", -1), await self.c.get("playlist-count", 0)
        if pos is None or pos < 0 or pos != count - 1 or not await self.c.get("user-data/hum/autoplay", False):
            return
        path = await self.c.get("path")
        vid = yt.vid_of(path or "")
        if not vid or vid in self.radio_done:
            return
        self.radio_done.add(vid)
        pl = await self.c.get("playlist", [])
        have = {yt.vid_of(e.get("filename", "")) for e in pl}
        recent = {h.get("id") for h in _history(120)}       # (half of the lines are listening times)
        fresh, word = [], "radio"
        if await self.c.get("user-data/hum/radio-from") == "likes":
            try:
                fresh, word = await self.likes_mix(self.cfg["radio_batch"], have | recent), "your likes"
            except Exception as e:                         # (signed out, or YouTube Music failed: the song's radio)
                print("hum daemon: radio from your likes failed:", e, flush=True)
        if not fresh:
            try:
                items = await asyncio.to_thread(yt.radio, vid)
            except Exception as e:
                print("hum daemon: radio failed:", e, flush=True)
                return
            fresh, word = [i for i in items if i["id"] not in have and i["id"] not in recent][: self.cfg["radio_batch"]], "radio"
        if fresh:
            await mpv.aenqueue(self.c, fresh, "append")
            await self.c.command("show-text", f"{word}: +{len(fresh)}")

    async def likes_mix(self, n, avoid):
        """n songs for the radio from your likes (your liked songs fetched once an hour)."""
        from . import account
        if not account.signed_in():
            raise RuntimeError("not signed in (hum login)")
        liked = await self.liked_songs()
        return await asyncio.to_thread(yt.likes_mix, liked, n, avoid)

    async def liked_songs(self, fresh=3600):
        when, liked = self.liked_cache
        if not liked or time.time() - when > fresh:
            v = await asyncio.to_thread(yt.liked, 5000)
            liked = [i for s in v["sections"] for i in s["items"]]
            self.liked_cache = (time.time(), liked)
            self.liked_ids = {i["id"] for i in liked}
        return liked

    def account_soon(self):
        """Signed in: your likes (for the ♥) and your library (for YOURS), looked up in the background, once an hour."""
        from . import account
        if not self.companions or not account.signed_in() or (self.account_job and not self.account_job.done()):
            return
        if time.time() - self.yours[0] < 3600 and time.time() - self.liked_cache[0] < 3600:
            return
        self.account_job = asyncio.ensure_future(self._account_soon())
        self.account_job.add_done_callback(_report)

    async def _account_soon(self):
        try:
            await self.liked_songs()
            if time.time() - self.yours[0] >= 3600:
                secs = await asyncio.to_thread(yt.library)
                rows = [dict(type=i["type"], id=i["id"], title=i.get("title") or "", sub=i.get("sub") or "", thumb=i.get("thumb") or "")
                        for s in secs if s["title"] in ("playlists", "albums") for i in s["items"]][:40]
                self.yours = (time.time(), rows)
        except Exception as e:
            self.yours = (time.time() - 3000, self.yours[1])   # (try again in 10 minutes)
            print("hum daemon: your YouTube Music library:", e, flush=True)
            return
        await self.broadcast()

    async def like_toggle(self):
        """The ♥ on the widget or the media card: like the song playing, or take the like back."""
        from . import account
        vid = self.vid
        if not vid or not account.signed_in():
            return
        how = "none" if vid in self.liked_ids else "like"
        try:
            await asyncio.to_thread(yt.rate, vid, how)
        except Exception as e:
            print("hum daemon: like:", e, flush=True)
            await self.push(dict(toast=f"hum: could not like it ({e})"))
            return
        if how == "like":
            self.liked_ids.add(vid)
            m = await self.meta(vid)
            self.liked_cache = (self.liked_cache[0], [dict(type="video", id=vid, title=m.get("title"), sub=m.get("sub"),
                                                          duration=m.get("duration"), thumb=m.get("thumb"))] + self.liked_cache[1])
        else:
            self.liked_ids.discard(vid)
            self.liked_cache = (self.liked_cache[0], [i for i in self.liked_cache[1] if i["id"] != vid])
        await self.broadcast()

    async def play_yours(self, kind, id):
        """A tap on the widget's YOURS: the radio from your likes, or a playlist or an album, from its first song."""
        if kind == "likes-radio":
            await self.likes_radio()
            return
        fn = dict(playlist=yt.playlist, album=yt.album).get(kind)
        if not fn or not isinstance(id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{2,64}", id):
            return
        try:
            v = await asyncio.to_thread(fn, id)
        except Exception as e:
            print(f"hum daemon: could not open {kind} {id}: {e}", flush=True)
            return
        ids = set(v.get("playable") or [])
        songs = [i for s in v["sections"] for i in s["items"] if i.get("type") == "video" and (not ids or i["id"] in ids)]
        if songs:
            await mpv.aenqueue(self.c, songs, "replace")
            await self.c.command("set_property", "pause", False)

    async def likes_radio(self):
        """`hum radio likes`, the library's "Radio from your likes": a fresh queue, and autoplay keeps it going."""
        try:
            items = await self.likes_mix(max(self.cfg["radio_batch"], 10), {h.get("id") for h in _history(120)})
        except Exception as e:
            print("hum daemon: radio from your likes failed:", e, flush=True)
            await self.c.command("show-text", f"radio from your likes: {e}")
            return
        if not items:
            return
        await mpv.aenqueue(self.c, items, "replace")         # (first: a top-up set off by the switch below sees
        await self.c.command("set_property", "user-data/hum/radio-from", "likes")   # the new queue, not the old one)
        await self.c.command("set_property", "user-data/hum/autoplay", True)
        await self.c.command("set_property", "pause", False)
        await self.c.command("show-text", f"radio from your likes: {len(items)} songs")

    async def skip(self, d, by_chapter=True):
        """⏭ / ⏮ from anywhere. In a video with chapters they go chapter by chapter (a chapter loop moves along);
        ⏭ again within 2 s leaves for the next video. ⏮: this track's start, or the one before in its first 5 s."""
        now = time.monotonic()
        again = d > 0 and now - self.last_next < 2
        self.last_next = now if d > 0 else 0.0
        if by_chapter and not again and self.cfg.get("chapter_skip", True):
            chs, ci, lm = await self.loop_info()
            j = chapters.skip(chs, ci, await self.c.get("time-pos", 0), d)
            if j is not None:
                for c in (chapters.set_mode("chapter", chs, j) if lm == "chapter" else []) + chapters.jump(chs, j):
                    await self.c.command(*c)
                return
        if d > 0:
            await self.c.command("playlist-next", "force")
        elif (await self.c.get("time-pos", 0) or 0) > 5:
            await self.c.command("seek", 0, "absolute")
        else:
            await self.c.command("playlist-prev", "force")

    EVEN = "@hum-even:lavfi=[dynaudnorm=f=500:g=31:p=0.9:m=8:s=12]"   # slow (≈15 s), so a song keeps its dynamics

    def even_saved(self):
        """Even volume on or off: the last choice (kept across restarts), else the config."""
        try:
            with open(paths.state("even")) as f:
                return f.read().strip() == "on"
        except OSError:
            return bool(self.cfg.get("even_volume", False))

    async def set_even(self, on, tell=False, keep=True):
        """Level loud and quiet songs to a similar volume (a labelled filter: the user's own --af stay)."""
        self.even = bool(on)
        try:
            await self.c.command("af", "remove", "@hum-even")
        except Exception:
            pass
        if self.even:
            await self.c.command("af", "add", self.EVEN)
        if keep:                                           # a choice by hand outlives the config; startup's doesn't
            with open(paths.state("even"), "w") as f:
                f.write("on" if self.even else "off")
        await self.c.command("set_property", "user-data/hum/even", self.even)
        if tell:
            await self.c.command("show-text", "even volume " + ("on" if self.even else "off"))
        self.spawn(self.broadcast())

    SLEEP_STEPS = ["15", "30", "60", "song", "off"]

    async def set_sleep(self, arg):
        """off | song (stop when this song ends) | minutes (fade out, then pause) | cycle (off→15→30→60→song→off)."""
        if arg == "cycle":
            cur = self.sleep_key()
            arg = self.SLEEP_STEPS[(self.SLEEP_STEPS.index(cur) + 1) % len(self.SLEEP_STEPS)] if cur in self.SLEEP_STEPS else "15"
        if arg == "off":
            self.sleep = None
        elif arg in ("song", "track"):
            self.sleep = dict(song=self.vid) if self.vid else None
        else:
            try:
                mins = float(arg)
            except ValueError:
                return
            self.sleep = dict(at=time.monotonic() + mins * 60, mins=int(mins)) if mins > 0 else None
            if self.sleep:
                self.spawn(self.sleep_watch(self.sleep))
        self.spawn(self.sleep_changed())

    async def sleep_changed(self):
        """The timer's label for the TUI (user-data/hum/sleep) and the widget (the state)."""
        await self.c.command("set_property", "user-data/hum/sleep", self.sleep_label())
        await self.broadcast()

    def sleep_key(self):
        """Where the timer is in the cycle: off, song, or the minutes it was set to."""
        if not self.sleep:
            return "off"
        return "song" if self.sleep.get("song") else str(self.sleep.get("mins"))

    def sleep_label(self):
        """'☾ 29m', '☾ song', or '' (no timer): ☾ is in more fonts than ⏾."""
        if not self.sleep:
            return ""
        if self.sleep.get("song"):
            return "☾ song"
        return f"☾ {max(1, int((self.sleep['at'] - time.monotonic() + 59) // 60))}m"

    async def sleep_watch(self, mine):
        """A timed stop: wait, fade out over 15 s, pause, put the volume back. Gone if the timer changed."""
        while self.sleep is mine and time.monotonic() < mine["at"] - 15:
            await asyncio.sleep(min(30, max(1, mine["at"] - 15 - time.monotonic())))
            if self.sleep is mine:
                self.spawn(self.sleep_changed())            # the minutes left, on the widget and the TUI
        if self.sleep is not mine:
            return
        vol = await self.c.get("volume")
        vol = 50 if vol is None else vol                   # (0 is a volume: a silent player stays silent)
        self.fading = True
        try:
            for k in range(15, 0, -1):
                if self.sleep is not mine:
                    return
                await self.c.command("set_property", "volume", vol * k / 15)
                await asyncio.sleep(1)
            if self.sleep is not mine:                     # called off (or replaced) in its last second
                return
            await self.c.command("set_property", "pause", True)
        finally:
            await self.c.command("set_property", "volume", vol)
            await asyncio.sleep(0.2)                       # (its volume event comes back first)
            self.fading = False
        self.sleep = None
        print("hum daemon: sleep timer: paused", flush=True)
        self.spawn(self.sleep_changed())

    def saved_songs(self):
        """The whole songs in Music/hum, newest first (the widget's SAVED list); re-read only when something changed."""
        key = (download._stamp(download._index_file()), download._stamp(download.target_dir(self.cfg)))
        if self._lib[0] != key:
            self._lib = (key, [e for e in download.library(self.cfg) if e["start"] is None])
        return self._lib[1]

    async def play_saved(self, i, vid=None):
        """A tap on a saved song: the saved songs become the queue, from that one (an offline playlist).
        vid: the song on the tapped row (a save since the widget drew it shifts the list: go by the song)."""
        songs = await asyncio.to_thread(self.saved_songs)
        if vid and not (0 <= i < len(songs) and songs[i]["vid"] == vid):
            i = next((k for k, e in enumerate(songs) if e["vid"] == vid), -1)
        if 0 <= i < len(songs):
            items = [dict(id=e["vid"], title=e["title"], sub=e["artist"], album=e["album"], duration=e["duration"]) for e in songs]
            await mpv.aplay(self.c, items, i)

    async def radio_fill(self, vid):
        """After a song picked on its own (search, history…): queue its radio behind it, once."""
        self.radio_done.add(vid)                           # (autoplay must not add the same radio again)
        try:
            items = await asyncio.to_thread(yt.radio, vid)
        except Exception as e:
            print("hum daemon: radio failed:", e, flush=True)
            return
        pl = await self.c.get("playlist", []) or []
        if yt.vid_of((pl[-1] if pl else {}).get("filename", "")) != vid and vid not in {yt.vid_of(e.get("filename", "")) for e in pl}:
            return                                         # the queue moved on meanwhile: leave it be
        have = {yt.vid_of(e.get("filename", "")) for e in pl}
        fresh = [i for i in items if i["id"] not in have]
        if fresh:
            await mpv.aenqueue(self.c, fresh, "append")

    # -------------------------------------------------------------- android companion app (real media session)
    def on_chapter(self, _, i):
        self.spawn(self.chapter_changed(i))

    async def chapter_changed(self, i):
        if isinstance(i, int) and await self.c.get(chapters.FLAG, False):    # a looped chapter follows your jumps
            chs = await self.chapters()
            for cmd in chapters.follow(chs, i, await self.c.get("ab-loop-a", "no"), await self.c.get("ab-loop-b", "no"),
                                       await self.c.get("time-pos")):
                await self.c.command(*cmd)
        self.spawn(self.notify())
        await self.broadcast()

    async def chapters(self):
        return chapters.parse(await self.c.get("chapter-list", []), self.duration or await self.c.get("duration", 0))

    async def loop_info(self):
        """(chapters, chapter index, loop mode)"""
        chs = await self.chapters() if self.vid else []
        i = await self.c.get("chapter", -1) if chs else -1
        return chs, i if isinstance(i, int) else -1, chapters.mode(await self.c.get("loop-file", "no"), await self.c.get("ab-loop-a", "no"))

    def on_duration(self, _, d):
        self.duration = d
        self.spawn(self.broadcast())
        if d:
            self.spawn(self.loop_fits())

    async def loop_fits(self):
        """The length is known now: a chapter loop set before it (the last chapter's end was unknown, so its loop
        was half a second) gets its real end."""
        if not await self.c.get(chapters.FLAG, False):
            return
        chs, ci, _ = await self.loop_info()
        for cmd in chapters.refit(chs, ci, await self.c.get("ab-loop-a", "no"), await self.c.get("ab-loop-b", "no")):
            await self.c.command(*cmd)

    async def start_companion(self):
        """Listen for the companion app on localhost and ask Android to start it (a no-op if it isn't installed)."""
        if not self.cfg["companion"] or not control.on_termux() and not os.environ.get("HUM_COMPANION_ANYWHERE"):
            return                                         # (the app is Android's: elsewhere, no port to open)
        self.ckey = control.companion_key()
        self.cover_key = control.companion_mac(self.ckey, "cover", "")[:32]
        try:
            await asyncio.start_server(self.companion_conn, "127.0.0.1", self.cfg["companion_port"])
        except OSError as e:
            print("hum daemon: companion port:", e, flush=True)
            return
        try:                                               # covers for the companion, from hum's own cache
            await asyncio.start_server(self.cover_conn, "127.0.0.1", self.cfg["companion_port"] + 1)
        except OSError as e:
            print("hum daemon: cover port:", e, flush=True)
        await self.c.command("set_property", COMPANION, False)
        self.woke_at = time.monotonic()
        wake_companion()
        self.spawn(self.heartbeat())

    async def heartbeat(self):
        while True:
            await asyncio.sleep(15)
            if self.companions and not self.paused:        # (paused, nothing moves: events carry the changes)
                await self.broadcast()
            # no companion while music plays (its launch was blocked, or it was closed): try again, less and less
            # often (each try is an `am start`), from once a minute up to every 10 minutes
            if self.companions:
                self.wake_gap = 60
            elif self.vid and not self.paused and time.monotonic() - self.woke_at >= self.wake_gap:
                self.woke_at = time.monotonic()
                self.wake_gap = min(600, self.wake_gap * 2)
                wake_companion()

    async def cover_conn(self, reader, writer):
        """GET /cover/<vid>: the cached cover (the same one the TUI shows), so the app needn't fetch it from Google."""
        try:
            line = (await asyncio.wait_for(reader.readline(), 5)).decode("latin-1").split()
            where, _, query = (line[1] if len(line) > 1 else "").partition("?")
            ok = hmac.compare_digest(query, "k=" + self.cover_key)   # (only for the paired app)
            vid = where.rsplit("/", 1)[-1] if ok and where.startswith("/cover/") else ""
            f = paths.cache("covers", f"{vid}.jpg") if vid.replace("-", "").replace("_", "").isalnum() else ""
            if f and os.path.exists(f):
                with open(f, "rb") as fh:
                    body = fh.read()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)
            else:
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    async def accent_of(self, vid, thumb):
        """The cover's accent colour as #rrggbb (cached): the companion widget is tinted with it."""
        if vid not in self.accents:
            def work():
                f = art.fetch(vid, thumb)
                return "#%02x%02x%02x" % art.accent(f) if f else ""
            self.accents[vid] = await asyncio.to_thread(work)
        return self.accents[vid]

    async def queue_msg(self, window=24):
        """The playlist from the current track on, for the widget: (pos, count, [{i, vid, title, artist, duration,
        thumb}] for the next `window`, every video id from the current one on)."""
        pl = await self.c.get("playlist", []) or []
        pos = next((i for i, e in enumerate(pl) if e.get("current")), -1)
        meta = await self.c.get(mpv.META, {}) or {}       # (one request, not one per row)
        out = []
        for i in range(max(pos, 0), min(len(pl), max(pos, 0) + window)):
            vid = yt.vid_of(pl[i].get("filename", "")) or ""
            m = meta.get(vid) or {}
            out.append(dict(i=i, vid=vid, title=m.get("title") or pl[i].get("title") or vid, artist=m.get("sub", ""),
                            duration=m.get("duration") or 0, thumb=f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg" if vid else ""))
        return pos, len(pl), out, mpv._ids(pl[max(pos, 0):])

    async def cover_url(self, vid, thumb):
        """The cover as the companion should fetch it: from our cache on localhost once it is there."""
        f = await asyncio.to_thread(art.fetch, vid, thumb)
        return f"http://127.0.0.1:{self.cfg['companion_port'] + 1}/cover/{vid}?k={self.cover_key}" if f else await asyncio.to_thread(art.best_url, vid, thumb)

    async def state_msg(self):
        vid = self.vid
        m = await self.meta(vid) if vid else {}
        q = await self.queue_msg()
        pos = await self.c.get("time-pos", 0) if vid else 0
        chs, ci, lm = await self.loop_info()
        d = self.dl_state
        saved = bool(vid) and download.saved(vid, cfg=self.cfg)          # ✓ for what is in Music/hum already
        saved_ch = [i for i, c in enumerate(chs) if download.saved(vid, c, self.cfg)] if vid else []
        sp = await self.c.get("stream-path", "") if vid else ""
        lib = await asyncio.to_thread(self.saved_songs)
        left = download.to_save(q[3], self.cfg)            # (the same playlist snapshot as the rows)
        to_save = 0 if left == [vid] else len(left)        # SAVE ALL: more than this song (its own ⤓ does that)
        from . import account
        signed = account.signed_in()
        if signed:
            self.account_soon()
        return dict(account=signed, liked=signed and bool(vid) and vid in self.liked_ids,
                    yours=([dict(type="likes-radio", id="likes-radio", title="Radio from your likes",
                                 sub="your liked songs, and songs like them", thumb="")] + self.yours[1]) if signed and self.yours[1] else [],
                    download=d, saved=saved, saved_ch=saved_ch, sleep=self.sleep_label(), even=self.even, lyric=self.lyr_line or "",
                    library=[dict(i=k, vid=e["vid"], title=e["title"], artist=e["artist"], duration=e["duration"])
                             for k, e in enumerate(lib[:60])], offline=isinstance(sp, str) and sp.startswith("/"), dl_label=("⤓ " + (f"{d['pct']}%" if d["stage"] == "fetching" else "saving")
                                          + (f" {d['batch'][0]}/{d['batch'][1]}" if d.get("batch") else "")
                                          + (f" +{d['queued']}" if d.get("queued") else "")) if d else "",
                    batch=[self.batch["k"], self.batch["n"]] if self.batch else None, to_save=to_save,
                    chapters=chs, chapter=ci, loop_mode=lm, chapter_label=chapters.label(chs, ci),
                    loop_a=await self.c.get("ab-loop-a", "no") if lm == "chapter" else None,
                    loop_b=await self.c.get("ab-loop-b", "no") if lm == "chapter" else None,
                    vid=vid or "", title=m.get("title") or (await self.c.get("media-title", "") if vid else ""),
                    artist=m.get("sub", ""), album=m.get("album") or "", duration=self.duration or m.get("duration") or 0,
                    position=pos or 0, playing=bool(vid) and not self.paused,
                    accent=await self.accent_of(vid, m.get("thumb")) if vid else "",
                    index=q[0], count=q[1], queue=q[2],
                    autoplay=bool(await self.c.get("user-data/hum/autoplay", False)),
                    loop=await self.c.get("loop-file", "no") == "inf" or isinstance(await self.c.get("ab-loop-a", "no"), (int, float)), art=await self.cover_url(vid, m.get("thumb")) if vid else "", web_art=(await asyncio.to_thread(art.best_url, vid, m.get("thumb")) if vid else ""))

    async def broadcast(self):
        """Send the companions the whole state. Events come in bursts (a new track: path, playlist-pos, duration,
        chapters…): the calls within 50 ms share one state, built once."""
        if not self.companions:
            return
        self.bcast_again = True                            # (a build under way may have read the old values)
        if self.bcast is None or self.bcast.done():
            self.bcast = asyncio.ensure_future(self._broadcast())
        await asyncio.shield(self.bcast)

    async def _broadcast(self):
        while self.bcast_again:                            # something changed while it was built: once more
            self.bcast_again = False
            await asyncio.sleep(0.05)
            msg = await self.state_msg()
            if msg.get("vid") != (self.vid or ""):        # the track changed while it was built: build it again
                self.bcast_again = True
                continue
            msg["lyric"] = self.lyr_line or ""             # (the newest line: building the state took a moment)
            await self.push(msg)

    async def pair(self, reader, writer):
        """The app proves it holds the key (and gets hum's proof back) before it sees or controls anything. Any app
        on the phone can reach 127.0.0.1: without this, any of them could. Returns its hello, or None."""
        import secrets
        nonce = secrets.token_hex(16)
        first = dict(challenge=nonce, lyric="", vid="")    # (an app from before pairing takes this for a lyric line,
        if time.monotonic() - self.old_app[0] < 300 and time.monotonic() - self.old_app[1] > 600:
            first = dict(challenge=nonce, toast="update the hum app: run  hum update  in Termux")   # or: tell it
            self.old_app[1] = time.monotonic()
        writer.write((json.dumps(first) + "\n").encode())
        await writer.drain()
        try:
            msg = json.loads(await asyncio.wait_for(reader.readline(), 5))
        except (ValueError, OSError, asyncio.TimeoutError):
            msg = None
        want = control.companion_mac(self.ckey, "app", nonce)
        if not isinstance(msg, dict) or msg.get("cmd") != "hello" or not hmac.compare_digest(str(msg.get("mac", "")), want):
            if time.monotonic() - self.old_app[0] > 600:
                print("hum daemon: a companion without the pairing key: turned away (an old app? hum update)", flush=True)
            self.old_app[0] = time.monotonic()
            return None
        writer.write((json.dumps(dict(auth=control.companion_mac(self.ckey, "hum", str(msg.get("nonce", ""))))) + "\n").encode())
        await writer.drain()
        return msg

    async def companion_conn(self, reader, writer):
        try:
            hello = await self.pair(reader, writer)
        except Exception:
            hello = None
        if hello is None:
            writer.close()
            return
        self.companions.add(writer)
        self.caps[writer] = hello
        print(f"hum daemon: companion connected ({', '.join(k for k, v in hello.items() if v is True) or 'paired'})", flush=True)
        if hello.get("lyrics") and self.vid and self.vid not in self.lyr and self.cfg.get("widget_lyrics", True):
            self.spawn(self.load_lyrics(self.vid, await self.meta(self.vid)))

        await self.c.command("set_property", COMPANION, True)
        self.notify_line = "companion"
        self.spawn(self.notify())                         # the system media card replaces the Termux:API one
        await self.broadcast()
        try:
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("cmd") == "hello":              # the app says what it understands
                    self.caps[writer] = msg
                    print(f"hum daemon: companion says hello ({', '.join(k for k, v in msg.items() if v is True) or 'nothing more'})", flush=True)
                    if msg.get("lyrics") and self.vid and self.vid not in self.lyr and self.cfg.get("widget_lyrics", True):
                        self.spawn(self.load_lyrics(self.vid, await self.meta(self.vid)))   # the widget's lyric line
                    continue
                await self.companion_cmd(msg)
        except Exception:
            pass
        finally:
            self.companions.discard(writer)
            self.caps.pop(writer, None)
            writer.close()
            print("hum daemon: companion gone", flush=True)
            if not self.companions and not self.c.closed.is_set():
                self.spawn(self.c.command("set_property", COMPANION, False))
            self.notify_line = None
            self.spawn(self.notify())

    async def reload_audio(self, why):
        print(f"hum daemon: reloading audio output ({why})", flush=True)
        await self.c.command("ao-reload")

    async def companion_cmd(self, msg):
        cmd = msg.get("cmd")
        if cmd == "ao-reload":                             # the companion saw Android's audio devices change
            await self.reload_audio(msg.get("why") or "audio devices changed")
            return
        if cmd == "login-debug":                           # the sign-in page's progress: page, cookie names only
            names = [n for n in msg.get("names") or [] if isinstance(n, str)][:60]
            print(f"hum daemon: sign-in page at {str(msg.get('page'))[:80]}: cookies {' '.join(names)}", flush=True)
            return
        if cmd == "account":                               # the app's sign-in page: its YouTube cookies (paired app only)
            self.spawn(self.account_from_app(msg))
            return
        if cmd == "play":
            await self.c.command("set_property", "pause", False)
        elif cmd == "pause":
            await self.c.command("set_property", "pause", True)
        elif cmd == "toggle":
            await self.c.command("cycle", "pause")
        elif cmd == "next":
            await self.skip(1)
        elif cmd == "prev":
            await self.skip(-1)
        elif cmd == "autoplay":                            # the widget's ∞ (as in the TUI)
            await self.c.command("set_property", "user-data/hum/autoplay", not await self.c.get("user-data/hum/autoplay", False))
        elif cmd == "loop":                                # ⟲: off -> this chapter -> the track -> off
            chs, ci, lm = await self.loop_info()
            for c in chapters.set_mode(chapters.next_mode(lm, ci >= 0), chs, ci):
                await self.c.command(*c)
        elif cmd == "chapter" and isinstance(msg.get("i"), int):      # a tap on a chapter
            for c in chapters.jump(await self.chapters(), msg["i"]):
                await self.c.command(*c)
        elif cmd == "loop-chapter" and isinstance(msg.get("i"), int):  # its ⟲: loop that chapter, or stop looping it
            chs, ci, lm = await self.loop_info()
            on = lm == "chapter" and ci == msg["i"]
            for c in chapters.set_mode("off" if on else "chapter", chs, msg["i"]) + ([] if on else chapters.jump(chs, msg["i"])):
                await self.c.command(*c)
        elif cmd == "sleep":                               # a tap on the widget's total time: cycle the sleep timer
            await self.set_sleep(str(msg.get("arg") or "cycle"))
        elif cmd == "like":                                # the ♥ on the widget or the media card
            self.spawn(self.like_toggle())
        elif cmd == "play-yours":                          # a tap on the widget's YOURS list
            self.spawn(self.play_yours(msg.get("type"), msg.get("id")))
        elif cmd == "play-saved" and isinstance(msg.get("i"), int):   # a tap on the widget's SAVED list
            await self.play_saved(msg["i"], msg.get("vid"))
        elif cmd == "play-index" and isinstance(msg.get("i"), int):   # a tap on the widget's queue
            i, vid = msg["i"], msg.get("vid")
            if vid:                                        # the queue may have changed since the widget drew it
                ids = mpv._ids(await self.c.get("playlist", []))
                if not (0 <= i < len(ids) and ids[i] == vid):
                    pos = await self.c.get("playlist-pos", 0) or 0
                    i = next((k for k in range(len(ids)) if ids[k] == vid and k >= pos), ids.index(vid) if vid in ids else -1)
                if i < 0:
                    return
            await self.c.command("playlist-play-index", i)
            await self.c.command("set_property", "pause", False)
        elif cmd == "download":                            # the widget's ⤓: the song, or a chapter (i)
            self.spawn(self.download(msg["kind"] if msg.get("kind") in ("chapter", "queue") else "song",
                                     msg["i"] if isinstance(msg.get("i"), int) else None, "phone"))
        elif cmd == "seek" and isinstance(msg.get("t"), (int, float)):
            await self.c.command("seek", msg["t"], "absolute")

    # -------------------------------------------------------------- downloads
    def on_end_file(self, ev):
        if ev.get("event") == "end-file" and ev.get("reason") == "eof" and self.sleep and self.sleep.get("song"):
            self.sleep["due"] = True
        # YouTube now and then refuses a stream link (403: ~1 in 10 in tests, cause not pinned down): a song that
        # failed to open gets a fresh link once, instead of being skipped for one it didn't ask for
        eid = ev.get("playlist_entry_id")
        if ev.get("event") == "end-file" and ev.get("reason") == "error" and ev.get("file_error") \
                and eid is not None and eid not in self.retried \
                and (ev.get("file_error") == "no audio or video data played"
                     or self.loading[1] is not True and self.loading[0] in (eid, None)):
            # (only a song that never made a sound: one that dropped mid-way would start again from 0:00; mpv
            # reports a playback restart even for a stream that then gave nothing, so its own word counts too)
            if len(self.retried) > 500:
                self.retried.clear()
            self.retried.add(eid)
            self.spawn(self.retry_entry(eid, ev.get("file_error")))

    def look_ahead(self):
        """Soon after a song starts (or the queue changes), look the next song's stream up, so it starts at once."""
        if not self.resolver:
            return
        if self.ahead_timer:
            self.ahead_timer.cancel()
        self.ahead_timer = asyncio.get_running_loop().call_later(4, lambda: self.spawn(self._look_ahead()))

    async def _look_ahead(self):
        if self.loading[1] is not True or await self.c.get("pause") or await self.c.get("idle-active"):
            return                                         # (only while a song plays: nothing for a paused player)
        if await self.c.get("loop-file") not in (False, "no", None):
            return
        pl = await self.c.get("playlist") or []
        pos = await self.c.get("playlist-pos")
        if pos is None or not 0 <= pos + 1 < len(pl):
            return
        url = pl[pos + 1].get("filename") or ""
        saved = await self.c.get("user-data/hum/offline") or {}
        if yt.vid_of(url) in saved:                        # (it plays from its file: nothing to look up)
            return
        self.resolver.ahead(url)

    async def retry_entry(self, eid, why):
        pl = await self.c.get("playlist") or []
        i = next((k for k, e in enumerate(pl) if e.get("id") == eid), None)
        url = pl[i].get("filename") if i is not None else None
        if self.resolver and url in self.resolver.failed:  # (yt-dlp found no stream at all: another go won't either)
            return
        if i is not None:
            print(f"hum daemon: a song failed to open ({why}): trying it once more", flush=True)
            if self.resolver:
                self.resolver.forget(pl[i].get("filename"))     # (its link failed: ask YouTube for a new one)
            await self.c.command("playlist-play-index", i)

    def on_message(self, ev):
        """`script-message hum-download song|chapter [i]` from the TUI or the CLI."""
        a = (ev.get("args") or []) if ev.get("event") == "client-message" else []
        name, arg = (a[0], a[1] if len(a) > 1 else None) if a else (None, None)
        if name == "hum-radio" and arg:                    # a song played on its own: its radio becomes the queue
            self.spawn(self.radio_fill(arg))
        elif name == "hum-likes-radio":                    # hum radio likes, the library's radio from your likes
            self.spawn(self.likes_radio())
        elif name == "hum-liked" and arg and len(a) > 2:   # hum like / unlike, the TUI's l: the ♥ follows at once
            (self.liked_ids.add if a[2] == "like" else self.liked_ids.discard)(arg)
            self.spawn(self.broadcast())
        elif name == "hum-skip" and arg:                   # the TUI's . and , (the CLI's next / prev)
            self.spawn(self.skip(1 if arg == "next" else -1, by_chapter=a[2:3] != ["track"]))
        elif name == "hum-sleep":                          # the TUI's z (cycle), the CLI's hum sleep MIN|song|off
            self.spawn(self.set_sleep(arg or "cycle"))
        elif name == "hum-even":                           # V in the TUI, hum even on|off|toggle
            self.spawn(self.set_even(not self.even if arg in (None, "toggle") else arg == "on", tell=True))
        elif name == "hum-logout":                         # hum logout: the app forgets its sign-in page's cookies too
            self.spawn(self.push(dict(login="forget"), need="login"))
        elif name == "hum-renew-login":                    # YouTube stopped taking the account's cookies: the app looks
            self.spawn(self.renew_login())                 # again, in the background
        elif name == "hum-quit":                           # hum quit, Q in the TUI: keep the spot, then stop
            self.spawn(self.quit())
        elif name == "hum-saved":                          # saved by something else: offline knows it now
            self.spawn(self.publish_offline())
            self.spawn(self.broadcast())
        elif name == "hum-download":                       # the TUI's d, the CLI's hum download (song|chapter [i]|queue)
            i = a[2] if len(a) > 2 else ""
            src = a[3] if len(a) > 3 else "tui"
            self.spawn(self.download(arg or "song", int(i) if i.lstrip("-").isdigit() else None, src))

    async def download_queue(self, src="tui"):
        """Save every song of the queue not saved yet, one after the other ("3/12"); asked again: stop it."""
        if self.batch:
            self.batch["cancel"] = True
            ev = self.dl_cancel.get((self.batch.get("vid"), -1))
            if ev:
                ev.set()
            return await self.tell("stopping the queue download…", src, done=True)
        self.batch = dict(k=0, n=0, cancel=False, vid=None)   # claimed before any await: a double tap is a stop
        todo = download.to_save(await self.up_next(), self.cfg)
        if not todo:
            self.batch = None
            return await self.tell("everything up next is saved already", src, done=True)
        self.batch["n"] = len(todo)
        await self.tell(f"downloading {len(todo)} song{'s' * (len(todo) > 1)} up next…", src)
        got = failed = 0
        try:
            for k, v in enumerate(todo):
                if self.batch["cancel"]:
                    break
                self.batch.update(k=k + 1, vid=v)
                res = await self.download("song", src=src, vid=v, quiet=True)
                got += res == "saved"
                failed += res == "failed"
        finally:
            stopped = self.batch["cancel"]
            self.batch = None
            self.set_dl(None)
        await self.tell(f"queue: saved {got} of {len(todo)}" + (f", {failed} failed" if failed else "")
                        + (" (stopped)" if stopped else ""), src, error=bool(failed) and not got, done=True)

    async def up_next(self):
        """The video ids from the one playing on (what "everything up next" means), in order."""
        pl = await self.c.get("playlist", []) or []
        pos = next((i for i, e in enumerate(pl) if e.get("current")), 0)
        return mpv._ids(pl[pos:])

    async def download(self, kind, i=None, src="tui", vid=None, quiet=False):
        """Save the song, or chapter i (default: the one playing), to Music/hum; say how it went where it was asked.
        vid: another song of the queue (the queue download, quiet: it speaks for all). "saved", "cancelled", "failed"."""
        if kind == "queue":
            return await self.download_queue(src)
        vid = vid or self.vid
        if not vid:
            return await self.tell("nothing playing to download", src, error=True)
        m = await self.meta(vid)
        chapter = None
        if kind == "chapter":
            chs = await self.chapters()
            if i is None:
                i = await self.c.get("chapter", -1)
            if not chs or not isinstance(i, int) or not 0 <= i < len(chs):
                return await self.tell("no chapter to download", src, error=True)
            chapter = dict(chs[i], i=i, n=len(chs))
        name = chapter["title"] if chapter else m.get("title") or vid
        if not chapter and vid == self.vid:
            m = dict(m, chapters=await self.chapters())    # a saved mix keeps its chapters (else: YouTube's info has them)
        key = (vid, chapter["i"] if chapter else -1)       # (no await from here to the add: two quick taps race)
        if key in self.dl_busy and (quiet or src == "auto"):   # already on its way (the queue, auto-save): leave it be
            return "busy"
        if key in self.dl_busy:                            # a second tap on its ⤓ (the ring): call it off
            d = self.dl_state
            if d and d.get("vid") == vid and d.get("i") == key[1] and d.get("stage") == "saving":
                return await self.tell(f"finishing {name}…", src, done=True)      # too late: it is being written
            self.dl_cancel[key].set()
            return await self.tell(f"cancelling {name}…", src, done=True)
        self.dl_busy.add(key)
        if src != "auto" and not chapter:                  # saved by hand: auto-save may keep it again
            await asyncio.to_thread(download.mark_unsaved, vid, False)
        cancel = self.dl_cancel[key] = threading.Event()
        if not quiet:
            await self.tell(f"downloading {name}…", src)
        loop = asyncio.get_running_loop()
        last = [0.0, -100.0]

        def progress(stage, pct):                          # from the download thread; a few updates, not hundreds
            now = time.monotonic()
            if stage == "fetching" and pct - last[1] < 4 and now - last[0] < 3:
                return
            last[:] = [now, pct]
            b = self.batch if quiet else None
            loop.call_soon_threadsafe(self.set_dl, dict(name=name, vid=vid, i=chapter["i"] if chapter else -1, stage=stage,
                                                        pct=int(pct), queued=len(self.dl_busy) - 1,
                                                        batch=[b["k"], b["n"]] if b else None))
        try:
            async with self.dl_lock:
                path = await asyncio.to_thread(download.save, vid, m, chapter, self.cfg, progress, cancel)
        except download.Cancelled:
            print(f"hum daemon: download cancelled: {name}", flush=True)
            if not quiet:
                await self.tell(f"cancelled {name}", src, done=True)
            return "cancelled"
        except Exception as e:
            print(f"hum daemon: download failed: {e}", flush=True)
            why = str(e) if "ffmpeg" in str(e) else name
            if (not quiet or "ffmpeg" in str(e)) and src != "auto":   # (auto-save: nobody asked, the log says it)
                await self.tell(f"download failed: {why}", src, error=True)
            if "ffmpeg" in str(e) and self.batch:
                self.batch["cancel"] = True                # no point trying the rest
            return "failed"
        finally:
            self.dl_busy.discard(key)
            self.dl_cancel.pop(key, None)
            if not quiet:
                self.set_dl(None)
        print(f"hum daemon: saved {path}", flush=True)
        await self.publish_offline()
        if not chapter and vid == self.vid:                # it is playing: carry on from the file, same spot
            self.spawn(self.switch_to_saved(vid))
        if not quiet:
            await self.tell(f"saved {download.where(path)}", src, done=True)
        else:
            self.spawn(self.broadcast())
        return "saved"

    async def switch_to_saved(self, vid):
        """The song playing was just saved: reload it, so offline.lua opens the file, at the same spot, playing
        or paused as it was (a short gap). Its chapter loop, the sleep timer and the rest stay as they are."""
        if not self.cfg.get("offline", True) or vid != self.vid:
            return
        sp = await self.c.get("stream-path", "")
        if isinstance(sp, str) and sp.startswith("/"):
            return                                         # (already the file)
        pos = await self.c.get("time-pos", 0) or 0
        paused = bool(await self.c.get("pause", False))
        self.swapping = vid
        try:
            await self.c.command("set_property", "pause", True)
            await self.c.command("playlist-play-index", "current")
            for _ in range(100):                           # the file opens in a moment (no network)
                await asyncio.sleep(0.1)
                if await self.c.get("time-pos") is not None and str(await self.c.get("stream-path", "")).startswith("/"):
                    break
            await self.c.command("seek", pos, "absolute")
            await self.c.command("set_property", "pause", paused)
            print(f"hum daemon: playing the saved copy from {int(pos)}s", flush=True)
        finally:
            await asyncio.sleep(0.5)
            self.swapping = None
        self.spawn(self.broadcast())

    async def publish_offline(self):
        """Tell mpv's offline.lua which videos are saved whole, so they play from the file, not the stream."""
        files = await asyncio.to_thread(download.offline, self.cfg) if self.cfg.get("offline", True) else {}
        await self.c.command("set_property", "user-data/hum/offline", files)

    def set_dl(self, state):
        """Publish the download's progress: user-data/hum/download for the TUI, the state for the widget."""
        self.dl_state = state
        self.spawn(self.c.command("set_property", "user-data/hum/download", state or False))
        self.spawn(self.broadcast())

    def lyric_apps(self):
        """Is an app connected that shows the lyric line (it said so in its hello)?"""
        return any(self.caps.get(w, {}).get("lyrics") for w in self.companions)

    async def push(self, msg, need=None):
        """A message to the companion apps: the whole state, a toast, or (to apps that said they take them,
        need="lyrics") the lyric line."""
        line = (json.dumps(msg, ensure_ascii=False) + "\n").encode()
        plain = None                                       # the state for apps from before lyric lines (no hello):
        if "playing" in msg and "lyric" in msg:            # they took any line with "lyric" for a lyric line
            plain = (json.dumps({k: v for k, v in msg.items() if k != "lyric"}, ensure_ascii=False) + "\n").encode()
        for w in list(self.companions):
            lyrics = self.caps.get(w, {}).get("lyrics")
            if need and not self.caps.get(w, {}).get(need):
                continue
            try:
                w.write(line if lyrics or plain is None else plain)
                await asyncio.wait_for(w.drain(), 5)       # (an app that stopped reading must not hold up the rest)
            except Exception:
                self.companions.discard(w)
                w.close()

    async def account_from_app(self, msg):
        """Cookies from the app's sign-in page (or its silent renewal): checked with YouTube Music, then kept.
        Never logged; the app hears the account's name, or why not."""
        from . import account
        cookie, renew = msg.get("cookie"), msg.get("renew")
        if not isinstance(cookie, str) or not cookie:
            return
        try:
            a = await asyncio.to_thread(account.sign_in, cookie, str(msg.get("authuser") or "0"), "app")
        except Exception as e:
            print(f"hum daemon: the app's sign-in didn't work ({type(e).__name__})", flush=True)
            await self.push(dict(login="failed", toast="hum: YouTube Music didn't take that sign-in"))
            return
        print("hum daemon: signed in to YouTube Music" + (" again" if renew else ""), flush=True)
        await self.push(dict(login="ok", **({} if renew else dict(toast=f"hum: signed in as {a.get('name')}"))))
        try:
            await self.c.command("script-message", "hum-account", "ok")
        except Exception:
            pass

    async def renew_login(self):
        if any(self.caps.get(w, {}).get("login") for w in self.companions):
            await self.push(dict(login="renew"), need="login")
        else:                                              # (no app connected that can: try to start it)
            await asyncio.to_thread(wake_companion, ("--es", "login", "renew"))

    async def tell(self, text, src, error=False, done=False):
        """The TUI hears every download message (script-message hum-status text level src: done / error end a
        request, so `hum download` knows when to stop waiting); the phone shows a toast when it asked."""
        try:
            await self.c.command("script-message", "hum-status", text, "error" if error else "done" if done else "info", src)
        except Exception:
            pass
        if src == "phone" and self.companions:
            await self.push(dict(toast=text))
        elif src == "phone" and shutil.which("termux-toast"):
            await asyncio.to_thread(subprocess.run, ["termux-toast", text], capture_output=True, timeout=10)

    # -------------------------------------------------------------- android (Termux:API fallback)
    def update_wakelock(self):
        self.set_wakelock(bool(self.vid) and not self.paused)

    def set_wakelock(self, on, wait=False):
        if not self.cfg["wake_lock"] or on == self.wakelock or not shutil.which("termux-wake-lock"):
            return
        self.wakelock = on
        cmd = ["termux-wake-lock" if on else "termux-wake-unlock"]
        if wait:                                           # at exit: delivered before a new daemon can take the lock
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def notify(self):
        try:
            await self._notify()
        except subprocess.TimeoutExpired as e:             # Termux:API answers slowly now and then: try next time
            self.notify_line = None
            print(f"hum daemon: {e.cmd[0]} timed out", flush=True)

    async def _notify(self):
        if not self.has_api or not self.cfg["notification"]:
            return
        await asyncio.sleep(0.3)                           # coalesce bursts (path + pause + meta)
        if self.companions:                                # the companion app shows the real media card
            if self.notify_line == "companion":            # (the fallback card is gone already: no Termux:API call)
                return
            await asyncio.to_thread(subprocess.run, ["termux-notification-remove", NOTE_ID], timeout=10)
            self.notify_line = "companion"
            return
        if not self.vid:
            line = None
        else:
            m = await self.meta(self.vid)
            pos = await self.c.get("time-pos", 0) or 0
            chs, ci, lm = await self.loop_info()
            line = (self.vid, m.get("title") or await self.c.get("media-title", ""), m.get("sub", ""), self.paused, m.get("thumb"),
                    int(pos // 15), ci, lm)            # the card's progress: redrawn every 15 s, and on a chapter or loop change
        if line == self.notify_line:
            return
        self.notify_line = line
        if line is None:
            await asyncio.to_thread(subprocess.run, ["termux-notification-remove", NOTE_ID], timeout=10)
            return
        vid, title, sub, paused, thumb, _, ci, lm = line
        # Termux:API can't make a real media card (no media session: that is the companion's job). With a cover it
        # draws a big picture, which hides media buttons, so the controls are plain buttons under the picture.
        # Each runs `hum` against this daemon's own socket.
        hum = f"HUM_SOCKET={shlex.quote(paths.socket())} {shlex.quote(shutil.which('hum') or 'hum')}"
        m = await self.meta(vid)
        line2 = chapters.label(chs, ci) or " · ".join(x for x in (sub, m.get("album")) if x) or "hum"
        if lm != "off":
            line2 = "⟲ " + line2
        args = ["termux-notification", "--id", NOTE_ID, "--ongoing", "--alert-once", "--priority", "low",
                "--icon", "music_note", "--title", title or vid, "--content", ("Paused · " if paused else "") + line2,
                "--button1", "⏮\ufe0e  Prev", "--button1-action", f"{hum} prev",
                "--button2", "►  Play" if paused else "❚❚  Pause", "--button2-action", f"{hum} {'play' if paused else 'pause'}",
                "--button3", "Next  ⏭\ufe0e", "--button3-action", f"{hum} next",
                "--action", "am start -n com.termux/.app.TermuxActivity >/dev/null 2>&1"]
        img = await asyncio.to_thread(art.fetch, vid, thumb)
        if img:
            try:                                           # a wide card: small cover, progress over the heatmap
                dur = self.duration or m.get("duration") or 0
                heat = (await asyncio.to_thread(yt.media, vid) or {}).get("heatmap")
                loop = (await self.c.get("ab-loop-a"), await self.c.get("ab-loop-b")) if lm == "chapter" else None
                img = await asyncio.to_thread(art.now_card, img, pos, dur, heat, None, [c["start"] for c in chs[1:]], loop)
            except Exception as e:
                print("hum daemon: notification card:", e, flush=True)
            args += ["--image-path", img]
        await asyncio.to_thread(subprocess.run, args, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _report(t):
    if t.cancelled() or isinstance(t.exception(), mpv.MpvError) and "went away" in str(t.exception()):
        return                                             # (mpv quitting: the jobs still running just stop)
    if t.exception():
        import traceback
        traceback.print_exception(t.exception(), file=sys.stdout)
        sys.stdout.flush()


def _history(n):
    """The last n lines of history.jsonl, parsed (plays {id, t, …} and listening times {end, t, secs})."""
    out = []
    for line in paths.tail(paths.state("history.jsonl"), n):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def main():
    # one daemon per user, like a server: a second `hum daemon` (two hums started at once) just leaves
    # (wait a little: right after `hum quit` the old daemon may still be exiting and holding the lock)
    lock = open(paths.state("daemon.lock"), "w")
    end = time.monotonic() + 10
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() > end or running():
                print("hum daemon: already running", flush=True)
                return
            time.sleep(0.2)
    asyncio.run(Daemon().run())
