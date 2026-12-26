"""YouTube and YouTube Music lookups (ported from pi-eq's ytworker).

Every list item is a plain dict:
  {type: video|playlist|album|artist|channel, id, title, sub, artists: [{name, id}], album,
   channel_id, duration (s), thumb, views}
A view (search results, an album, an artist page...) is {title, sub, sections: [{title, items}], playable: [ids]}.
All functions block: callers run them in a worker thread.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse

from . import paths

VID = re.compile(r"^[A-Za-z0-9_-]{11}$")
UA = {"User-Agent": "hum (terminal music player)"}

_ytm = None


def ytm():
    global _ytm
    if _ytm is None:
        from ytmusicapi import YTMusic
        _ytm = YTMusic()
    return _ytm


_JS = (("node", "node"), ("deno", "deno"), ("bun", "bun"), ("quickjs", "qjs"))   # fastest first (node: JIT)


def _js_ok(name, out):
    """Does yt-dlp support this engine's version (`--version` output)? From yt-dlp's EJS page: node 22+, deno 2.3+,
    bun 1.2.11 to 1.3.14, QuickJS-ng 0.12+ / QuickJS 2025-04-26+ (older ones take minutes). None: can't tell."""
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", out) if name == "quickjs" and "ng" not in out.lower() else None
    v = tuple(int(x) for x in (m.groups() if m else re.findall(r"\d+", out)[:3]))
    if not v:
        return None
    return dict(node=v >= (22,), deno=v >= (2, 3), bun=(1, 2, 11) <= v <= (1, 3, 14),
                quickjs=v >= ((2025, 4, 26) if m else (0, 12)))[name]


_js_pick = {}


def js_runtime():
    """The JavaScript engine yt-dlp solves YouTube's challenges with: config js_runtime, else the first one
    installed in a version yt-dlp supports. (quickjs-ng is ~1 MB against node's ~170 MB, but costs ~4 s and ~3 s
    of CPU more per song.) Looked up once per process."""
    from . import config
    want = config.load().get("js_runtime") or ""
    return want if want in dict(_JS) else _js_auto()


def _js_auto():
    import subprocess
    if "auto" not in _js_pick:
        found, doubtful = [], []
        for name, exe in _JS:
            path = _js_exe(exe)
            if not path:
                continue
            try:
                out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10).stdout
            except (OSError, subprocess.TimeoutExpired):
                out = ""
            ok = _js_ok(name, out)
            (found if ok else doubtful if ok is None else []).append(name)
        _js_pick["auto"] = (found or doubtful or ["node"])[0]
        _js_pick["supported"] = bool(found)
    return _js_pick["auto"]


def _js_exe(exe):
    """Where an engine is: hum's own environment first (the installer puts deno there when the system has no
    engine yt-dlp supports; yt-dlp looks there first too), then PATH."""
    import shutil
    import sysconfig
    own = os.path.join(sysconfig.get_path("scripts"), exe)
    return own if os.access(own, os.X_OK) and not os.path.isdir(own) else shutil.which(exe)


def js_supported():
    """Is an engine installed in a version yt-dlp supports? (Else most songs fail with 403: their stream
    links need a solved challenge.) For the installer."""
    _js_auto()
    return _js_pick.get("supported", False)


def ydl(url, end=None, flat=True):
    import yt_dlp
    opts = dict(quiet=True, no_warnings=True, skip_download=True, js_runtimes={js_runtime(): {}})
    if flat:
        opts["extract_flat"] = "in_playlist"
    if end:
        opts["playlistend"] = end
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(url, download=False)


def watch_url(vid):
    return f"https://www.youtube.com/watch?v={vid}"


def vid_of(url):
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else None


def vthumb(vid):
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def pick_thumb(ts, min_w=120):
    """A thumbnail at least min_w wide; googleusercontent art is resized server-side to a crisp 544 px square."""
    ts = [t for t in (ts or []) if t.get("url")]
    if not ts:
        return None
    ts.sort(key=lambda t: t.get("width") or 0)
    url = next((t["url"] for t in ts if (t.get("width") or 0) >= min_w), ts[-1]["url"])
    return re.sub(r"=w\d+-h\d+", "=w544-h544", url)


def secs(x):
    if isinstance(x, (int, float)):
        return int(x)
    if isinstance(x, str) and re.fullmatch(r"\d+(:\d+){1,2}", x):
        s = 0
        for part in x.split(":"):
            s = s * 60 + int(part)
        return s
    return None


