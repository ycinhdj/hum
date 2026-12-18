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


def source(vid, progress=None):
    """(path, info): the video's whole audio in the cache, its best stream, downloaded once. progress(0..100)."""
    info_f = paths.cache("downloads", f"{vid}.json")
    for f in glob.glob(paths.cache("downloads", f"{vid}.*")):
        if not f.endswith((".part", ".ytdl", ".tmp", ".json")) and os.path.exists(info_f):
            os.utime(f)
            with open(info_f) as fh:
                return f, json.load(fh)
    import yt_dlp

    def hook(d):
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                progress(min(99.0, 100.0 * d.get("downloaded_bytes", 0) / total))

    opts = dict(quiet=True, no_warnings=True, noprogress=True, js_runtimes={"node": {}},
                format="bestaudio/best", outtmpl=paths.cache("downloads", f"{vid}.%(ext)s"),
                http_chunk_size=10 << 20, retries=5, progress_hooks=[hook])
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(yt.watch_url(vid), download=True)
        path = y.prepare_filename(info)
    keep = {k: info.get(k) for k in ("title", "channel", "uploader", "artist", "creator", "track", "album",
                                     "release_year", "upload_date", "acodec", "abr", "duration")}
    with open(info_f, "w") as fh:
        json.dump(keep, fh)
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


def save(vid, meta, chapter=None, cfg=None, progress=None):
    """Download the song (chapter None) or a chapter ({start, end, title, i, n}); returns the saved path.
    meta: hum's track metadata (title, sub = the channel or artist, album, thumb). progress(stage, pct)."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("downloads need ffmpeg (pkg install ffmpeg, or your distro's ffmpeg)")
    say = progress or (lambda *_: None)
    say("fetching", 0)
    src, info = source(vid, lambda p: say("fetching", p))
    say("saving", 100)
    channel = meta.get("sub") or info.get("channel") or info.get("uploader") or ""
    video = meta.get("title") or info.get("title") or vid
    name = chapter["title"] if chapter else video
    ext = EXT.get((info.get("acodec") or "").split(".")[0], os.path.splitext(src)[1] if not src.endswith(".webm") else ".opus")
    dest_dir = target_dir(cfg)
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, file_name(channel, name) + ext)
    if os.path.exists(dest):
        return dest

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
        cmd += ["-map", "0:a", "-map_metadata", "-1", "-c", "copy", out]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "ffmpeg failed").strip().splitlines()[-1])
        tag(out, tags, square_cover(vid, meta.get("thumb")), lyrics)
        shutil.move(out, dest)
    if shutil.which("termux-media-scan"):          # so music apps see it right away
        subprocess.run(["termux-media-scan", dest], capture_output=True, timeout=30)
    return dest


_saved = (None, 0.0, frozenset())


def saved_names(cfg=None):
    """The names (no extension) already in the download folder; re-read only when the folder changes."""
    global _saved
    d = target_dir(cfg)
    try:
        mtime = os.stat(d).st_mtime
    except OSError:
        return frozenset()
    if _saved[0] != d or _saved[1] != mtime:
        _saved = (d, mtime, frozenset(os.path.splitext(f)[0] for f in os.listdir(d)))
    return _saved[2]


def where(path):
    """The saved path as a person would say it: Music/hum/… on the phone."""
    shared = os.path.realpath(os.path.expanduser("~/storage/shared"))
    p = os.path.realpath(path)
    return os.path.relpath(p, shared) if p.startswith(shared + os.sep) else path.replace(os.path.expanduser("~"), "~")
