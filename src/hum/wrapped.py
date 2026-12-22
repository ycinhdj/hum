"""hum wrapped: the year (or a month) in what you played, from history.jsonl (every track that started, with its metadata).

Listening time: the seconds that really played ({"end": vid, "t": start, "secs": n} lines the player writes when a
play ends; paused time is left out). Older history has none: there a play lasts until the next one starts, at most
the song's length. Under 30 s it was a skip and does not count as a play."""
import collections
import datetime as dt
import json
import os
import re

from . import paths

MIN_PLAY = 30
MIX = 20 * 60                                    # a video this long is a mix (its own top list)


def plays(year=None, path=None, month=None):
    """[{id, title, artist, artists, album, thumb, t, secs, mix}], the plays of that year, or that month of it
    (None: all)."""
    rows = []
    try:
        with open(path or paths.state("history.jsonl")) as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except FileNotFoundError:
        return []
    heard = collections.Counter()                  # (vid, start) -> the seconds that played
    for r in rows:
        if r.get("end") and r.get("t"):
            heard[(r["end"], r["t"])] += r.get("secs") or 0
    rows = [r for r in rows if r.get("id") and r.get("t")]
    rows.sort(key=lambda r: r["t"])
    out = []
    now = dt.datetime.now().timestamp()
    for k, r in enumerate(rows):
        dur = r.get("duration") or 0
        nxt = rows[k + 1]["t"] if k + 1 < len(rows) else now
        secs = max(0, nxt - r["t"])
        if dur:
            secs = min(secs, dur)
        else:
            secs = min(secs, 600)
        if (r["id"], r["t"]) in heard:                   # measured: the seconds that played
            secs = heard[(r["id"], r["t"])]
        elif r.get("m"):                                 # measured, but not over yet (or the player stopped
            continue                                     # first): no guess from the clock, which counts pauses
        if secs < MIN_PLAY:
            continue
        when = dt.datetime.fromtimestamp(r["t"])
        if year and when.year != year or month and when.month != month:
            continue
        names = [a.get("name") for a in r.get("artists") or [] if a.get("name")]
        if not names:                                    # only the uploader line: "A and B" is a joint credit there
            names = [n.strip() for n in re.split(r"\s+(?:and|&)\s+", r.get("sub") or "?") if n.strip()]
        out.append(dict(id=r["id"], title=r.get("title") or r["id"], artist=r.get("sub") or names[0], artists=names,
                        album=r.get("album"), thumb=r.get("thumb"), t=r["t"], when=when, secs=secs, mix=dur >= MIX))
    return out


def label(year=None, month=None):
    """What the summary covers, in words: "2026", "December 2026", "so far"."""
    return dt.date(year, month, 1).strftime("%B %Y") if year and month else str(year) if year else "so far"


def summary(year=None, path=None, month=None):
    """The numbers: totals, top songs, artists and mixes, the busiest day, the favourite hour; for a month, how
    it compares with the month before."""
    ps = plays(year, path, month)
    if not ps:
        return None
    songs = collections.Counter()
    song_secs = collections.Counter()
    info = {}
    artists = collections.Counter()
    days = collections.Counter()
    hours = collections.Counter()
    for p in ps:
        key = p["id"]
        info[key] = p
        if p["mix"]:
            song_secs[key] += p["secs"]
        else:
            songs[key] += 1
            song_secs[key] += p["secs"]
        for a in p["artists"]:
            artists[a] += p["secs"] / len(p["artists"])
        days[p["when"].date()] += p["secs"]
        hours[p["when"].hour] += p["secs"]
    top = sorted(songs, key=lambda k: (-songs[k], -song_secs[k]))[:5]
    mixes = sorted((k for k in info if info[k]["mix"]), key=lambda k: -song_secs[k])[:3]
    day, day_secs = days.most_common(1)[0]
    hour = hours.most_common(1)[0][0]
    first = ps[0]
    before = None
    if year and month:                                     # the month before: more or less music than this one
        py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
        before = sum(p["secs"] for p in plays(py, path, pm))
    return dict(
        year=year, month=month, label=label(year, month), before=before, since=ps[0]["when"].date(), until=ps[-1]["when"].date(),
        secs=sum(p["secs"] for p in ps), plays=len(ps), songs=len(set(p["id"] for p in ps)),
        artists_n=len(artists),
        top=[dict(info[k], plays=songs[k], secs=song_secs[k]) for k in top],
        top_artists=[dict(name=a, secs=s) for a, s in artists.most_common(5)],
        mixes=[dict(info[k], secs=song_secs[k]) for k in mixes],
        day=day, day_secs=day_secs, hour=hour, first=first,
        mood=("a night owl" if hour >= 22 or hour < 5 else "an early bird" if hour < 9 else
              "a daytime listener" if hour < 18 else "an evening listener"),
    )