# ---------------------------------------------------------------- normalisers
def from_ydl(e):
    url, key = e.get("url") or "", e.get("ie_key") or ""
    if key == "YoutubeTab" or "list=" in url:
        pid = e.get("id") or (urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("list") or [None])[0]
        if (e.get("id") or "").startswith("UC"):
            return dict(type="channel", id=e["id"], title=e.get("title") or e.get("channel"), sub="channel")
        return dict(type="playlist", id=pid, title=e.get("title"), sub=e.get("uploader") or e.get("channel") or "playlist",
                    channel_id=e.get("channel_id"), thumb=pick_thumb(e.get("thumbnails")))
    vid = e.get("id")
    if not vid or not VID.match(vid):
        return None
    return dict(type="video", id=vid, title=e.get("title"), sub=e.get("channel") or e.get("uploader") or "",
                channel_id=e.get("channel_id"), duration=secs(e.get("duration")), thumb=vthumb(vid), views=e.get("view_count"))


def artists_of(x):
    return [dict(name=a.get("name"), id=a.get("id")) for a in (x.get("artists") or []) if a.get("name")]


def from_song(s, album=None, thumb=None):
    vid = s.get("videoId")
    if not vid:
        return None
    arts = artists_of(s)
    alb = s.get("album")
    return dict(type="video", id=vid, title=s.get("title"), sub=", ".join(a["name"] for a in arts), artists=arts,
                album=alb.get("name") if isinstance(alb, dict) else (album or alb),
                duration=s.get("duration_seconds") or secs(s.get("duration")) or secs(s.get("length")),
                thumb=thumb or pick_thumb(s.get("thumbnails")) or vthumb(vid))


def from_album(a):
    arts = artists_of(a)
    return dict(type="album", id=a.get("browseId"), title=a.get("title"),
                sub=" · ".join(filter(None, [", ".join(x["name"] for x in arts), a.get("type"), a.get("year")])),
                artists=arts, thumb=pick_thumb(a.get("thumbnails")))


def from_artist(a):
    return dict(type="artist", id=a.get("browseId"), title=a.get("artist") or a.get("title"), sub="artist",
                thumb=pick_thumb(a.get("thumbnails")))


def from_playlist(p):
    return dict(type="playlist", id=p.get("browseId", "").removeprefix("VL") or p.get("playlistId"), title=p.get("title"),
                sub=" · ".join(filter(None, [p.get("author") if isinstance(p.get("author"), str) else
                                             ", ".join(a.get("name", "") for a in p.get("author") or []) if isinstance(p.get("author"), list) else None,
                                             p.get("itemCount") and f"{p['itemCount']} songs"])) or "playlist",
                thumb=pick_thumb(p.get("thumbnails")))


def clean(items):
    return [i for i in items if i and i.get("id")]


def view(title, sub="", sections=(), **kw):
    sections = [s for s in sections if s["items"]]
    playable = kw.pop("playable", None)
    if playable is None:
        playable = [i["id"] for s in sections for i in s["items"] if i["type"] == "video"]
    return dict(title=title, sub=sub, sections=sections, playable=playable, **kw)


# ---------------------------------------------------------------- browsing
def search(q, scope="music"):
    if scope == "music":
        m = ytm()
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(4) as ex:
            songs = ex.submit(m.search, q, filter="songs", limit=20)
            artists = ex.submit(m.search, q, filter="artists", limit=5)
            albums = ex.submit(m.search, q, filter="albums", limit=8)
            pls = ex.submit(m.search, q, filter="community_playlists", limit=6)
            secs_ = [dict(title="songs", items=clean(from_song(s) for s in songs.result()[:20])),
                     dict(title="artists", items=clean(from_artist(a) for a in artists.result()[:5])),
                     dict(title="albums", items=clean(from_album(a) for a in albums.result()[:8])),
                     dict(title="playlists", items=clean(from_playlist(p) for p in pls.result()[:6]))]
        if secs_[1]["items"] and _norm(secs_[1]["items"][0]["title"]) == _norm(q):
            secs_.insert(0, dict(title="artist", items=[secs_[1]["items"].pop(0)]))   # the query names an artist: it goes on top
        songs = next(s for s in secs_ if s["title"] == "songs")
        return view(f"“{q}”", "YouTube Music", secs_, playable=[i["id"] for i in songs["items"]])
    info = ydl("ytsearch25:" + q)
    return view(f"“{q}”", "YouTube", [dict(title="videos", items=clean(from_ydl(e) for e in info.get("entries") or []))])


