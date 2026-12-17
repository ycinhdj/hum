"""Save the song, or one chapter of it, as an m4a: "Channel - Name.m4a" with the cover and tags.

YouTube throttles one long request, which is how ffmpeg would cut a chapter straight from the stream
(minutes for a few MB). So the whole audio comes down first with yt-dlp's chunked downloader (a 70 MB
album in ~30 s) and stays in the cache: the chapter is then cut locally, without re-encoding, in a blink,
and the next chapter of the same mix costs nothing.
"""
import glob
import os
import re
import shutil
import subprocess
import tempfile

from . import art, paths

KEEP = 3                     # full-audio sources kept in the cache (newest first)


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


def file_name(channel, name):
    channel = re.sub(r"\s+-\s+Topic$", "", channel or "").strip()      # "Artist - Topic" channels
    return safe(f"{channel} - {name}" if channel else name)


def source(vid):
    """The video's whole audio in the cache (m4a when YouTube has it), downloaded once."""
    for f in glob.glob(paths.cache("downloads", f"{vid}.*")):
        if not f.endswith((".part", ".ytdl", ".tmp")):
            os.utime(f)
            return f
    import yt_dlp
    out = paths.cache("downloads", f"{vid}.%(ext)s")
    opts = dict(quiet=True, no_warnings=True, noprogress=True, js_runtimes={"node": {}},
                format="ba[ext=m4a]/ba", outtmpl=out, http_chunk_size=10 << 20, retries=5)
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
        path = y.prepare_filename(info)
    prune()
    return path


def prune():
    files = [f for f in glob.glob(paths.cache("downloads", "*")) if not f.endswith((".part", ".ytdl"))]
    files.sort(key=os.path.getmtime, reverse=True)
    for f in files[KEEP:]:
        try:
            os.remove(f)
        except OSError:
            pass


def square_cover(vid, thumb, out):
    """The cover, centre-cropped square (video thumbs are 16:9), as a JPEG for the m4a."""
    f = art.fetch(vid, thumb)
    if not f:
        return None
    from PIL import Image
    im = Image.open(f).convert("RGB")
    w, h = im.size
    s = min(w, h)
    im.crop(((w - s) // 2, (h - s) // 2, (w + s) // 2, (h + s) // 2)).save(out, quality=92)
    return out


def save(vid, meta, chapter=None, cfg=None):
    """Download the song (chapter None) or a chapter ({start, end, title, i, n}); returns the saved path.
    meta: hum's track metadata (title, sub = the channel or artist, thumb)."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("downloads need ffmpeg (pkg install ffmpeg, or your distro's ffmpeg)")
    channel = meta.get("sub") or ""
    title = meta.get("title") or vid
    name = chapter["title"] if chapter else title
    dest_dir = target_dir(cfg)
    os.makedirs(dest_dir, exist_ok=True)
    src = source(vid)
    ext = os.path.splitext(src)[1] or ".m4a"
    dest = os.path.join(dest_dir, file_name(channel, name) + ext)
    if os.path.exists(dest):
        return dest
    with tempfile.TemporaryDirectory(dir=paths.cache("downloads", "")) as tmp:
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
        if chapter:
            cmd += ["-ss", f"{chapter['start']:.3f}", "-to", f"{chapter['end']:.3f}"]
        cmd += ["-i", src]
        cover = square_cover(vid, meta.get("thumb"), os.path.join(tmp, "cover.jpg")) if ext == ".m4a" else None
        if cover:
            cmd += ["-i", cover, "-map", "0:a", "-map", "1:v", "-disposition:v:0", "attached_pic"]
        else:
            cmd += ["-map", "0:a"]
        tags = dict(title=name, artist=channel)
        if chapter:
            tags.update(album=title, track=f"{chapter['i'] + 1}/{chapter['n']}")
        elif meta.get("album"):
            tags["album"] = meta["album"]
        for k, v in tags.items():
            cmd += ["-metadata", f"{k}={v}"]
        out = os.path.join(tmp, "out" + ext)
        r = subprocess.run(cmd + ["-c", "copy", out], capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "ffmpeg failed").strip().splitlines()[-1])
        shutil.move(out, dest)
    if shutil.which("termux-media-scan"):          # so music apps see it right away
        subprocess.run(["termux-media-scan", dest], capture_output=True, timeout=30)
    return dest


def where(path):
    """The saved path as a person would say it: Music/hum/… on the phone."""
    shared = os.path.realpath(os.path.expanduser("~/storage/shared"))
    p = os.path.realpath(path)
    return os.path.relpath(p, shared) if p.startswith(shared + os.sep) else path.replace(os.path.expanduser("~"), "~")