def hours(secs):
    h, m = int(secs // 3600), int(secs % 3600 // 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def versus(s):
    """This month against the one before: "40% more than November"."""
    prev = dt.date(s["year"] - (s["month"] == 1), 12 if s["month"] == 1 else s["month"] - 1, 1).strftime("%B")
    r = s["secs"] / s["before"] - 1
    return f"about as much as {prev}" if abs(r) < 0.05 else f"{abs(r):.0%} {'more' if r > 0 else 'less'} than {prev}"


def text(s, saved=None):
    """The summary as rich Text, for the terminal."""
    from rich.text import Text
    acc, dim = "bold magenta", "grey58"
    t = Text()
    t.append(f"\n  hum wrapped · {s['label']}\n", "bold")
    t.append(f"  {s['since']:%b %d} – {s['until']:%b %d}\n\n", dim)
    t.append("  ", ""); t.append(hours(s["secs"]), acc); t.append(" of music · ", "")
    t.append(str(s["plays"]), acc); t.append(" plays · ", ""); t.append(str(s["songs"]), acc)
    t.append(" songs · ", ""); t.append(str(s["artists_n"]), acc); t.append(" artists\n", "")
    if s.get("before"):
        t.append(f"  {versus(s)}\n", dim)
    t.append("\n")
    if s["top"]:
        t.append("  top songs\n", "bold")
        for k, p in enumerate(s["top"], 1):
            t.append(f"  {k}  ", acc); t.append(p["title"], "bold"); t.append(f"  {p['artist']}", dim)
            t.append(f"  ×{p['plays']}\n", "grey46")
        t.append("\n")
    t.append("  top artists\n", "bold")
    for k, a in enumerate(s["top_artists"], 1):
        t.append(f"  {k}  ", acc); t.append(a["name"], "bold"); t.append(f"  {hours(a['secs'])}\n", "grey46")
    if s["mixes"]:
        t.append("\n  long mixes\n", "bold")
        for m in s["mixes"]:
            t.append("  ◷  ", acc); t.append(m["title"], "bold"); t.append(f"  {hours(m['secs'])}\n", "grey46")
    t.append("\n  busiest day  ", dim); t.append(f"{s['day']:%A %b %d}", "bold"); t.append(f" ({hours(s['day_secs'])})\n", dim)
    t.append("  you are       ", dim); t.append(s["mood"], "bold"); t.append(f" (most at {s['hour']:02d}:00)\n", dim)
    t.append("  it began with ", dim); t.append(s["first"]["title"], "bold"); t.append(f" by {s['first']['artist']}\n", dim)
    if saved:
        t.append("  saved         ", dim); t.append(f"{saved[0]} songs, {saved[1]} chapters", "bold"); t.append(" (offline)\n", dim)
    return t


def card(s, out, saved=None):
    """A shareable picture (1080 × 1350): the numbers and the top songs with their covers."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    from . import art
    W, H = 1080, 1350
    covers = []
    for p in s["top"][:5]:
        try:
            f = art.fetch(p["id"], p.get("thumb"))
            covers.append(Image.open(f).convert("RGB") if f else None)
        except Exception:
            covers.append(None)
    acc = (230, 80, 160)
    if covers and covers[0] is not None:
        try:
            acc = art.accent(art.fetch(s["top"][0]["id"], s["top"][0].get("thumb")))
        except Exception:
            pass
    bg = Image.new("RGB", (W, H), (14, 12, 20))
    if covers and covers[0] is not None:                   # the top song's cover, blurred, as the backdrop
        b = covers[0].resize((W, W)).filter(ImageFilter.GaussianBlur(60))
        bg.paste(b.resize((H, H)).crop(((H - W) // 2, 0, (H - W) // 2 + W, H)), (0, 0))
        bg = Image.blend(bg, Image.new("RGB", (W, H), (10, 8, 16)), 0.62)
    d = ImageDraw.Draw(bg)

    def font(size, bold=False):
        for name in (("DejaVuSans-Bold.ttf", "Roboto-Bold.ttf") if bold else ("DejaVuSans.ttf", "Roboto-Regular.ttf")):
            for base in ("/system/fonts", os.path.join(os.environ.get("PREFIX", "/usr"), "share/fonts/TTF"),
                         "/usr/share/fonts/truetype/dejavu"):
                p = os.path.join(base, name)
                if os.path.exists(p):
                    return ImageFont.truetype(p, size)
        for p in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
                  "/Library/Fonts/Arial.ttf"):                # (macOS)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
        try:
            return ImageFont.load_default(size=size)        # (Pillow 10.1+: a scalable built-in font)
        except TypeError:
            return ImageFont.load_default()

    lit = tuple(c + (255 - c) // 3 for c in acc)

    def fit(txt, f, width):
        """The text, cut with … to fit the width (in pixels, as the font draws it)."""
        if d.textlength(txt, font=f) <= width:
            return txt
        while txt and d.textlength(txt + "…", font=f) > width:
            txt = txt[:-1]
        return txt.rstrip() + "…"
    d.text((80, 80), "hum wrapped", font=font(40, True), fill=lit)
    big = font(120 if not s.get("month") else 92, True)
    d.text((80, 132 if not s.get("month") else 150), fit(s["label"], big, W - 160), font=big, fill=(255, 255, 255))
    line = f"{hours(s['secs'])} of music · {s['plays']} plays · {s['artists_n']} artists"
    if s.get("before"):
        line = f"{hours(s['secs'])} of music · {s['plays']} plays · {versus(s)}"
    d.text((80, 280), fit(line, font(34), W - 160), font=font(34), fill=(220, 220, 230))
    y = 380
    d.text((80, y), "top songs", font=font(30, True), fill=lit)
    y += 56
    right = W - 80
    for k, p in enumerate(s["top"][:5]):
        c = covers[k] if k < len(covers) else None
        if c is not None:
            side = min(c.size)
            c = c.crop(((c.width - side) // 2, (c.height - side) // 2, (c.width + side) // 2, (c.height + side) // 2))
            c = c.resize((112, 112))
            m = Image.new("L", (112, 112), 0)
            ImageDraw.Draw(m).rounded_rectangle((0, 0, 111, 111), radius=16, fill=255)
            bg.paste(c, (80, y), m)
        d.text((220, y + 10), fit(f"{k + 1}  {p['title']}", font(38, True), right - 220), font=font(38, True), fill=(255, 255, 255))
        d.text((220, y + 62), fit(f"{p['artist']} · ×{p['plays']}", font(30), right - 220), font=font(30), fill=(200, 200, 210))
        y += 132
    y += 14
    names = " · ".join(a["name"] for a in s["top_artists"][:3])
    d.text((80, y), "top artists", font=font(30, True), fill=lit)
    d.text((80, y + 46), fit(names, font(36, True), right - 80), font=font(36, True), fill=(255, 255, 255))
    d.text((80, H - 116), fit(f"{s['mood']} · busiest on {s['day']:%A %b %d}", font(30), right - 80),
           font=font(30), fill=(200, 200, 210))
    if saved:
        d.text((80, H - 70), f"{saved[0]} songs saved for offline", font=font(26), fill=(160, 160, 175))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    bg.save(out, quality=92)
    return out