def suggest(q):
    try:
        return [x for x in ytm().get_search_suggestions(q[:100]) if isinstance(x, str)][:8]
    except Exception:
        return []


def channel(id, tab="videos"):
    base = id if id.startswith("http") else (f"https://www.youtube.com/{id}" if id.startswith("@") else f"https://www.youtube.com/channel/{id}")
    try:
        info = ydl(f"{base.rstrip('/')}/{tab}", end=60)
    except Exception as e:
        if tab == "videos" and "does not have a" in str(e) and id.startswith("UC"):
            return artist(id, fallback=False)
        raise
    name = info.get("channel") or info.get("uploader") or re.sub(r"\s*-\s*(Videos|Playlists)$", "", info.get("title") or "")
    return view(name, "channel · newest first", [dict(title="uploads", items=clean(from_ydl(e) for e in info.get("entries") or []))],
                channel_id=info.get("channel_id"))


# ---------------------------------------------------------------- your account (account.py: signing in)
def from_any(x):
    """A home-feed or library entry, whatever it is: song, album, playlist, artist."""
    if x.get("videoId"):
        return from_song(x)
    bid = x.get("browseId") or ""
    if bid.startswith("MPRE") or x.get("type") in ("Album", "Single", "EP"):
        return from_album(x)
    if bid.startswith("UC") and not x.get("playlistId"):
        return from_artist(x)
    if x.get("playlistId") or bid.startswith("VL"):
        p = from_playlist(x)
        if p.get("id") == x.get("playlistId") or not p.get("id"):
            p["id"] = x.get("playlistId") or p.get("id")
        return p
    return None


def my_home():
    """Your YouTube Music: liked songs and your playlists, then the home feed made for you."""
    from . import account

    def go(m):
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(2) as ex:
            pls = ex.submit(m.get_library_playlists, 50)
            home = ex.submit(m.get_home, 8)
            mine = [i for i in clean(from_playlist(p) for p in pls.result()) if i["id"] not in ("LM", "SE")]
            feed = [dict(title=(s.get("title") or "").lower(), items=clean(from_any(x) for x in s.get("contents") or [] if x))
                    for s in home.result()]
        liked = dict(type="playlist", id="LM", title="Liked songs", sub="your likes", thumb=None)
        return [dict(title="your library", items=[liked] + mine), *feed]

    a = account.load() or {}
    return view(a.get("name") or "you", "YouTube Music, signed in", account.call(go), playable=[])


def liked(limit=1000):
    from . import account
    p = account.call(lambda m: m.get_liked_songs(limit))
    items = clean(from_song(t) for t in p.get("tracks") or [])
    return view("Liked songs", f"{len(items)} songs", [dict(title="", items=items)], kind="playlist")


def my_playlist(id):
    from . import account
    if id == "LM":
        return liked()
    p = account.call(lambda m: m.get_playlist(id, limit=None))
    items = clean(from_song(t) for t in p.get("tracks") or [])
    return view(p.get("title") or "playlist", " · ".join(filter(None, [(p.get("author") or {}).get("name") if isinstance(p.get("author"), dict) else None,
                                                                      f"{len(items)} songs"])), [dict(title="", items=items)], kind="playlist")


def rate(vid, how):
    """how: like, dislike or none (take a like or a dislike back)."""
    from . import account
    from ytmusicapi.models.content.enums import LikeStatus
    st = dict(like=LikeStatus.LIKE, dislike=LikeStatus.DISLIKE, none=LikeStatus.INDIFFERENT)[how]
    account.call(lambda m: m.rate_song(vid, st))


def add_history(vid):
    """Tell YouTube Music this song was played, as its own app does (it then counts for your history, Listen again
    and recommendations)."""
    from . import account
    r = account.call(lambda m: m.add_history_item(m.get_song(vid)))
    if getattr(r, "status_code", 204) >= 300:
        raise RuntimeError(f"YouTube Music said {r.status_code}")


