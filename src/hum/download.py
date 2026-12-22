"""Save the song, or one chapter of it: audio only, YouTube's best stream as it is (no re-encoding), with the
cover, the track info and the lyrics (synced when there are some) inside the file. "Channel - Name.opus".

YouTube throttles one long request, which is how ffmpeg would cut a chapter straight from the stream
(minutes for a few MB). So the whole audio comes down first with yt-dlp's chunked downloader (a 70 MB
album in ~30 s) and stays in the cache: the chapter is then cut locally in a blink, and the next chapter
of the same mix costs nothing.
"""
import base64
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile

from . import art, paths, yt

KEEP = 3                     # full-audio sources kept in the cache (newest first)
EXT = {"opus": ".opus", "mp4a": ".m4a", "aac": ".m4a", "vorbis": ".ogg", "mp3": ".mp3", "flac": ".flac"}


def target_dir(cfg=None):
    d = (cfg or {}).get("download_dir") or ""
    if d:
        return os.path.expanduser(d)
    phone = os.path.expanduser("~/storage/shared")
    if os.path.isdir(phone):                       # Termux with storage set up: the phone's Music folder
        return os.path.join(phone, "Music", "hum")
    music = os.environ.get("XDG_MUSIC_DIR") or os.path.expanduser("~/Music")
    return os.path.join(music, "hum")


def safe(name):
    """A file name every filesystem (and Android's) accepts."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name or "").strip(" .")
    name = re.sub(r"\s+", " ", name)
    return name[:150].rstrip(" .") or "untitled"


def channel_name(channel):
    return re.sub(r"\s+-\s+Topic$", "", channel or "").strip()      # "Artist - Topic" channels


def file_name(channel, name):
    channel = channel_name(channel)
    return safe(f"{channel} - {name}" if channel else name)


def split_song(name):
    """A mix's "Song - Artist" chapter -> (song, artist); anything else -> (name, None)."""
    m = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", name or "")
    return (m.group(1).strip(), m.group(2).strip()) if m else (name, None)


class Cancelled(Exception):
    """The download was called off (a second tap on its ⤓)."""


def source(vid, progress=None, cancel=None, fmt="best"):
    """(path, info): the video's whole audio in the cache, downloaded once. progress(0..100).
    fmt "m4a": YouTube's AAC stream when it has one (no re-encoding to make an .m4a), else the best."""
    info_f = paths.cache("downloads", f"{vid}.json")
    try:
        with open(info_f) as fh:
            info = json.load(fh)
        f = paths.cache("downloads", info["file"])
        if os.path.exists(f) and (fmt != "m4a" or f.endswith(".m4a") or info.get("no_m4a")):
            os.utime(f)
            return f, info
    except (OSError, ValueError, KeyError):
        pass
    import yt_dlp

    def hook(d):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progress(min(99.0, 100.0 * d.get("downloaded_bytes", 0) / total))

    opts = dict(quiet=True, no_warnings=True, noprogress=True, js_runtimes={yt.js_runtime(): {}},
                format="bestaudio[ext=m4a]/bestaudio/best" if fmt == "m4a" else "bestaudio/best", outtmpl=paths.cache("downloads", f"{vid}.%(ext)s"),
                http_chunk_size=10 << 20, retries=5, progress_hooks=[hook])
    with yt_dlp.YoutubeDL(opts) as y:
        try:
            info = y.extract_info(yt.watch_url(vid), download=True)
        except Exception as e:                     # yt-dlp wraps what a hook raises
            if cancel is not None and cancel.is_set():
                for f in glob.glob(paths.cache("downloads", f"{vid}.*")):   # what it fetched so far: up to 160 MB
                    if f.endswith((".part", ".ytdl")) or ".part-" in f:
                        os.remove(f)
                raise Cancelled() from e
            raise
        path = y.prepare_filename(info)
    keep = {k: info.get(k) for k in ("title", "channel", "uploader", "artist", "creator", "track", "album",
                                     "release_year", "upload_date", "acodec", "abr", "duration")}
    keep["file"] = os.path.basename(path)          # the one this info describes
    keep["no_m4a"] = fmt == "m4a" and not path.endswith(".m4a")   # (asked, and YouTube has none: don't ask again)
    keep["chapters"] = [dict(start=c.get("start_time") or 0, end=c.get("end_time") or 0, title=c.get("title") or "")
                        for c in info.get("chapters") or []]
    paths.write_json(info_f, keep)
    prune()
    return path, keep


