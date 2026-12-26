"""mpv JSON IPC clients (sync for the CLI, asyncio for the TUI and daemon) and the queue commands they share.

All of hum's shared state lives in the mpv process: the playlist is the queue, and track metadata
(title, artist, thumb, length) sits in mpv's user-data/hum/meta map, so every client sees the same thing.
"""
from __future__ import annotations

import json
import socket as _socket
import time

from . import paths, yt

META = "user-data/hum/meta"


class MpvError(Exception):
    pass


def _meta_of(item):
    keep = ("title", "sub", "artists", "album", "duration", "thumb")
    return {k: item[k] for k in keep if item.get(k) is not None}


def _load(it, flag, index=None):
    title = it.get("title") or it["id"]
    if it.get("sub"):
        title = f"{it['sub']} - {title}"
    c = dict(name="loadfile", url=yt.watch_url(it["id"]), flags=flag, options={"force-media-title": title})
    if it.get("start"):                                    # a saved chapter: its mix, from there
        c["options"]["start"] = str(it["start"])
    if index is not None:
        c["index"] = index
    return c


def enqueue_cmds(items, mode="append", pos=-1, count=0, ids=()):
    """Commands that put video items in the queue; pos/count are the current playlist-pos and playlist-count.
    mode: append (end), next (after the current track), play (after the current track, and start it now),
    replace (the items become the queue). ids: the queue's video ids, in order: playing one song that is
    already queued jumps to it (the first copy from the current track on) instead of adding another copy."""
    cmds = [["set_property", f"{META}/{it['id']}", _meta_of(it)] for it in items]
    if not items:
        return cmds
    if mode == "play" and len(items) == 1 and items[0]["id"] in ids and not items[0].get("start"):
        at = [i for i, v in enumerate(ids) if v == items[0]["id"]]
        return cmds + [["playlist-play-index", next((i for i in at if i >= (pos or 0)), at[0])]]
    if mode == "replace":
        cmds += [_load(it, "replace" if i == 0 else "append") for i, it in enumerate(items)]
    elif mode in ("next", "play"):
        at = pos + 1 if pos is not None and pos >= 0 else count
        cmds += [_load(it, "insert-at", at + i) for i, it in enumerate(items)]
        if mode == "play":
            cmds.append(["playlist-play-index", at])
    else:
        cmds += [_load(it, "append-play") for it in items]
    return cmds


def play_cmds(items, at=0):
    """A fresh queue: the items, playing item at (an album from the song picked, the ones before it kept for ⏮)."""
    cmds = enqueue_cmds(items, "replace")
    if at:
        cmds.append(["playlist-play-index", at])
    return cmds + [["set_property", "pause", False]]


async def aplay(c, items, at=0, radio=False):
    """Play items as the new queue; radio: one song picked on its own, so its radio follows it (the daemon)."""
    await c.run(play_cmds(items, at))
    if radio and items:
        await c.command("script-message", "hum-radio", items[0]["id"])


def play(c, items, at=0, radio=False):
    c.run(play_cmds(items, at))
    if radio and items:
        c.command("script-message", "hum-radio", items[0]["id"])


async def aenqueue(c, items, mode):
    """enqueue_cmds for the async client (reads the current position first)."""
    pos, count = await c.get("playlist-pos", -1), await c.get("playlist-count", 0)
    await c.run(enqueue_cmds(items, mode, pos, count, _ids(await c.get("playlist", []))))


def enqueue(c, items, mode):
    c.run(enqueue_cmds(items, mode, c.get("playlist-pos", -1), c.get("playlist-count", 0), _ids(c.get("playlist", []))))


def _ids(playlist):
    return [yt.vid_of(e.get("filename", "")) for e in playlist or []]


def _wire(cmd, rid):
    msg = {"command": cmd, "request_id": rid}
    return (json.dumps(msg, ensure_ascii=False) + "\n").encode()


class Client:
    """Blocking client: one request at a time."""

    def __init__(self, path=None, timeout=10):
        self.s = _socket.socket(_socket.AF_UNIX)
        self.s.settimeout(timeout)
        self.s.connect(path or paths.socket())
        self.buf = b""
        self.rid = 0

    def command(self, *cmd):
        c = cmd[0] if len(cmd) == 1 and isinstance(cmd[0], (dict, list)) else list(cmd)
        self.rid += 1
        self.s.sendall(_wire(c, self.rid))
        while True:
            while b"\n" not in self.buf:
                chunk = self.s.recv(65536)
                if not chunk:
                    raise MpvError("mpv closed the connection")
                self.buf += chunk
            line, self.buf = self.buf.split(b"\n", 1)
            msg = json.loads(line)
            if msg.get("request_id") == self.rid:
                if msg.get("error") != "success":
                    raise MpvError(f"{c}: {msg.get('error')}")
                return msg.get("data")

    def get(self, prop, default=None):
        try:
            return self.command("get_property", prop)
        except MpvError:
            return default

    def run(self, cmds):
        for c in cmds:
            self.command(c)

    def close(self):
        self.s.close()


class AsyncClient:
    """asyncio client: concurrent requests, property observers and event callbacks."""

    def __init__(self, path=None):
        self.path = path or paths.socket()
        import asyncio                                     # (here, not at the top: the CLI never needs it)
        self.rid = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.observers: dict[int, callable] = {}
        self.event_cbs = []
        self.reader = self.writer = None
        self.task = None
        self.closed = asyncio.Event()

    async def connect(self):
        import asyncio
        self.reader, self.writer = await asyncio.open_unix_connection(self.path, limit=16 * 1024 * 1024)
        self.task = asyncio.create_task(self._read())
        return self

    async def _read(self):
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "request_id" in msg and msg["request_id"] in self.pending:
                    fut = self.pending.pop(msg["request_id"])
                    if not fut.done():
                        if msg.get("error") == "success":
                            fut.set_result(msg.get("data"))
                        else:
                            fut.set_exception(MpvError(msg.get("error")))
                elif msg.get("event") == "property-change":
                    cb = self.observers.get(msg.get("id"))
                    if cb:
                        cb(msg.get("name"), msg.get("data"))
                elif "event" in msg:
                    for cb in list(self.event_cbs):
                        cb(msg)
        except OSError:
            pass                                           # mpv quit: the socket dropped
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(MpvError("mpv went away"))
                    f.exception()                          # (marked seen: a caller that stopped waiting logs no warning)
            self.pending.clear()
            self.closed.set()

    async def command(self, *cmd):
        if self.closed.is_set():
            raise MpvError("mpv went away")
        c = cmd[0] if len(cmd) == 1 and isinstance(cmd[0], (dict, list)) else list(cmd)
        self.rid += 1
        import asyncio
        fut = asyncio.get_running_loop().create_future()
        rid = self.rid
        self.pending[rid] = fut
        try:
            self.writer.write(_wire(c, rid))
            await self.writer.drain()
        except OSError:                                    # mpv quit under us: the same answer as any other call
            self.pending.pop(rid, None)
            raise MpvError("mpv went away") from None
        return await fut

    async def get(self, prop, default=None):
        try:
            return await self.command("get_property", prop)
        except MpvError:
            return default

    async def run(self, cmds):
        for c in cmds:
            await self.command(c)

    async def observe(self, prop, cb):
        oid = len(self.observers) + 1
        self.observers[oid] = cb
        await self.command("observe_property", oid, prop)

    def on_event(self, cb):
        self.event_cbs.append(cb)

    def close(self):
        if self.writer:
            self.writer.close()


def wait_socket(path=None, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            Client(path, timeout=2).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False
