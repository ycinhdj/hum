"""hum's command line: `hum` opens the player; the subcommands drive it from scripts, widgets and notifications."""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import sys

from . import __version__, chapters, config, control, mpv, yt
from .fmt import clock

HELP = """\
hum                       open the player (starts playback daemon if needed)
hum play [QUERY|URL]      play now, as a new queue: a song with its radio, a playlist as it is; no argument = resume
hum add QUERY|URL         add to the end of the queue
hum next-up QUERY|URL     play after the current track
hum radio [QUERY|URL]     start a radio (from the current track if no argument)
hum pause | toggle | next | prev | stop   (next / prev: by chapter in a mix; `next track` for the next video)
hum seek [+|-]SECONDS     relative seek; plain number = absolute
hum sleep [MIN|song|off]  pause in MIN minutes (fading out), or at the end of this song
hum even [on|off]         even volume: loud and quiet songs levelled to a similar loudness
hum wrapped [YEAR|YYYY-MM|month|all] [--card]   your year (or month) in music (--card: a picture to share)
hum convert                  make saved Opus songs .m4a (for watches, cars, iPhones), tags and covers kept
hum vol [+|-]N            volume
hum autoplay on|off|song|likes   when the queue runs out, go on with the last song's radio (song), or
                          with your likes and songs like them (likes: signed in)
hum radio likes           play a radio from your likes now (signed in)
hum chapters              the chapters of this video (if it has some)
hum chapter N|next|prev   play chapter N (from 1), or the next / previous one
hum loop [off|chapter|track]   repeat this chapter or the track; no argument = cycle
hum download [chapter [N]]     save the song (or this chapter, or chapter N) to Music/hum
hum download queue             save every song up next (again: stop)
hum login [BROWSER|paste|FILE]   sign in to YouTube Music: on the phone, the hum app's sign-in page; on a
                          computer, your browser's session (or paste request headers / cookies.txt)
hum logout | account      sign out (deletes the cookies) · who you are signed in as
hum liked | playlists | home   your liked songs (hum play liked), your playlists, your home feed
hum like | dislike | unlike [URL]   rate this song (or that one) on YouTube Music
hum status [--json]       what is playing
hum queue                 the queue
hum fix-audio             reopen the audio output (if Android went silent)
hum quit                  stop playback and the daemon
hum update                update hum, yt-dlp and the companion app (re-runs the installer)
"""

INSTALLER = "https://raw.githubusercontent.com/ycinhdj/hum/main/install.sh"


def _items(arg):
    """QUERY or URL -> list of video items (`liked`: your liked songs, when signed in)."""
    if arg.strip().lower() in ("liked", "likes"):
        from . import account
        if account.signed_in():
            v = yt.liked()
            songs = v["sections"][0]["items"] if v["sections"] else []
            if not songs:
                raise SystemExit("hum: no liked songs yet")
            return songs
    if yt.is_link(arg):
        kind, v = yt.resolve(arg)
        return [v] if kind == "video" else [i for s in v["sections"] for i in s["items"] if i["type"] == "video"]
    res = yt.search(arg, "music")
    songs = next((s["items"] for s in res["sections"] if s["title"] == "songs"), [])
    if not songs:
        res = yt.search(arg, "video")
        songs = res["sections"][0]["items"] if res["sections"] else []
    if not songs:
        raise SystemExit(f"hum: nothing found for {arg!r}")
    return songs[:1]


