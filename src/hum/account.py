"""Your YouTube Music account: likes, library, playlists, the home feed made for you.

Signing in is a browser session's cookies (YouTube Music offers no sign-in for apps like this one: the OAuth
route ytmusicapi had is refused for Music since 2025). They are found for you where possible:
  - on a computer, in the browser you use (Firefox, Chrome, Chromium, Brave, Edge, Opera, Vivaldi, Safari),
    read the way yt-dlp reads them;
  - on the phone, by the hum app: Google's own sign-in page in the app, the cookies handed to the daemon over
    the paired connection (they never go through Termux's storage or the clipboard);
  - or pasted: request headers, a "Copy as cURL", a cookies.txt file, or the bare Cookie header.
They are kept in ~/.local/state/hum/account.json (owner only), never logged or shown, and renewed from the
same place when YouTube stops taking them. `hum logout` deletes them.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import paths

NEED = "__Secure-3PAPISID"                                 # what YouTube Music's signed-in requests are signed with
BROWSERS = ("firefox", "chrome", "chromium", "brave", "edge", "opera", "vivaldi", "safari", "whale")


class NotSignedIn(Exception):
    pass


def path():
    return paths.state("account.json")


# ---------------------------------------------------------------- cookies, from wherever they are
def cookie_string(pairs):
    """name=value; ... from (name, value) pairs, the last of each name winning; None without the one we need."""
    d = {}
    for k, v in pairs:
        if k and v is not None and re.match(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$", k):
            d[k] = v
    return "; ".join(f"{k}={v}" for k, v in d.items()) if NEED in d else None


def from_jar(jar):
    """The youtube.com cookies of a cookie jar (yt-dlp's, http.cookiejar's)."""
    mine = [c for c in jar if (c.domain or "").lstrip(".").endswith("youtube.com")]
    mine.sort(key=lambda c: (c.domain or "").startswith("."))   # (.youtube.com wins over a host-only copy)
    return cookie_string((c.name, c.value) for c in mine)


def from_text(text):
    """(cookie, authuser) from what was pasted: request headers, a cURL command, cookies.txt, or the Cookie
    header's value alone. None if no signed-in YouTube cookie is in it."""
    text = (text or "").strip()
    user = re.search(r"(?im)^\s*x-goog-authuser\s*:\s*(\d+)", text) or \
        re.search(r"(?i)x-goog-authuser:\s*(\d+)", text)
    authuser = user.group(1) if user else "0"
    if re.search(r"(?m)^#\s*(Netscape )?HTTP Cookie File", text) or re.search(r"(?m)^\S*youtube\.com\t", text):
        pairs = []
        for line in text.splitlines():
            f = line.strip().removeprefix("#HttpOnly_").split("\t")
            if len(f) >= 7 and f[0].lstrip(".").endswith("youtube.com"):
                pairs.append((f[5], f[6]))
        c = cookie_string(pairs)
        return (c, authuser) if c else None
    m = re.search(r"""(?i)(?:-H|--header)\s+(['"])cookie:\s*(.+?)\1""", text) or \
        re.search(r"""(?i)(?:-b|--cookie)\s+(['"])(.+?)\1""", text) or \
        re.search(r"(?im)^\s*cookie\s*:\s*(.+)$", text)
    raw = m.group(m.lastindex) if m else text
    c = cookie_string(tuple(p.split("=", 1)) if "=" in p else (p, None)
                      for p in (x.strip() for x in raw.replace("\n", ";").split(";")))
    return (c, authuser) if c else None


def from_browser(name=None, profile=None):
    """(cookie, browser) from the first browser here signed in to YouTube (or the one named)."""
    from yt_dlp.cookies import extract_cookies_from_browser

    class Quiet:
        def debug(self, *a, **k):
            pass
        info = warning = error = debug

        def progress_bar(self):
            return None

    tried = []
    for b in [name] if name else BROWSERS:
        try:
            c = from_jar(extract_cookies_from_browser(b, profile, logger=Quiet()))
        except Exception as e:                             # (not installed, locked, can't decrypt)
            why = str(e).splitlines()[0] if str(e) else type(e).__name__
            tried.append(f"{b}: " + ("not installed" if "could not find" in why else why[:80]))
            continue
        if c:
            return c, b
        tried.append(f"{b}: not signed in to YouTube")
    raise NotSignedIn("no browser here is signed in to YouTube (" + "; ".join(tried) + ")")


