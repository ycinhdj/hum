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

KEEP = 3600                                                # seconds an answer is used (stream links last ~6 h)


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
                reply = await self.answer(tuple(args))
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    def fresh(self, key, keep=KEEP):
        hit = self.cache.get(key)
        return hit if hit and time.time() - hit[0] < keep else None

    async def answer(self, key):
        hit = self.fresh(key)
        if hit:
            self.hits += 1
            return dict(code=0, out=hit[1], err="")
        if key not in self.busy:
            self.busy[key] = asyncio.ensure_future(self._run(key))
        return await asyncio.shield(self.busy[key])

    async def _run(self, key):
        self.runs += 1
        try:
            p = await asyncio.create_subprocess_exec(self.real, *key, stdin=asyncio.subprocess.DEVNULL,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await p.communicate()
            out, err = out.decode(errors="replace"), err.decode(errors="replace")
            if p.returncode == 0 and out.strip():
                self.cache[key] = (time.time(), out)
                while len(self.cache) > 12:                # (long JSONs, ~0.7 MB each: keep the newest few)
                    self.cache.pop(min(self.cache, key=lambda k: self.cache[k][0]))
            return dict(code=p.returncode, out=out, err=err)
        except OSError as e:
            return dict(code=None, err=str(e))             # (couldn't run it: the shim tries itself)
        finally:
            self.busy.pop(key, None)

    def ahead(self, url):
        """Look this link up now, the way the hook asked last time (only after it has asked once)."""
        if not self.last or not url or url_of(self.last) is None:
            return None
        key = (*self.last[:-1], url)
        if key in self.busy or self.fresh(key, KEEP / 2):  # (half: a link looked up ahead has time left to play)
            return None
        self.busy[key] = t = asyncio.ensure_future(self._run(key))
        t.add_done_callback(lambda t: t.cancelled() or t.result().get("code") == 0 or print(
            "hum daemon: looking the next song up failed: "
            + ((t.result().get("err") or "").strip().splitlines() or ["?"])[-1][:200], flush=True))
        return t

    def forget(self, url):
        """A stream from this link failed: its next lookup goes to YouTube again."""
        for k in [k for k in self.cache if k[-1] == url]:
            self.cache.pop(k, None)