def _account(cmd, arg):
    """hum login [BROWSER|paste|FILE] · logout · account · liked · playlists · home (no player needed)."""
    from . import account
    if cmd == "logout":
        gone = account.logout()
        if control.running():                              # (the hum app forgets its sign-in too)
            try:
                mpv.Client(timeout=3).command("script-message", "hum-logout")
            except Exception:
                pass
        print("signed out (the cookies are deleted)" if gone else "hum: not signed in")
        return
    if cmd == "account":
        a = account.load()
        if not a:
            print("not signed in: run  hum login")
            return
        try:
            name, handle = account.call(lambda m: (lambda i: (i.get("accountName"), i.get("channelHandle")))(m.get_account_info()))
            ok = ""
        except Exception as e:
            name, handle, ok = a.get("name"), a.get("handle"), f"  (YouTube didn't take the cookies just now: {type(e).__name__})"
        src = {"app": "the hum app"}.get(a.get("source"), (a.get("source") or "").replace("browser:", "") or "?")
        print(f"signed in as {name}{f' ({handle})' if handle else ''}, from {src}{ok}")
        return
    if cmd == "login":
        return _login(arg)
    if not account.signed_in():
        raise SystemExit("hum: not signed in: run  hum login")
    if cmd == "liked":
        v = yt.liked()
        items = v["sections"][0]["items"] if v["sections"] else []
        for i in items:
            print(f"{i['title']} — {i.get('sub') or ''}")
        print(f"\n{len(items)} liked songs · play them: hum play liked")
    elif cmd == "playlists":
        v = yt.my_home()
        for i in v["sections"][0]["items"]:
            print(f"{i['title']}  ({i.get('sub') or 'playlist'})  hum play https://music.youtube.com/playlist?list={i['id']}")
    elif cmd == "home":
        for s in yt.my_home()["sections"][1:]:
            print(f"\n{s['title'].upper()}")
            for i in s["items"][:8]:
                print(f"  {i['title']} — {i.get('sub') or i['type']}")