def playlist(id):
    from . import account
    if id == "LM" or account.signed_in():                 # (yours, private ones too, and your likes: signed in)
        try:
            return my_playlist(id)
        except Exception:
            if id == "LM":
                raise
    info = ydl(f"https://www.youtube.com/playlist?list={id}", end=300)
    items = clean(from_ydl(e) for e in info.get("entries") or [])
    return view(info.get("title") or "playlist", " · ".join(filter(None, [info.get("uploader") or info.get("channel"), f"{len(items)} videos"])),
                [dict(title="", items=items)])


def album(id):
    a = ytm().get_album(id)
    items = clean(from_song(t, album=a.get("title"), thumb=pick_thumb(a.get("thumbnails"), 300)) for t in a.get("tracks") or [])
    arts = artists_of(a)
    return view(a.get("title"), " · ".join(filter(None, [", ".join(x["name"] for x in arts), a.get("type"), a.get("year"), f"{len(items)} tracks"])),
                [dict(title="", items=items)], thumb=pick_thumb(a.get("thumbnails"), 300))


def artist(id, fallback=True):
    try:
        a = ytm().get_artist(id)
    except Exception:
        if not fallback:
            raise
        return channel(id)
    secs_ = [dict(title="top songs", items=clean(from_song(s) for s in ((a.get("songs") or {}).get("results") or [])))]
    for key in ("albums", "singles"):
        secs_.append(dict(title=key, items=clean(from_album(x) for x in ((a.get(key) or {}).get("results") or []))))
    secs_.append(dict(title="videos", items=clean(from_song(v) for v in ((a.get("videos") or {}).get("results") or []))))
    secs_.append(dict(title="related artists", items=clean(from_artist(x) for x in ((a.get("related") or {}).get("results") or []))))
    return view(a.get("name"), "artist", secs_, playable=[s["id"] for s in secs_[0]["items"]], channel_id=a.get("channelId") or id)


def oembed(vid):
    u = "https://www.youtube.com/oembed?" + urllib.parse.urlencode(dict(url=watch_url(vid), format="json"))
    from urllib.request import Request, urlopen   # (here, not on top: the CLI starts faster)
    with urlopen(Request(u, headers=UA), timeout=8) as r:
        j = json.load(r)
    return dict(type="video", id=vid, title=j.get("title"), sub=re.sub(r"\s*-\s*Topic$", "", j.get("author_name") or ""), thumb=vthumb(vid))


def is_link(s):
    return bool(re.match(r"(https?://)?([\w-]+\.)*(youtube\.com|youtu\.be)/", s.strip()))


def resolve(url):
    """A pasted link -> ("view", view) for lists, or ("video", item)."""
    u = url.strip()
    if not re.match(r"https?://", u):
        u = "https://" + u
    p = urllib.parse.urlparse(u)
    qs = urllib.parse.parse_qs(p.query)
    host, path = p.netloc.lower(), p.path
    if "list" in qs and not qs["list"][0].startswith("RD") and "v" not in qs:
        return "view", playlist(qs["list"][0])
    m = re.match(r"/browse/(MPREb_[\w-]+)", path)
    if m:
        return "view", album(m.group(1))
    m = re.match(r"/channel/(UC[\w-]{22})", path)
    if m:
        return "view", artist(m.group(1)) if "music." in host else channel(m.group(1))
    m = re.match(r"/(@[\w.-]+)", path)
    if m:
        return "view", channel(m.group(1))
    vid = vid_of(u)
    if vid:
        return "video", oembed(vid)
    raise ValueError("not a YouTube video, playlist, album or channel link")


def radio(id, limit=25):
    """A song's YouTube Music radio: similar tracks, as YouTube Music queues them."""
    w = ytm().get_watch_playlist(videoId=id, radio=True, limit=limit)
    items = clean(from_song(t, thumb=vthumb(t["videoId"])) for t in (w.get("tracks") or []) if t.get("videoId") and t["videoId"] != id)
    return list({i["id"]: i for i in items}.values())[:limit]