# ---------------------------------------------------------------- the account file
def load():
    try:
        with open(path()) as f:
            a = json.load(f)
        return a if isinstance(a, dict) and a.get("cookie") else None
    except (OSError, ValueError):
        return None


def save(cookie, authuser="0", source="paste", name=None, handle=None):
    a = dict(cookie=cookie, authuser=str(authuser or "0"), source=source, name=name, handle=handle, at=int(time.time()))
    tmp = path() + ".new"
    old = os.umask(0o177)                                  # owner only, from the first byte
    try:
        with open(tmp, "w") as f:
            json.dump(a, f)
    finally:
        os.umask(old)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path())
    _client.clear()
    return a


def logout():
    try:
        os.remove(path())
        gone = True
    except FileNotFoundError:
        gone = False
    _client.clear()
    return gone


def signed_in():
    return load() is not None


def headers(cookie, authuser="0"):
    from ytmusicapi.helpers import initialize_headers
    h = dict(initialize_headers())
    h.update({"cookie": cookie, "x-goog-authuser": str(authuser), "x-origin": "https://music.youtube.com",
              "authorization": "SAPISIDHASH 0_0"})        # (ytmusicapi signs each request itself, from the cookie)
    return h


def who(cookie, authuser="0"):
    """(name, handle) of the account these cookies are signed in to; NotSignedIn if they aren't."""
    from ytmusicapi import YTMusic
    try:
        info = YTMusic(auth=headers(cookie, authuser)).get_account_info()
    except Exception as e:
        raise NotSignedIn(f"YouTube Music didn't take these cookies ({type(e).__name__})") from None
    name = (info or {}).get("accountName")
    if not name:
        raise NotSignedIn("YouTube Music didn't take these cookies (no account)")
    return name, info.get("channelHandle")


def sign_in(cookie, authuser="0", source="paste"):
    """Check the cookies with YouTube Music, then keep them. The saved account (name shown, never the cookie)."""
    name, handle = who(cookie, authuser)
    return save(cookie, authuser, source, name, handle)


# ---------------------------------------------------------------- using it
_client = {}


def client():
    """YTMusic signed in as you (the same one while account.json doesn't change)."""
    a = load()
    if not a:
        raise NotSignedIn("not signed in: run  hum login")
    stamp = os.stat(path()).st_mtime_ns
    if _client.get("stamp") != stamp:
        from ytmusicapi import YTMusic
        _client.update(stamp=stamp, ytm=YTMusic(auth=headers(a["cookie"], a.get("authuser", "0"))))
    return _client["ytm"]


def renew(wait=40):
    """YouTube stopped taking the cookies: fetch them again from where they came from, without asking.
    True if there are new ones that work."""
    a = load() or {}
    src = a.get("source") or ""
    if src.startswith("browser:"):
        try:
            c, b = from_browser(src.split(":", 1)[1])
            sign_in(c, a.get("authuser", "0"), f"browser:{b}")
            return True
        except Exception:
            return False
    if src == "app":                                       # the hum app looks again, in the background (its service:
        from . import control                              # Android lets no screen open from there)
        before = a.get("at")
        if control.running():
            from . import mpv
            try:
                mpv.Client(paths.socket()).command("script-message", "hum-renew-login")
            except Exception:
                return False
        elif not control.wake_companion(extra=("--es", "login", "renew")):
            return False
        end = time.time() + wait
        while time.time() < end:
            time.sleep(1)
            if (load() or {}).get("at") != before:
                return True
    return False


def stale(e):
    """Does this error look like YouTube no longer taking the cookies?"""
    s = f"{type(e).__name__} {e}".lower()
    return any(w in s for w in ("401", "403", "unauthenticated", "sign in", "signed in", "login", "logged"))


def call(fn):
    """fn(signed-in YTMusic), renewing the cookies once if YouTube refused them."""
    try:
        return fn(client())
    except NotSignedIn:
        raise
    except Exception as e:
        if not stale(e) or not renew():
            raise
        return fn(client())