def _app_version():
    """The hum app's version code on this phone (0: not installed or unknown)."""
    import subprocess
    try:
        out = subprocess.run(["cmd", "package", "list", "packages", "--show-versioncode", "com.ycinhdj.hum"],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return 1 << 30                                     # (can't tell: try anyway)
    m = re.search(r"package:com\.ycinhdj\.hum versionCode:(\d+)", out)
    return int(m.group(1)) if m else 0


def _login(arg):
    import subprocess
    import time
    from . import account
    a = None
    if arg in ("paste", "-") or (arg == "" and not sys.stdin.isatty()):
        text = sys.stdin.read() if not sys.stdin.isatty() or arg == "-" else ""
        if not text and shutil.which("termux-clipboard-get"):
            text = subprocess.run(["termux-clipboard-get"], capture_output=True, text=True, timeout=10).stdout
            src = "the clipboard"
        else:
            src = "what you pasted"
        if not text:
            print("paste the request headers (or the Cookie header, a cURL command, cookies.txt), then Ctrl-D:")
            text = sys.stdin.read()
        got = account.from_text(text)
        if not got:
            raise SystemExit(f"hum: no signed-in YouTube cookie in {src} (it needs {account.NEED})")
        a = account.sign_in(*got, source="paste")
    elif arg and os.path.isfile(os.path.expanduser(arg)):
        with open(os.path.expanduser(arg), errors="replace") as f:
            got = account.from_text(f.read())
        if not got:
            raise SystemExit(f"hum: no signed-in YouTube cookie in {arg} (it needs {account.NEED})")
        a = account.sign_in(*got, source="paste")
    elif arg in account.BROWSERS or (arg == "" and not control.on_termux()):
        try:
            c, b = account.from_browser(arg or None)
        except account.NotSignedIn as e:
            raise SystemExit(f"hum: {e}\n  sign in at https://music.youtube.com in your browser, then  hum login  again"
                             f"\n  (or: hum login paste)")
        a = account.sign_in(c, "0", f"browser:{b}")
    elif arg == "":                                        # the phone: the hum app's sign-in page
        if _app_version() < 4027:                          # (built before the sign-in page: it ignores the request)
            raise SystemExit("hum: the hum app on this phone is too old for signing in: update it (hum update), "
                             "then hum login again")
        before = (account.load() or {}).get("at")
        control.wake_companion(extra=("--es", "login", "start"))
        print("sign in on the hum app's page (it just opened); waiting…  (Ctrl-C to stop; or: hum login paste)")
        end = time.time() + 600
        while time.time() < end:
            time.sleep(1)
            now = account.load() or {}
            if now.get("at") != before:
                a = now
                break
        if not a:
            raise SystemExit("hum: no sign-in came from the app (update it with  hum update  if it showed no page)")
    else:
        raise SystemExit("usage: hum login [paste|FILE|" + "|".join(account.BROWSERS) + "]")
    handle = f" ({a['handle']})" if a.get("handle") else ""
    print(f"signed in as {a.get('name')}{handle}")


def _client():
    if not control.ensure():
        raise SystemExit("hum: could not start mpv (see ~/.local/state/hum/mpv.log)")
    return mpv.Client()


def status(c, as_json=False):
    path = c.get("path")
    vid = yt.vid_of(path or "")
    meta = (c.get(f"{mpv.META}/{vid}") if vid else None) or {}
    st = dict(id=vid, title=meta.get("title") or c.get("media-title"), artist=meta.get("sub"),
              position=c.get("time-pos"), duration=c.get("duration") or meta.get("duration"),
              paused=c.get("pause"), volume=c.get("volume"), queue_pos=c.get("playlist-pos"), queue_len=c.get("playlist-count"),
              autoplay=c.get("user-data/hum/autoplay"), autoplay_from=c.get("user-data/hum/radio-from") or "song")
    if as_json:
        print(json.dumps(st, ensure_ascii=False))
    elif not vid:
        print("nothing playing")
    else:
        icon = "⏸" if st["paused"] else "▶"
        print(f"{icon} {st['title']}" + (f" — {st['artist']}" if st["artist"] else ""))
        print(f"  {clock(st['position'])} / {clock(st['duration'])}   track {st['queue_pos'] + 1}/{st['queue_len']}   vol {int(st['volume'] or 0)}")


async def _download(kind, i):
    """Ask the player to save it and follow along (progress on a terminal); 0 once saved, 1 if not."""
    c = await mpv.AsyncClient().connect()
    import asyncio
    me, done = f"cli-{os.getpid()}", asyncio.get_running_loop().create_future()
    tty = sys.stdout.isatty()

    def news(ev):
        a = ev.get("args") or []
        if ev.get("event") != "client-message" or a[:1] != ["hum-status"] or a[3:4] != [me]:
            return
        print(("\r" if tty else "") + a[1] + "      ", flush=True)
        if a[2] in ("done", "error") and not done.done():
            done.set_result(1 if a[2] == "error" or not a[1].startswith("saved") else 0)

    def progress(_, d):
        if tty and isinstance(d, dict) and d.get("stage"):
            print(f"\r  {d['stage']} {d.get('pct', 0)}%   ", end="", flush=True)

    c.on_event(news)
    await c.observe("user-data/hum/download", progress)
    await c.command("script-message", "hum-download", kind, i, me)
    gone = asyncio.ensure_future(c.closed.wait())
    try:                                                   # (the player quit, or it never answers: don't hang)
        await asyncio.wait([done, gone], timeout=3600, return_when=asyncio.FIRST_COMPLETED)
        if done.done():
            return done.result()
        print("\nhum: the player went away" if gone.done() else "\nhum: no word from the player", file=sys.stderr)
        return 1
    finally:
        gone.cancel()
        c.close()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("ui", "tui", "daemon"):   # (their own errors, with their tracebacks)
        return _main(argv)
    try:
        return _main(argv)
    except mpv.MpvError as e:                              # e.g. a seek before the song has loaded
        raise SystemExit(f"hum: the player said no ({e})")
    except ConnectionError:
        raise SystemExit("hum: the player went away")
    except KeyboardInterrupt:                              # Ctrl-C (e.g. while hum login waits): no traceback
        raise SystemExit(130)
    except Exception as e:                                 # the network (YouTube cut the connection, no internet)
        import socket
        import ssl
        if type(e).__module__.split(".")[0] in ("requests", "urllib3", "http") \
                or isinstance(e, (TimeoutError, socket.gaierror, ssl.SSLError)) or type(e).__name__ == "URLError":
            raise SystemExit(f"hum: couldn't reach YouTube ({type(e).__name__}): try again in a moment")
        raise


def _main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("ui", "tui"):
        from .tui import run
        return run()
    if argv[0] in ("-h", "--help", "help"):
        print(HELP, end="")
        return
    if argv[0] in ("-V", "--version"):
        print(f"hum {__version__}")
        return
    if argv[0] == "daemon":
        from . import daemon
        return daemon.main()
    if argv[0] == "update":
        import shlex
        import subprocess
        args = " ".join(shlex.quote(a) for a in argv[1:])
        raise SystemExit(subprocess.call(["sh", "-c", f"curl -fsSL {INSTALLER} | sh -s -- {args}"]))
    # (by hand, not argparse: on Python 3.14 it loads ~45 ms of modules, for two flags)
    flags = {w for w in argv if w.startswith("--")}
    if flags - {"--json", "--card"}:
        raise SystemExit(f"hum: unknown option {sorted(flags - {'--json', '--card'})[0]} (see hum --help)")
    words = [w for w in argv if w not in flags]
    if not words:
        print(HELP, end="")
        raise SystemExit(2)
    cmd, arg = words[0], " ".join(words[1:]).strip()
    a = type("Args", (), dict(json="--json" in flags, card="--card" in flags))
    if cmd in ("seek", "vol", "volume") and arg:
        try:
            float(arg)
        except ValueError:
            raise SystemExit(f"usage: hum {cmd} {'[+|-]SECONDS' if cmd == 'seek' else '[+|-]N'}")

    if cmd == "convert":                                   # saved .opus -> .m4a (no player needed)
        from . import download
        if not shutil.which("ffmpeg"):
            raise SystemExit("hum: converting needs ffmpeg (pkg install ffmpeg)")
        print(f"converting the saved Opus songs in {download.target_dir(config.load())} to .m4a…")
        done, failed = download.convert(config.load())
        if done and control.running():                     # a running player plays the .m4a from now on
            try:
                c = mpv.Client(timeout=2)
                c.command("script-message", "hum-saved")
                c.close()
            except (OSError, mpv.MpvError):
                pass
        print(f"converted {done}" + (f", {failed} failed" if failed else "") if done or failed else "nothing to convert")
        raise SystemExit(1 if failed else 0)

    if cmd == "wrapped":                                   # hum wrapped [YEAR|all] [--card] (no player needed)
        import subprocess
        from . import download, wrapped
        from rich.console import Console
        words = arg.split()
        today = datetime.date.today()
        year, month = today.year, None
        for w in words:
            m = re.fullmatch(r"(\d{4})-(\d{1,2})", w)
            if w == "all":
                year = None
            elif w == "month":
                month = today.month
            elif m and 1 <= int(m[2]) <= 12:
                year, month = int(m[1]), int(m[2])
            elif w.isdigit():
                year = int(w)
            else:
                raise SystemExit("usage: hum wrapped [YEAR|YYYY-MM|month|all] [--card]")
        month = month if year else None
        s = wrapped.summary(year, month=month)
        if not s:
            raise SystemExit(f"hum: nothing played in {wrapped.label(year, month)} yet" if year else "hum: nothing played yet")
        try:
            lib = download.library(config.load())
            saved = (sum(e["start"] is None for e in lib), sum(e["start"] is not None for e in lib))
        except Exception:
            saved = None
        Console().print(wrapped.text(s, saved))
        if a.card:
            pics = os.path.expanduser("~/storage/shared/Pictures") if os.path.isdir(os.path.expanduser("~/storage/shared")) \
                else os.path.expanduser("~/Pictures")
            out = wrapped.card(s, os.path.join(pics, f"hum-wrapped-{year or 'all'}{f'-{month:02d}' if month and year else ''}.jpg"), saved)
            if shutil.which("termux-media-scan"):
                subprocess.run(["termux-media-scan", out], capture_output=True, timeout=30)
            print(f"  the card: {out}\n")
        return

    if cmd in ("login", "logout", "account", "liked", "playlists", "home"):
        return _account(cmd, arg.strip())

    if cmd == "quit":
        if control.running():
            control.quit()
            control.wait_gone()                             # so `hum quit; hum play` restarts cleanly
        return
    if cmd in ("status", "queue") and not control.running():
        print("hum is not running")
        return

    if cmd in ("like", "dislike", "unlike"):              # rate this song (or the one named) on YouTube Music
        from . import account
        if not account.signed_in():
            raise SystemExit("hum: not signed in: run  hum login")
        if arg.strip():
            a = arg.strip()                                # a link, a bare video id (mixed letters: not a word), or a search
            bare = re.fullmatch(r"[A-Za-z0-9_-]{11}", a) and not a.isalpha()
            vid = yt.vid_of(a) or (a if bare else _items(a)[0]["id"])
        else:
            vid = yt.vid_of(_client().get("path") or "") if control.running() else None
            if not vid:
                raise SystemExit("hum: nothing playing (or: hum like URL)")
        yt.rate(vid, dict(like="like", dislike="dislike", unlike="none")[cmd])
        if control.running():                              # (the widget's ♥ follows)
            try:
                mpv.Client().command("script-message", "hum-liked", vid, "like" if cmd == "like" else "none")
            except Exception:
                pass
        print({"like": "liked", "dislike": "disliked", "unlike": "rating taken back"}[cmd])
        return

    c = _client()
    if c.get(control.COMPANION) is False and config.load()["companion"]:
        control.wake_companion()                            # Termux is on screen now: Android allows the launch
    if cmd == "play" and not arg or cmd == "resume":
        c.command("set_property", "pause", False)
    elif cmd in ("play", "add", "next-up"):
        items = _items(arg)
        if cmd == "play":                                  # a fresh queue: a list as it is, one song with its radio
            mpv.play(c, items, radio=len(items) == 1)
        else:
            mpv.enqueue(c, items, dict(add="append", **{"next-up": "next"})[cmd])
        print(("playing " if cmd == "play" else "queued ") + ", ".join(i.get("title") or i["id"] for i in items[:3])
              + (f" (+{len(items) - 3})" if len(items) > 3 else ""))
    elif cmd == "radio" and arg == "likes":
        from . import account
        if not account.signed_in():
            raise SystemExit("hum: not signed in: run  hum login")
        c.command("script-message", "hum-likes-radio")    # (the daemon looks the songs up, and starts them)
        print("radio from your likes: starting")
    elif cmd == "radio":
        if arg:
            seed = _items(arg)[0]
        else:
            vid = yt.vid_of(c.get("path") or "")
            if not vid:
                raise SystemExit("hum: nothing playing to start a radio from")
            seed = dict(id=vid, **(c.get(f"{mpv.META}/{vid}") or {}))
        tracks = yt.radio(seed["id"])
        if arg:
            mpv.enqueue(c, [seed] + tracks, "replace")
        else:
            c.command("playlist-clear")                    # keep the current track, replace what follows
            mpv.enqueue(c, tracks, "append")
        c.command("set_property", "pause", False)
        print(f"radio: {seed.get('title') or seed['id']} (+{len(tracks)})")
    elif cmd == "pause":
        c.command("set_property", "pause", True)
    elif cmd == "toggle":
        c.command("cycle", "pause")
    elif cmd in ("next", "prev", "previous"):             # the player decides: a chapter, or the track
        c.command("script-message", "hum-skip", "next" if cmd == "next" else "prev",
                  *(["track"] if arg.strip() in ("track", "video") else []))
    elif cmd == "even":                                    # hum even on|off (no argument: toggle)
        word = arg.strip() or "toggle"
        if word not in ("on", "off", "toggle"):
            raise SystemExit("usage: hum even [on|off]")
        c.command("script-message", "hum-even", word)
        print("even volume: " + ({"toggle": "switched"}.get(word, word)))
    elif cmd == "sleep":                                   # hum sleep 30 | song | off (no argument: cycle)
        word = arg.strip() or "cycle"
        if word not in ("cycle", "off", "song", "track") and not word.replace(".", "", 1).isdigit():
            raise SystemExit("usage: hum sleep [MINUTES|song|off]")
        c.command("script-message", "hum-sleep", word)
        print({"off": "sleep timer off", "song": "pausing at the end of this song", "track": "pausing at the end of this song",
               "cycle": "sleep timer: next step"}.get(word, f"pausing in {word} minutes (fading out)"))
    elif cmd == "fix-audio":
        c.command("ao-reload")
        print("audio output reopened")
    elif cmd == "stop":
        c.command("stop")
    elif cmd == "seek":
        if arg[:1] in "+-" and arg:
            c.command("seek", float(arg), "relative")
        else:
            c.command("seek", float(arg or 0), "absolute")
    elif cmd in ("vol", "volume"):
        if not arg:
            print(int(c.get("volume") or 0))
        elif arg[:1] in "+-":
            c.command("add", "volume", float(arg))
        else:
            c.command("set_property", "volume", float(arg))
    elif cmd == "autoplay":
        if arg in ("song", "likes"):
            if arg == "likes":
                from . import account
                if not account.signed_in():
                    raise SystemExit("hum: not signed in: run  hum login")
            c.command("set_property", "user-data/hum/radio-from", arg)
            arg = "on"
        on = {"on": True, "off": False}.get(arg, not c.get("user-data/hum/autoplay"))
        c.command("set_property", "user-data/hum/autoplay", on)
        frm = c.get("user-data/hum/radio-from") or "song"
        print("autoplay", ("on: " + ("your likes" if frm == "likes" else "the last song's radio")) if on else "off")
    elif cmd == "download":                                # the player does it: the TUI and the widget show it too
        words = arg.split()
        if words[:1] == ["queue"]:
            c.command("script-message", "hum-download", "queue")
            print("the player is downloading everything up next (the TUI and the widget show it; run this again to stop it)")
            return
        if words[:1] not in ([], ["chapter"]) or len(words) > 2 or len(words) == 2 and not words[1].isdigit():
            raise SystemExit("usage: hum download [chapter [N] | queue]")
        i = str(int(words[1]) - 1) if len(words) == 2 else ""
        import asyncio
        raise SystemExit(asyncio.run(_download(words[0] if words else "song", i)))
    elif cmd in ("chapters", "chapter", "loop"):
        chs = chapters.parse(c.get("chapter-list"), c.get("duration"))
        cur = c.get("chapter")
        cur = cur if isinstance(cur, int) and chs else -1
        lm = chapters.mode(c.get("loop-file"), c.get("ab-loop-a"))
        if cmd == "chapters":
            if not chs:
                print("no chapters in this video")
            for i, ch in enumerate(chs):
                mark = ("⟲" if lm == "chapter" else "▶") if i == cur else " "
                print(f"{mark} {i + 1:3d}  {clock(ch['start']):>8}  {ch['title']}")
        elif cmd == "chapter":
            if not chs:
                raise SystemExit("hum: no chapters in this video")
            i = {"next": cur + 1, "prev": cur - 1, "previous": cur - 1}.get(arg)
            if i is None:
                try:
                    i = int(arg) - 1
                except ValueError:
                    raise SystemExit("usage: hum chapter N|next|prev")
            if not 0 <= i < len(chs):
                raise SystemExit(f"hum: chapters are 1-{len(chs)}")
            for cmd_ in chapters.jump(chs, i):
                c.command(*cmd_)
            print(chapters.label(chs, i))
        else:
            new = arg if arg in ("off", "chapter", "track") else chapters.next_mode(lm, cur >= 0)
            if new == "chapter" and cur < 0:
                raise SystemExit("hum: no chapters in this video")
            for cmd_ in chapters.set_mode(new, chs, cur):
                c.command(*cmd_)
            print("loop", new + (f": {chs[cur]['title']}" if new == "chapter" else ""))
    elif cmd == "status":
        status(c, a.json)
    elif cmd == "queue":
        meta = c.get(mpv.META) or {}
        for i, e in enumerate(c.get("playlist") or []):
            vid = yt.vid_of(e.get("filename", ""))
            m = meta.get(vid) or {}
            mark = "▶" if e.get("current") else " "
            print(f"{mark} {i + 1:3d}  {m.get('title') or e.get('title') or e.get('filename')}" + (f" — {m['sub']}" if m.get("sub") else ""))
    else:
        print(HELP, end="", file=sys.stderr)
        raise SystemExit(2)