def likes_mix(liked, n=10, avoid=(), radio_of=None, seeds=2, rnd=None):
    """Radio from your likes: a few of your liked songs, between songs like them (the radios of a couple of liked
    songs picked at random). None of `avoid` (what is queued, or played lately)."""
    import random
    rnd = rnd or random
    radio_of = radio_of or radio
    avoid = set(avoid)
    pool = [i for i in liked if i["id"] not in avoid]
    if not pool:
        return []
    rnd.shuffle(pool)
    similar = []
    for seed in pool[:seeds]:
        try:
            similar += radio_of(seed["id"])
        except Exception:
            continue
    rnd.shuffle(similar)
    own = pool[seeds:]                                     # (the seeds themselves are not queued: their radio is)
    out, seen = [], set(avoid)
    while len(out) < n and (own or similar):
        take = own if own and (len(out) % 3 == 0 or not similar) else similar   # one liked song in three
        it = take.pop(0)
        if it["id"] not in seen:
            seen.add(it["id"])
            out.append(it)
    return out


def library():
    """Your YouTube Music library: liked songs and playlists, saved albums, the artists you follow."""
    from . import account

    def go(m):
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            pls, als, ars = (ex.submit(m.get_library_playlists, 100), ex.submit(m.get_library_albums, 100),
                             ex.submit(m.get_library_subscriptions, 200))
            mine = [i for i in clean(from_playlist(p) for p in pls.result()) if i["id"] not in ("LM", "SE")]
            albums = clean(from_any(a) for a in als.result())
            artists = clean(from_any(a) for a in ars.result())
        liked = dict(type="playlist", id="LM", title="Liked songs", sub="your likes", thumb=None)
        radio = dict(type="likes-radio", id="likes-radio", title="Radio from your likes",
                     sub="your liked songs, and songs like them", thumb=None)
        return [dict(title="playlists", items=[radio, liked] + mine), dict(title="albums", items=albums),
                dict(title="artists", items=artists)]

    return account.call(go)


def info(vid):
    """Track metadata for a bare video id (title, artists, length) from YouTube Music's watch playlist."""
    try:
        t = (ytm().get_watch_playlist(videoId=vid, limit=1).get("tracks") or [{}])[0]
        it = from_song(t, thumb=vthumb(vid))
        if it:
            return it
    except Exception:
        pass
    return oembed(vid)


# ---------------------------------------------------------------- per-video extras (chapters, most replayed)
def media(vid):
    """{chapters: [{start, end, title}], heatmap: [0..1], duration} via yt-dlp metadata; cached on disk."""
    f = paths.cache("media", f"{vid}.json")
    if os.path.exists(f):
        try:
            with open(f) as fh:
                return json.load(fh)
        except Exception:
            pass
    j = ydl(watch_url(vid), flat=False)
    out = dict(duration=j.get("duration"),
               chapters=[dict(start=round(float(c["start_time"]), 2), end=round(float(c["end_time"]), 2), title=str(c.get("title") or ""))
                         for c in (j.get("chapters") or []) if c.get("end_time") is not None],
               heatmap=[round(float(h.get("value", 0)), 3) for h in (j.get("heatmap") or [])])
    paths.write_json(f, out)
    return out


def sponsor_segments(vid, categories=("music_offtopic",)):
    """SponsorBlock segments to skip, looked up by a 4-char hash prefix (the video id itself is never sent)."""
    pre = hashlib.sha256(vid.encode()).hexdigest()[:4]
    u = f"https://sponsor.ajay.app/api/skipSegments/{pre}?" + urllib.parse.urlencode(dict(categories=json.dumps(list(categories))))
    try:
        from urllib.request import Request, urlopen   # (here, not on top: the CLI starts faster)
        with urlopen(Request(u, headers=UA), timeout=8) as r:
            data = json.load(r)
    except Exception:
        return []
    for v in data:
        if v.get("videoID") == vid:
            return [dict(start=s["segment"][0], end=s["segment"][1], category=s.get("category")) for s in v.get("segments") or []
                    if s.get("actionType", "skip") == "skip"]
    return []


# ---------------------------------------------------------------- lyrics
def lrc_lines(text):
    out = []
    for ln in (text or "").splitlines():
        stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", ln)
        words = re.sub(r"\[[^\]]*\]", "", ln).strip()
        for mm, ss in stamps:
            out.append([int((int(mm) * 60 + float(ss)) * 1000), words or "♪"])
    return sorted(out)


def _norm(s):
    s = re.sub(r"(?:^|\s|[\(\[])\s*(?:feat\.?|ft\.?|featuring)\s.*$", "", (s or "").lower())
    s = re.sub(r"\s*-\s*topic$|vevo$|\bofficial\b", "", s)
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def _no_brackets(s):
    return _norm(re.sub(r"[\(\[][^)\]]*[\)\]]", "", s or ""))