def prune():
    files = [f for f in glob.glob(paths.cache("downloads", "*")) if not f.endswith((".part", ".ytdl", ".json"))]
    files.sort(key=os.path.getmtime, reverse=True)
    for f in files[KEEP:]:
        for g in (f, os.path.splitext(f)[0] + ".json"):
            try:
                os.remove(g)
            except OSError:
                pass


def square_cover(vid, thumb):
    """The cover, centre-cropped square (video thumbs are 16:9), as JPEG bytes."""
    f = art.fetch(vid, thumb)
    if not f:
        return None
    import io
    from PIL import Image
    im = Image.open(f).convert("RGB")
    w, h = im.size
    s = min(w, h)
    buf = io.BytesIO()
    im.crop(((w - s) // 2, (h - s) // 2, (w + s) // 2, (h + s) // 2)).save(buf, "JPEG", quality=92)
    return buf.getvalue()


def lrc(lyr):
    """Lyrics as text for the file: LRC ([mm:ss.xx] line) when synced, else plain; None when there are none."""
    if not lyr:
        return None
    if lyr.get("synced"):
        return "\n".join(f"[{ms // 60000:02d}:{ms // 1000 % 60:02d}.{ms // 10 % 100:02d}]{line}" for ms, line in lyr["synced"])
    return lyr.get("plain") or None


def tag(path, tags, cover=None, lyrics=None):
    """Write the tags, the cover and the lyrics with mutagen (ffmpeg can't put a cover in an Ogg Opus file)."""
    import mutagen
    ext = os.path.splitext(path)[1]
    if ext == ".m4a":
        from mutagen.mp4 import MP4, MP4Cover
        f = MP4(path)
        keys = dict(title="\xa9nam", artist="\xa9ART", album="\xa9alb", albumartist="aART", date="\xa9day", comment="\xa9cmt")
        for k, v in tags.items():
            if k == "tracknumber":
                n, _, of = v.partition("/")
                f["trkn"] = [(int(n), int(of or 0))]
            elif k in keys:
                f[keys[k]] = [v]
        if cover:
            f["covr"] = [MP4Cover(cover, MP4Cover.FORMAT_JPEG)]
        if lyrics:
            f["\xa9lyr"] = [lyrics]
        f.save()
        return
    f = mutagen.File(path)                         # Ogg Opus / Vorbis, FLAC: Vorbis comments
    if f is None:
        return
    if f.tags is None:
        f.add_tags()
    for k, v in tags.items():
        f[k] = [v]
    if lyrics:
        f["lyrics"] = [lyrics]
    if cover:
        from mutagen.flac import Picture
        p = Picture()
        p.type, p.mime, p.desc, p.data = 3, "image/jpeg", "cover", cover
        if hasattr(f, "add_picture"):
            f.add_picture(p)
        else:
            f["metadata_block_picture"] = [base64.b64encode(p.write()).decode()]
    f.save()


def save(vid, meta, chapter=None, cfg=None, progress=None, cancel=None):
    """Download the song (chapter None) or a chapter ({start, end, title, i, n}); returns the saved path.
    meta: hum's track metadata (title, sub = the channel or artist, album, thumb, chapters: kept in a saved song).
    progress(stage, pct); cancel: a threading.Event that stops it (raises Cancelled) until the file is written."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("downloads need ffmpeg (pkg install ffmpeg, or your distro's ffmpeg)")
    idx = index(cfg)
    k = key(vid, chapter)
    dest_dir = target_dir(cfg)
    if idx.get(k) and os.path.exists(os.path.join(dest_dir, idx[k])):   # already there: no download at all
        return os.path.join(dest_dir, idx[k])
    say = progress or (lambda *_: None)
    if cancel is not None and cancel.is_set():   # called off while it waited its turn
        raise Cancelled()
    say("fetching", 0)
    fmt = (cfg or {}).get("audio_format", "m4a")
    src, info = source(vid, lambda p: say("fetching", p), cancel, fmt)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    say("saving", 100)
    channel = meta.get("sub") or info.get("channel") or info.get("uploader") or ""
    video = meta.get("title") or info.get("title") or vid
    name = chapter["title"] if chapter else video
    ext = EXT.get((info.get("acodec") or "").split(".")[0], os.path.splitext(src)[1] if not src.endswith(".webm") else ".opus")
    encode = fmt == "m4a" and ext != ".m4a"        # (rare: no AAC stream on YouTube) made into AAC here
    if encode:
        ext = ".m4a"
    os.makedirs(dest_dir, exist_ok=True)
    base, n = file_name(channel, name), 1
    taken = {f for kk, f in idx.items() if kk != k}   # its own old entry (a deleted file) is no clash
    dest = os.path.join(dest_dir, base + ext)
    while os.path.exists(dest) or os.path.basename(dest) in taken:   # another chapter or song by that name
        n += 1
        dest = os.path.join(dest_dir, f"{base} ({n}){ext}")

    # the track info: a mix's "Song - Artist" chapter is that song by that artist, on the mix as an album
    year = str(info.get("release_year") or (info.get("upload_date") or "")[:4] or "")
    if chapter:
        song, by = split_song(name)
        tags = dict(title=song, artist=by or channel_name(channel), album=video, albumartist=channel_name(channel),
                    tracknumber=f"{chapter['i'] + 1}/{chapter['n']}")
        url = f"{yt.watch_url(vid)}&t={int(chapter['start'])}"
        look = (song, by or channel_name(channel), chapter["end"] - chapter["start"], None)
    else:
        artist = info.get("artist") or info.get("creator") or channel_name(channel)
        tags = dict(title=info.get("track") or video, artist=artist)
        if meta.get("album") or info.get("album"):
            tags["album"] = meta.get("album") or info.get("album")
        url = yt.watch_url(vid)
        for j, c in enumerate(meta.get("chapters") or info.get("chapters") or [], 1):   # a mix keeps its chapters (players and hum read them)
            t = c["start"]
            tags[f"CHAPTER{j:03d}"] = f"{int(t // 3600):02d}:{int(t // 60 % 60):02d}:{t % 60:06.3f}"
            tags[f"CHAPTER{j:03d}NAME"] = c["title"]
        look = (tags["title"], artist, info.get("duration") or meta.get("duration"), vid)
    if year:
        tags["date"] = year
    tags["comment"] = url
    try:                                           # lyrics: YouTube Music's own, else LRCLIB (by title, artist, length)
        lyrics = lrc(yt.lyrics(look[3], look[0], look[1], look[2]))
    except Exception:
        lyrics = None

    with tempfile.TemporaryDirectory(dir=paths.cache("downloads", "")) as tmp:
        out = os.path.join(tmp, "out" + ext)
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src]
        if chapter:                                # cut after reading (accurate to the packet; the file is local)
            cmd += ["-ss", f"{chapter['start']:.3f}", "-to", f"{chapter['end']:.3f}"]
        chs = [] if chapter else meta.get("chapters") or info.get("chapters") or []
        ffmpeg_out(cmd, out, tmp, chs, encode)
        tag(out, tags, square_cover(vid, meta.get("thumb")), lyrics)
        publish(out, dest)
    idx = dict(load_index(cfg))                    # (re-read: another download may have finished meanwhile)
    idx[k] = os.path.basename(dest)
    save_index(idx)
    if shutil.which("termux-media-scan"):          # so music apps see it right away
        subprocess.run(["termux-media-scan", dest], capture_output=True, timeout=30)
    return dest


def publish(src, dest):
    """Put a finished file in place: copied next to it first (the cache and the Music folder can be different
    filesystems, where a move is a copy), then renamed in one step, so a cut-off copy never looks finished."""
    part = dest + ".part"
    shutil.move(src, part)
    os.replace(part, dest)


def ffmpeg_out(cmd, out, tmp, chs=(), encode=False):
    """Finish an ffmpeg command (its inputs given) into out: the audio copied, or made AAC (encode), and in an
    .m4a the chapters as its own chapter list (an Ogg file has them as CHAPTERnnn tags instead, from tag())."""
    if out.endswith(".m4a") and chs:
        meta = os.path.join(tmp, "chapters.txt")
        # (an MP4 chapter title holds 255 bytes: cut longer ones at a character, not inside one)
        esc = lambda t: re.sub(r"([=;#\\\n])", r"\\\1", t.encode()[:250].decode(errors="ignore"))
        with open(meta, "w") as fh:
            fh.write(";FFMETADATA1\n")
            for c in chs:
                fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(c['start'] * 1000)}\nEND={int(c['end'] * 1000)}\n"
                         f"title={esc(c.get('title') or '')}\n")
        cmd = cmd + ["-i", meta, "-map_chapters", str(cmd.count("-i"))]
    cmd = cmd + ["-map", "0:a", "-map_metadata:g", "-1", "-map_metadata:s", "-1"] \
        + (["-c:a", "aac", "-b:a", "256k"] if encode else ["-c", "copy"])   # (not -map_metadata -1: chapter titles go too)
    if out.endswith(".m4a"):
        cmd += ["-movflags", "+faststart"]
    r = subprocess.run(cmd + [out], capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "ffmpeg failed").strip().splitlines()[-1])


def convert(cfg=None, say=print):
    """Make every saved Opus/Ogg file an .m4a (AAC 256k: from Opus, as close as AAC gets), with its tags, cover,
    lyrics and chapters, under the same name; the index follows. Returns (converted, failed)."""
    import mutagen
    from mutagen.flac import Picture
    d = target_dir(cfg)
    if not os.path.isdir(d):
        return 0, 0
    done = failed = 0
    mine = set(load_index(cfg).values())               # only what hum saved: never someone's own recordings
    todo = sorted(f for f in os.listdir(d) if f.endswith((".opus", ".ogg")) and f in mine)
    for k, name in enumerate(todo, 1):
        src = os.path.join(d, name)
        dest = os.path.join(d, os.path.splitext(name)[0] + ".m4a")
        if os.path.exists(dest):
            say(f"  {k}/{len(todo)} skipped (an .m4a by that name is there): {name}")
            continue
        try:
            f = mutagen.File(src)
            t = {kk.lower(): v[0] for kk, v in (f.tags or {}).items() if v} if f else {}
            cover = None
            for pic in (f.tags or {}).get("metadata_block_picture", []) if f else []:
                cover = Picture(base64.b64decode(pic)).data
                break
            chs, j = [], 1
            while f"chapter{j:03d}" in t:
                h, m, s = t[f"chapter{j:03d}"].split(":")
                chs.append(dict(start=int(h) * 3600 + int(m) * 60 + float(s), title=t.get(f"chapter{j:03d}name", "")))
                j += 1
            length = f.info.length if f else 0
            for a, b in zip(chs, chs[1:] + [dict(start=length)]):
                a["end"] = b["start"]
            with tempfile.TemporaryDirectory(dir=paths.cache("downloads", "")) as tmp:
                out = os.path.join(tmp, "out.m4a")
                ffmpeg_out(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src], out, tmp, chs, encode=True)
                tag(out, {kk: v for kk in ("title", "artist", "album", "albumartist", "date", "comment", "tracknumber")
                          if (v := t.get(kk))}, cover, t.get("lyrics"))
                publish(out, dest)
            idx = dict(load_index(cfg))                    # (read again: the daemon may have saved songs meanwhile)
            for kk, v in list(idx.items()):
                if v == name:
                    idx[kk] = os.path.basename(dest)
            save_index(idx)
            os.remove(src)
            if shutil.which("termux-media-scan"):
                subprocess.run(["termux-media-scan", src, dest], capture_output=True, timeout=30)
            done += 1
            say(f"  {k}/{len(todo)} {os.path.basename(dest)}")
        except Exception as e:
            failed += 1
            say(f"  {k}/{len(todo)} failed: {name}: {e}")
    return done, failed


def key(vid, chapter=None):
    """What a saved file is: the video, or a chapter of it by its start (stable, and in the file's own link)."""
    return f"{vid}@{int(chapter['start'])}" if chapter else vid


def key_of_url(url):
    """The key back from the link hum writes in the comment tag (…watch?v=ID, &t=START for a chapter)."""
    m = re.search(r"(?:youtube\.com/watch\?(?:[^ ]*&)?v=|youtu\.be/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])(?:[^ ]*?[?&]t=(\d+))?",
                  url or "")
    return (f"{m.group(1)}@{m.group(2)}" if m.group(2) else m.group(1)) if m else None


def _index_file():
    return paths.state("downloads.json")


def load_index(cfg=None):
    """{key: file name} of what hum saved. Built once from the folder's files (their comment link) when missing,
    so downloads from before the index count too."""
    try:
        with open(_index_file()) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        pass
    idx = {}
    d = target_dir(cfg)
    try:
        import mutagen
        for f in sorted(os.listdir(d), key=lambda n: (len(n), n)):   # (a copy, "Song (1).m4a", loses to "Song.m4a")
            try:
                m = mutagen.File(os.path.join(d, f))
                tags = m.tags if m is not None else None
                url = (tags.get("comment") or tags.get("\xa9cmt") or [""])[0] if tags else ""
            except Exception:
                continue
            k = key_of_url(str(url))
            if k:
                idx.setdefault(k, f)
    except OSError:
        pass
    save_index(idx)
    return idx


def save_index(idx):
    paths.write_json(_index_file(), idx)


_listing = (None, None, frozenset())
_indexed = (None, {})


def index(cfg=None):
    """load_index, read again only when downloads.json changed (every lookup goes through here). Don't modify it."""
    global _indexed
    m = _stamp(_index_file())
    if m is None or _indexed[0] != m:
        idx = load_index(cfg)
        _indexed = (_stamp(_index_file()), idx)
    return _indexed[1]


def _stamp(path):
    """What tells a file apart from its last version: a save is a new file (rename), so its inode changes."""
    try:
        st = os.stat(path)
        return (path, st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def present(cfg=None):
    """File names in the download folder; re-read only when the folder changed (a stat is cheap, a listing less)."""
    global _listing
    d = target_dir(cfg)
    m = _stamp(d)
    if m is None:
        return frozenset()
    if _listing[:2] != (d, m):
        _listing = (d, m, frozenset(os.listdir(d)))
    return _listing[2]


_have = (None, frozenset())


def have(cfg=None):
    """The keys of what is saved and still in the folder; worked out again only when either changed."""
    global _have
    idx, names = index(cfg), present(cfg)
    stamp = (id(idx), _stamp(_index_file()), _stamp(target_dir(cfg)))
    if _have[0] != stamp:
        _have = (stamp, frozenset(k for k, f in idx.items() if f in names))
    return _have[1]


def saved(vid, chapter=None, cfg=None):
    """Is this video (or this chapter of it) in the download folder? (✓) Fresh in every process: both the
    index and the listing are re-read as soon as their files change."""
    return key(vid, chapter) in have(cfg)


def to_save(vids, cfg=None):
    """The songs among vids (in order, once each) not saved yet: what "save everything up next" would fetch."""
    done = have(cfg)
    return [v for v in dict.fromkeys(vids) if v and v not in done]


def offline(cfg=None):
    """{video id: path} of whole videos saved here, for mpv to play instead of the stream."""
    d = target_dir(cfg)
    names = present(cfg)
    return {k: os.path.join(d, f) for k, f in index(cfg).items() if "@" not in k and f in names and os.sep not in f}


_tags = {}


def _tags_of(path):
    """(title, artist, album, duration, albumartist) from a saved file's tags, cached by its mtime."""
    st = os.stat(path)
    hit = _tags.get(path)
    if hit and hit[0] == st.st_mtime_ns:
        return hit[1]
    out = ("", "", "", 0, "")
    try:
        import mutagen
        f = mutagen.File(path)
        t = f.tags if f is not None else None
        def one(*names):
            for n in names:
                v = t.get(n) if t else None
                if v:
                    return str(v[0])
            return ""
        out = (one("title", "\xa9nam"), one("artist", "\xa9ART"), one("album", "\xa9alb"),
               getattr(getattr(f, "info", None), "length", 0) or 0, one("albumartist", "aART"))
    except Exception:
        pass
    _tags[path] = (st.st_mtime_ns, out)
    return out


def file_lyrics(vid, cfg=None):
    """The lyrics kept in a saved song's file ({synced, plain, source} like yt.lyrics), or None: offline lyrics."""
    f = offline(cfg).get(vid)
    if not f:
        return None
    try:
        import mutagen
        m = mutagen.File(f)
        t = m.tags if m is not None else None
        text = next((str(t[k][0]) for k in ("lyrics", "\xa9lyr", "unsyncedlyrics") if t and t.get(k)), "")
    except Exception:
        return None
    if not text.strip():
        return None
    synced = yt.lrc_lines(text)                    # (the LRC hum wrote: [mm:ss.xx]line)
    if synced and len(synced) >= len([l for l in text.splitlines() if l.strip()]) // 2:
        return dict(synced=synced, plain=None, source="the saved file")
    return dict(synced=None, plain=text, source="the saved file")


def library(cfg=None):
    """What hum saved and is still there, newest first: [{key, vid, start (None: the whole video), file, path,
    title, artist, album, albumartist (a chapter's: the channel), duration, size, mtime}]."""
    d = target_dir(cfg)
    names = present(cfg)
    out = []
    for k, f in index(cfg).items():
        if f not in names:
            continue
        path = os.path.join(d, f)
        try:
            st = os.stat(path)
        except OSError:
            continue
        vid, _, start = k.partition("@")
        title, artist, album, dur, by = _tags_of(path)
        out.append(dict(key=k, vid=vid, start=int(start) if start else None, file=f, path=path,
                        title=title or os.path.splitext(f)[0], artist=artist, album=album, duration=dur, albumartist=by,
                        size=st.st_size, mtime=st.st_mtime))
    out.sort(key=lambda e: e["mtime"], reverse=True)
    return out


def unsaved():
    """The songs you deleted: auto-save leaves them be (a ⤓ by hand takes one off the list)."""
    try:
        with open(paths.state("unsaved.json")) as fh:
            return set(json.load(fh))
    except (OSError, ValueError):
        return set()


def mark_unsaved(vid, on=True):
    s = unsaved()
    if (vid in s) != on:
        paths.write_json(paths.state("unsaved.json"), sorted(s | {vid} if on else s - {vid}))


def delete(key, cfg=None):
    """Remove a saved file and its entry (its ⤓ comes back, and it streams again; auto-save won't bring it back)."""
    idx = dict(load_index(cfg))
    f = idx.pop(key, None)
    if f and "@" not in key:
        mark_unsaved(key)
    if f:
        try:
            os.remove(os.path.join(target_dir(cfg), f))
        except FileNotFoundError:
            pass
        save_index(idx)
        if shutil.which("termux-media-scan"):      # so music apps forget it too (gone already: a failure is fine)
            try:
                subprocess.run(["termux-media-scan", os.path.join(target_dir(cfg), f)], capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass
    return f


def where(path):
    """The saved path as a person would say it: Music/hum/… on the phone."""
    shared = os.path.realpath(os.path.expanduser("~/storage/shared"))
    p = os.path.realpath(path)
    return os.path.relpath(p, shared) if p.startswith(shared + os.sep) else path.replace(os.path.expanduser("~"), "~")
