"""Chapters of the current video (YouTube's, as mpv reads them) and the three loop modes, shared by every surface.

Loop modes: "off", "track" (mpv loop-file) and "chapter" (an A-B loop over the chapter playing, with FLAG set so the
daemon moves the loop when you jump to another chapter). ⟲ cycles off -> chapter -> track -> off on a video with
chapters, off <-> track otherwise. Everything here is pure: callers run the returned mpv commands themselves.
"""
from __future__ import annotations

import re

_NUM = re.compile(r"^\s*(?:\[\d{1,2}(?::\d{2}){1,2}\]\s*|\d{1,2}(?::\d{2}){1,2}\s+[-–|]\s+)?(?:\d{1,3}(?:\.+|\))\s*|\d{1,3}\s+[-–]\s+)?")


def clean(title):
    """Drop the uploader's own numbering and timestamps ("3..Song", "03 - Song", "[12:34] Song"): hum numbers them."""
    t = _NUM.sub("", title or "", count=1).strip()
    for a, b in ('""', "“”", "''", "‘’"):           # a name wrapped whole in quotes ('1.."Roygbiv"') loses them
        if len(t) > 2 and t[0] == a and t[-1] == b and a not in t[1:-1] and b not in t[1:-1]:
            t = t[1:-1].strip()
    return t or (title or "").strip()

FLAG = "user-data/hum/loop-chapter"
EDGE = 0.25          # an A-B loop stops this short of the next chapter, so mpv never reports that chapter mid-loop


def parse(chapter_list, duration):
    """mpv's chapter-list -> [{start, end, title}] (untitled ones become "Part n"); [] when there are none."""
    cl = [c for c in chapter_list or () if isinstance(c, dict) and isinstance(c.get("time"), (int, float))]
    cl.sort(key=lambda c: c["time"])
    out = []
    for i, c in enumerate(cl):
        end = cl[i + 1]["time"] if i + 1 < len(cl) else duration
        out.append(dict(start=round(float(c["time"]), 2), end=round(float(end or c["time"]), 2),
                        title=clean(c.get("title")) or f"Part {i + 1}"))
    return out


def at(chs, t):
    """The index of the chapter at t seconds, or -1."""
    for i, c in enumerate(chs):
        if c["start"] <= (t or 0) < c["end"] or (i == len(chs) - 1 and (t or 0) >= c["start"]):
            return i
    return -1


def span(chs, i):
    """(a, b) of chapter i's A-B loop (b stops short of the next chapter, and of the end of the file)."""
    c = chs[i]
    return c["start"], max(c["start"] + 0.5, c["end"] - EDGE)


def mode(loop_file, ab_a):
    """The loop mode now on: any A-B loop counts as "chapter", so ⟲ moves on from it."""
    if isinstance(ab_a, (int, float)):
        return "chapter"
    return "track" if loop_file == "inf" else "off"


def next_mode(cur, has_chapters):
    order = ["off", "chapter", "track"] if has_chapters else ["off", "track"]
    return order[(order.index(cur) + 1) % len(order)] if cur in order else "off"


def set_mode(new, chs=(), i=-1):
    """mpv commands that switch to loop mode `new` (for "chapter": over chapter i)."""
    if new == "chapter" and 0 <= i < len(chs):
        a, b = span(chs, i)
        return [["set_property", "loop-file", "no"], ["set_property", FLAG, True],
                ["set_property", "ab-loop-a", a], ["set_property", "ab-loop-b", b]]
    cmds = [["set_property", FLAG, False], ["set_property", "ab-loop-a", "no"], ["set_property", "ab-loop-b", "no"]]
    return cmds + [["set_property", "loop-file", "inf" if new == "track" else "no"]]


def follow(chs, i, ab_a, ab_b, pos=None):
    """While a chapter loops, a jump to chapter i moves the loop there: the commands for that, or [].
    Not when playback is at the loop's own edges: the jump back to A can land a hair early, in the chapter before."""
    if not 0 <= i < len(chs):
        return []
    if isinstance(pos, (int, float)) and isinstance(ab_a, (int, float)) and isinstance(ab_b, (int, float)) \
            and ab_a - 2 <= pos <= ab_b + 0.1:
        return []
    a, b = span(chs, i)
    if isinstance(ab_a, (int, float)) and abs(ab_a - a) < 0.01 and isinstance(ab_b, (int, float)) and abs(ab_b - b) < 0.01:
        return []
    return [["set_property", "ab-loop-a", a], ["set_property", "ab-loop-b", b]]


def refit(chs, i, ab_a, ab_b):
    """The loop over chapter i, with its end set again (the length came after the loop was set): the commands,
    or [] when the loop is not over chapter i's start, or its end is right already."""
    if not 0 <= i < len(chs) or not isinstance(ab_a, (int, float)) or abs(ab_a - chs[i]["start"]) > 0.01:
        return []
    a, b = span(chs, i)
    if isinstance(ab_b, (int, float)) and abs(ab_b - b) < 0.01:
        return []
    return [["set_property", "ab-loop-b", b]]


def jump(chs, i):
    """Commands that play chapter i from its start."""
    return [["seek", chs[i]["start"], "absolute"], ["set_property", "pause", False]] if 0 <= i < len(chs) else []


def skip(chs, i, pos, d):
    """⏭ (d > 0) / ⏮ inside a video with chapters: the chapter to go to, or None for the next / previous track.
    ⏮ goes to the start of this chapter, or to the one before in its first seconds (like a track's ⏮)."""
    if len(chs) < 2 or not 0 <= i < len(chs):
        return None
    if d > 0:
        return i + 1 if i + 1 < len(chs) else None
    if isinstance(pos, (int, float)) and pos - chs[i]["start"] > 5:
        return i
    return i - 1 if i > 0 else None


def label(chs, i):
    """'3/12 · Title' for the subtitle lines, '' when there is no chapter."""
    return f"{i + 1}/{len(chs)} · {chs[i]['title']}" if 0 <= i < len(chs) else ""