def lrclib(title, artist, duration=None):
    """LRCLIB synced lyrics; a hit only counts if it is the same song (title, artist or length must agree)."""
    def get(path, **q):
        from urllib.request import Request, urlopen   # (here, not on top: the CLI starts faster)
        req = Request(f"https://lrclib.net/api/{path}?" + urllib.parse.urlencode({k: v for k, v in q.items() if v}), headers=UA)
        with urlopen(req, timeout=10) as r:
            return json.load(r)

    want_t, want_t0, want_a = _norm(title), _no_brackets(title), _norm(artist)

    def close(h):
        return bool(duration and h.get("duration")) and abs(h["duration"] - duration) <= 3

    def same(h):
        t, a = _norm(h.get("trackName")), _norm(h.get("artistName"))
        title_ok = t == want_t or (_no_brackets(h.get("trackName")) == want_t0 and close(h))
        artist_ok = not want_a or (a and (want_a in a or a in want_a)) or close(h)
        return bool(t) and title_ok and artist_ok

    hits = []
    if title and artist and duration:
        try:
            hits.append(get("get", track_name=title, artist_name=artist, duration=int(duration)))
        except Exception:
            pass
    for q in ([dict(track_name=title, artist_name=artist)] if artist else []) + [dict(q=title)]:
        if any(map(same, hits)):
            break
        try:
            hits += get("search", **q)
        except Exception:
            pass
    hits = [h for h in hits if isinstance(h, dict) and same(h)]
    if duration:
        hits.sort(key=lambda h: abs((h.get("duration") or 0) - duration))
    synced = next((h for h in hits if h.get("syncedLyrics")), None)
    if synced:
        return dict(synced=lrc_lines(synced["syncedLyrics"]), plain=synced.get("plainLyrics"), source="LRCLIB")
    plain = next((h for h in hits if h.get("plainLyrics")), None)
    if plain:
        return dict(synced=None, plain=plain["plainLyrics"], source="LRCLIB")
    if any(h.get("instrumental") for h in hits):
        return dict(synced=None, plain=None, source="LRCLIB · instrumental", instrumental=True)
    return None


def clean_title(t):
    t = re.sub(r"\s*[\(\[][^)\]]*(official|video|audio|lyric|visuali[sz]er|hd|4k|remaster)[^)\]]*[\)\]]", "", t or "", flags=re.I)
    return t.strip()


def lyrics(id=None, title=None, artist=None, duration=None):
    """Timed lyrics: YouTube Music's own first, then LRCLIB, then plain text. synced = [[ms, line], ...]."""
    f = paths.cache("lyrics", f"{id}.json") if id else None
    if f and os.path.exists(f):
        try:
            with open(f) as fh:
                return json.load(fh)
        except Exception:
            pass
    plain, source = None, None
    out = None
    if id:
        try:
            m = ytm()
            w = m.get_watch_playlist(videoId=id, limit=1)
            tr = (w.get("tracks") or [{}])[0]
            title = tr.get("title") or title
            artist = ", ".join(a["name"] for a in tr.get("artists") or []) or artist
            duration = secs(tr.get("length")) or duration
            if w.get("lyrics"):
                r = m.get_lyrics(w["lyrics"], timestamps=True) or {}
                src = re.sub(r"^Source:\s*", "", r.get("source") or "YouTube Music")
                if r.get("hasTimestamps") and isinstance(r.get("lyrics"), list):
                    lines = [[int(getattr(x, "start_time", 0) or 0), (getattr(x, "text", "") or "").strip() or "♪"] for x in r["lyrics"]]
                    out = dict(synced=lines, plain=None, source=f"YouTube Music · {src}")
                elif isinstance(r.get("lyrics"), str):
                    plain, source = r["lyrics"], f"YouTube Music · {src}"
        except Exception:
            pass
    if out is None and title:
        artist1 = re.split(r"\s*(?:,|&| and | x | feat\.?| ft\.?)\s*", artist or "", maxsplit=1, flags=re.I)[0].strip()
        hit = lrclib(clean_title(title), artist1, duration)
        if hit and (hit.get("synced") or not plain or hit.get("instrumental") and not plain):
            out = hit
    if out is None:
        out = dict(synced=None, plain=plain, source=source)
    if f and (out.get("synced") or out.get("plain") or out.get("instrumental")):
        paths.write_json(f, out)
    return out
