"""The next song looked up while this one plays, so a skip or a song's end doesn't wait ~6 s for yt-dlp.

mpv's ytdl_hook runs assets/ytdl_shim.py in place of yt-dlp (hum points ytdl_hook-ytdl_path at a small wrapper).
The shim asks the daemon over a Unix socket (owner only); the daemon runs the real yt-dlp with exactly the
arguments the hook gave (a proxy or cookies from the user's mpv_args stay), keeps the answer a while, and
runs the same command for the next song ahead of time. One yt-dlp run per song, as before, just earlier:
yt-dlp isn't kept loaded (a warm one was only ~1 s faster, YouTube's per-song challenge is the cost, and it
would hold ~100 MB). A link whose stream failed is forgotten, so its retry asks YouTube afresh.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import sys
import time

from . import paths

AHEAD_MARGIN = 2 * 3600                                    # a link looked up ahead must have 2 h left (links last ~6 h)


def url_of(args):
    """The link ytdl_hook asks about (its arguments end `-- URL`), or None if these aren't the hook's."""
    if len(args) >= 2 and args[-2] == "--" and re.match(r"^https?://\S+$", args[-1]):
        return args[-1]
    return None


class Resolver:
    def __init__(self, real):
        self.real = real if os.path.isabs(real) else (shutil.which(real) or real)   # the yt-dlp to run
        self.cache = {}                                    # the command (a tuple) -> (when, stdout)
        self.busy = {}                                     # the same -> its run under way (one per command)
        self.last = None                                   # the hook's last arguments, to ask ahead with
        self.waiting = {}                                  # the same -> how many shims wait for it
        self.mine = set()                                  # commands the look-ahead started (kept if mpv skips)
        self.failed = set()                                # links yt-dlp itself failed on, last time
        self.sock = paths.state("ytdl.sock")
        self.hits = self.runs = 0

    def wrapper(self):
        """The executable ytdl_hook runs: the shim, told this socket and the real yt-dlp to fall back on."""
        shim = os.path.join(os.path.dirname(__file__), "assets", "ytdl_shim.py")
        q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"
        body = f"#!/bin/sh\nexec {q(sys.executable)} -I -S {q(shim)} {q(self.sock)} {q(self.real)} \"$@\"\n"
        f = paths.state("ytdl")
        try:
            with open(f) as fh:
                if fh.read() == body:
                    return f
        except OSError:
            pass
        with open(f + ".new", "w") as fh:
            fh.write(body)
        os.chmod(f + ".new", 0o700)
        os.replace(f + ".new", f)
        return f

    async def serve(self):
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        old = os.umask(0o177)                              # born owner-only: no moment when others could connect
        try:
            server = await asyncio.start_unix_server(self.conn, self.sock, limit=1 << 20)
        finally:
            os.umask(old)
        os.chmod(self.sock, stat.S_IRUSR | stat.S_IWUSR)
        return server

    async def conn(self, reader, writer):
        try:
            msg = json.loads(await asyncio.wait_for(reader.readline(), 5))
            args = [str(a) for a in msg.get("args", [])] if isinstance(msg, dict) else []
            if url_of(args) is None:
                reply = dict(code=None)                    # not the hook's question: the shim runs yt-dlp itself
            else:
                self.last = args
                key = tuple(args)
                ask = asyncio.ensure_future(self.answer(key))
                gone = asyncio.ensure_future(reader.read(1))   # (EOF: mpv killed the shim, e.g. the song was skipped)
                self.waiting[key] = self.waiting.get(key, 0) + 1
                try:
                    await asyncio.wait([ask, gone], return_when=asyncio.FIRST_COMPLETED)
                finally:
                    self.waiting[key] -= 1
                    gone.cancel()
                if not ask.done():                         # nobody wants this one now: stop its yt-dlp,
                    ask.cancel()                           # unless it's the look-ahead's or someone else waits
                    run = self.busy.get(key)
                    if run and not self.waiting.get(key) and key not in self.mine:
                        run.cancel()
                    return
                reply = ask.result()
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    def fresh(self, key, margin=0):
        """The kept answer for this command, if its stream links are good for `margin` seconds more."""
        hit = self.cache.get(key)
        return hit if hit and hit[0] - margin > time.time() else None

    async def answer(self, key):
        hit = self.fresh(key)
        if hit:
            self.hits += 1
            reply = dict(code=0, out=hit[1], err="")
        else:
            if key not in self.busy:
                self.busy[key] = asyncio.ensure_future(self._run(key))
            reply = await asyncio.shield(self.busy[key])
        # YouTube's links work from `available_at` (~3 s after the lookup): mpv 0.42 waits for it itself, older
        # ones don't; waiting here does the same for both, and a song looked up ahead is long past it
        wait = available_at(reply.get("out") or "") - time.time() if reply.get("code") == 0 else 0
        if 0 < wait < 30:
            await asyncio.sleep(wait)
        return reply

    async def _run(self, key):
        self.runs += 1
        p = None
        try:
            p = await asyncio.create_subprocess_exec(self.real, *key, stdin=asyncio.subprocess.DEVNULL,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await p.communicate()
            out, err = out.decode(errors="replace"), err.decode(errors="replace")
            if p.returncode == 0 and out.strip():
                self.cache[key] = (good_until(out), out)
                self.failed.discard(key[-1])
                while len(self.cache) > 4:                 # (long JSONs, ~0.7 MB each: this song, the next, a spare)
                    self.cache.pop(min(self.cache, key=lambda k: self.cache[k][0]))
            else:
                self.failed.add(key[-1])                   # (yt-dlp itself couldn't: no point retrying the stream)
            return dict(code=p.returncode, out=out, err=err)
        except OSError as e:
            return dict(code=None, err=str(e))             # (couldn't run it: the shim tries itself)
        except asyncio.CancelledError:
            if p and p.returncode is None:
                p.kill()
                await p.wait()
            raise
        finally:
            self.busy.pop(key, None)
            self.mine.discard(key)

    def ahead(self, url):
        """Look this link up now, the way the hook asked last time (only after it has asked once)."""
        if not self.last or not url or url_of(self.last) is None:
            return None
        key = (*self.last[:-1], url)
        if key in self.busy or self.fresh(key, AHEAD_MARGIN):
            return None
        self.mine.add(key)
        self.busy[key] = t = asyncio.ensure_future(self._run(key))
        t.add_done_callback(lambda t: t.cancelled() or t.result().get("code") == 0 or print(
            "hum daemon: looking the next song up failed: "
            + ((t.result().get("err") or "").strip().splitlines() or ["?"])[-1][:200], flush=True))
        return t

    def forget(self, url):
        """A stream from this link failed: its next lookup goes to YouTube again."""
        for k in [k for k in self.cache if k[-1] == url]:
            self.cache.pop(k, None)


def available_at(out):
    """When the stream links in yt-dlp's answer start to work (0: now)."""
    at = [int(x) for x in re.findall(r'"available_at": (\d{9,11})', out)]
    return max(at) if at else 0


def good_until(out):
    """Until when the stream links in yt-dlp's answer work: the earliest expire= in them, less 10 minutes
    (5 hours from now if they don't say: YouTube's last ~6)."""
    ends = [int(x) for x in re.findall(r"[?&/]expire[=/](\d{9,11})", out)]
    return (min(ends) - 600) if ends else time.time() + 5 * 3600
