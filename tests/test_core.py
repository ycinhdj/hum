"""Offline tests: nothing here talks to YouTube (CI runners get rate-limited)."""
import os
import subprocess
import sys

import pytest

from hum import __version__, art, config, mpv, yt


def test_secs():
    assert yt.secs("3:53") == 233
    assert yt.secs("1:02:03") == 3723
    assert yt.secs(12.7) == 12
    assert yt.secs("live") is None


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=u7K72X4eo_s",
    "https://music.youtube.com/watch?v=u7K72X4eo_s&list=RDAMVM",
    "https://youtu.be/u7K72X4eo_s?t=10",
    "youtube.com/shorts/u7K72X4eo_s",
])
def test_vid_of(url):
    assert yt.vid_of(url) == "u7K72X4eo_s"


def test_is_link():
    assert yt.is_link("https://youtu.be/u7K72X4eo_s")
    assert yt.is_link("music.youtube.com/browse/MPREb_x")
    assert not yt.is_link("massive attack teardrop")


def test_lrc_lines():
    lines = yt.lrc_lines("[00:01.50] Love, love is a verb\n[00:05.00][01:00.00] chorus\nno stamp")
    assert lines == [[1500, "Love, love is a verb"], [5000, "chorus"], [60000, "chorus"]]


def test_norm_and_clean_title():
    assert yt._norm("Teardrop (feat. Elizabeth Fraser)") == "teardrop"
    assert yt.clean_title("Teardrop (Official Video)") == "Teardrop"


ITEMS = [dict(id="aaaaaaaaaaa", title="A", sub="X"), dict(id="bbbbbbbbbbb", title="B")]


def loads(cmds):
    return [c for c in cmds if isinstance(c, dict)]


def test_enqueue_play_inserts_after_current_and_jumps():
    cmds = mpv.enqueue_cmds(ITEMS, "play", pos=3, count=10)
    assert [c["index"] for c in loads(cmds)] == [4, 5]
    assert cmds[-1] == ["playlist-play-index", 4]
    assert loads(cmds)[0]["options"]["force-media-title"] == "X - A"


def test_enqueue_play_when_idle_appends_at_end():
    cmds = mpv.enqueue_cmds(ITEMS, "play", pos=-1, count=7)
    assert [c["index"] for c in loads(cmds)] == [7, 8]
    assert cmds[-1] == ["playlist-play-index", 7]


def test_enqueue_replace_and_append():
    assert [c["flags"] for c in loads(mpv.enqueue_cmds(ITEMS, "replace"))] == ["replace", "append"]
    assert [c["flags"] for c in loads(mpv.enqueue_cmds(ITEMS, "append"))] == ["append-play", "append-play"]
    assert all(c[0] == "set_property" for c in mpv.enqueue_cmds(ITEMS, "append") if isinstance(c, list))


def test_quadrant_fit():
    w, k = (255, 255, 255), (0, 0, 0)
    # a split and its inverse draw the same cell
    assert art._fit((w, k, w, k)) in (("▌", w, k), ("▐", k, w))     # left column white
    assert art._fit((w, w, k, k)) in (("▀", w, k), ("▄", k, w))     # top row white
    ch, fg, bg = art._fit((w, w, w, w))
    assert fg == w and (ch == "█" or bg == w)


def test_config_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert config.load()["autoplay"] is True
    (tmp_path / "hum").mkdir()
    (tmp_path / "hum" / "config.toml").write_text("volume = 40\nbogus = 1\n")
    c = config.load()
    assert c["volume"] == 40 and "bogus" not in c


def test_cli_version():
    out = subprocess.run([sys.executable, "-m", "hum", "--version"], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == f"hum {__version__}"


def test_enqueue_play_jumps_to_a_queued_copy():
    it = [dict(id="bbbbbbbbbbb", title="b")]
    ids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "bbbbbbbbbbb"]
    assert mpv.enqueue_cmds(it, "play", pos=0, count=4, ids=ids)[-1] == ["playlist-play-index", 1]
    assert mpv.enqueue_cmds(it, "play", pos=2, count=4, ids=ids)[-1] == ["playlist-play-index", 3]   # the next copy
    assert mpv.enqueue_cmds(it, "play", pos=3, count=4, ids=ids[:2])[-1] == ["playlist-play-index", 1]   # else the first
    assert not any(isinstance(c, dict) for c in mpv.enqueue_cmds(it, "play", pos=0, count=4, ids=ids))   # nothing loaded


def test_chapters_parse_span_and_modes():
    from hum import chapters as C
    chs = C.parse([{"time": 60, "title": "B"}, {"time": 0, "title": ""}, {"time": 150, "title": " C "}], 200)
    assert [(c["start"], c["end"], c["title"]) for c in chs] == [(0, 60, "Part 1"), (60, 150, "B"), (150, 200, "C")]
    assert C.parse(None, 100) == [] and C.at(chs, 59.9) == 0 and C.at(chs, 60) == 1 and C.at(chs, 500) == 2
    assert C.span(chs, 1) == (60, 150 - C.EDGE) and C.span(chs, 2) == (150, 200 - C.EDGE)
    assert C.mode("no", "no") == "off" and C.mode("inf", "no") == "track" and C.mode("no", 60.0) == "chapter"
    assert [C.next_mode(m, True) for m in ("off", "chapter", "track")] == ["chapter", "track", "off"]
    assert [C.next_mode(m, False) for m in ("off", "track", "chapter")] == ["track", "off", "off"]
    on = C.set_mode("chapter", chs, 1)
    assert ["set_property", "ab-loop-a", 60] in on and ["set_property", C.FLAG, True] in on and ["set_property", "loop-file", "no"] in on
    assert ["set_property", "loop-file", "inf"] in C.set_mode("track") and ["set_property", "ab-loop-a", "no"] in C.set_mode("track")
    assert C.follow(chs, 1, 60.0, 150 - C.EDGE) == [] and C.follow(chs, 2, 60.0, 150 - C.EDGE)[0] == ["set_property", "ab-loop-a", 150]
    assert C.jump(chs, 2)[0] == ["seek", 150, "absolute"] and C.jump(chs, 9) == []
    assert C.label(chs, 1) == "2/3 · B" and C.label(chs, -1) == ""


def test_chapter_titles_lose_wrapping_quotes():
    from hum.chapters import clean
    assert clean('1.."Wildlife Analysis"') == "Wildlife Analysis"
    assert clean("“Teardrop”") == "Teardrop"
    assert clean('"Heroes" - David Bowie') == '"Heroes" - David Bowie'
    assert clean('""') == '""'


def test_chapter_titles_lose_uploader_numbering():
    from hum.chapters import clean
    assert [clean(t) for t in ("3..Scuba - A", "03 - Song", "[12:34] Song", "2. Elements", "7) Track")] == ["Scuba - A", "Song", "Song", "Elements", "Track"]
    assert [clean(t) for t in ("99 Problems", "1999", "1-800-273-8255", "Intro", "3:16 AM", "12:34 - Song")] == ["99 Problems", "1999", "1-800-273-8255", "Intro", "3:16 AM", "Song"]


def test_chapter_loop_ignores_its_own_wrap():
    from hum import chapters as C
    chs = C.parse([{"time": 0}, {"time": 60}, {"time": 150}], 200)
    a, b = C.span(chs, 1)
    assert C.follow(chs, 0, a, b, pos=59.9) == []                  # the jump back to A landed a hair early
    assert C.follow(chs, 2, a, b, pos=150.0)[0] == ["set_property", "ab-loop-a", 150]   # a real jump ahead
    assert C.follow(chs, 0, a, b, pos=0.0)[0] == ["set_property", "ab-loop-a", 0]       # a real jump back


def test_download_file_names():
    from hum.download import file_name, safe
    assert file_name("Musicing.mp3", "The Endless Blue #11") == "Musicing.mp3 - The Endless Blue #11"
    assert file_name("The xx - Topic", "Intro") == "The xx - Intro"
    assert file_name("", "Intro") == "Intro"
    assert safe('AC/DC: "Back" in <Black>?') == "AC DC Back in Black"
    assert safe("...") == "untitled"
    assert len(safe("x" * 400)) == 150


def test_download_helpers():
    from hum import download as d
    assert d.split_song("Do You Feel It Too? - Monolithic") == ("Do You Feel It Too?", "Monolithic")
    assert d.split_song("Turquoise Hexagon Sun") == ("Turquoise Hexagon Sun", None)
    assert d.lrc({"synced": [[0, "♪"], [62900, "Love, love is a verb"]]}) == "[00:00.00]♪\n[01:02.90]Love, love is a verb"
    assert d.lrc({"synced": None, "plain": "words"}) == "words"
    assert d.lrc(None) is None
    assert d.key("XaJn3QqiIUc", {"start": 1421.7}) == "XaJn3QqiIUc@1421"
    assert d.key_of_url("https://www.youtube.com/watch?v=XaJn3QqiIUc&t=1421") == "XaJn3QqiIUc@1421"
    assert d.key_of_url("https://www.youtube.com/watch?v=xMV6l2y67rk") == "xMV6l2y67rk"
    assert d.key_of_url("") is None


def test_download_source_uses_the_file_its_info_names(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    from hum import download as d, paths
    for ext in ("m4a", "webm"):
        open(paths.cache("downloads", f"abcdefghijk.{ext}"), "w").close()
    with open(paths.cache("downloads", "abcdefghijk.json"), "w") as fh:
        fh.write('{"file": "abcdefghijk.webm", "acodec": "opus"}')
    path, info = d.source("abcdefghijk")
    assert path.endswith("abcdefghijk.webm") and info["acodec"] == "opus"


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_download_index_names_and_no_refetch(tmp_path, monkeypatch):
    pytest.importorskip("mutagen")
    for var in ("XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var))
    from hum import download as d, yt
    src = tmp_path / "src.opus"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=4", "-c:a", "libopus", str(src)], check=True)
    calls = []

    def source(vid, progress=None, cancel=None, fmt="best"):
        calls.append(vid)
        return str(src), {"acodec": "opus", "duration": 4}
    monkeypatch.setattr(d, "source", source)
    monkeypatch.setattr(d, "square_cover", lambda *a: None)
    monkeypatch.setattr(yt, "lyrics", lambda *a: None)
    cfg = {"download_dir": str(tmp_path / "Music"), "audio_format": "best"}   # (names: kept as they come)
    assert not d.saved("AAAAAAAAAAA", {"start": 0}, cfg)    # asked before: the caches must not keep this answer
    a = d.save("AAAAAAAAAAA", {"title": "Mix A", "sub": "Chan"}, dict(start=0, end=2, title="Intro", i=0, n=2), cfg)
    b = d.save("BBBBBBBBBBB", {"title": "Mix B", "sub": "Chan"}, dict(start=0, end=2, title="Intro", i=0, n=2), cfg)
    assert os.path.basename(a) == "Chan - Intro.opus" and os.path.basename(b) == "Chan - Intro (2).opus"
    assert d.saved("AAAAAAAAAAA", {"start": 0}, cfg) and not d.saved("AAAAAAAAAAA", cfg=cfg)
    assert d.save("AAAAAAAAAAA", {"title": "Mix A", "sub": "Chan"}, dict(start=0, end=2, title="Intro", i=0, n=2), cfg) == a
    assert calls == ["AAAAAAAAAAA", "BBBBBBBBBBB"]          # the second ask for A downloaded nothing
    os.remove(a)                                            # deleted by hand: saved again under its own name
    assert not d.saved("AAAAAAAAAAA", {"start": 0}, cfg)
    assert d.save("AAAAAAAAAAA", {"title": "Mix A", "sub": "Chan"}, dict(start=0, end=2, title="Intro", i=0, n=2), cfg) == a
    os.remove(d._index_file())                              # an old install: the index is rebuilt from the files' links
    assert d.load_index(cfg) == {"AAAAAAAAAAA@0": "Chan - Intro.opus", "BBBBBBBBBBB@0": "Chan - Intro (2).opus"}


def test_download_cancel_and_offline_map(tmp_path, monkeypatch):
    import threading
    for var in ("XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var))
    from hum import download as d
    monkeypatch.setattr(d.shutil, "which", lambda name: "/bin/" + name)
    stop = threading.Event()
    stop.set()                                              # called off while it waited its turn: nothing fetched
    monkeypatch.setattr(d, "source", lambda *a: pytest.fail("fetched a cancelled download"))
    with pytest.raises(d.Cancelled):
        d.save("AAAAAAAAAAA", {"title": "T"}, None, {"download_dir": str(tmp_path)}, cancel=stop)
    (tmp_path / "Chan - Song.opus").write_bytes(b"")
    (tmp_path / "Chan - Bit.opus").write_bytes(b"")
    d.save_index({"AAAAAAAAAAA": "Chan - Song.opus", "BBBBBBBBBBB@60": "Chan - Bit.opus", "CCCCCCCCCCC": "gone.opus"})
    assert d.offline({"download_dir": str(tmp_path)}) == {"AAAAAAAAAAA": str(tmp_path / "Chan - Song.opus")}


def test_saved_chapter_plays_its_mix_from_there():
    from hum import mpv
    cmds = mpv.enqueue_cmds([dict(id="AAAAAAAAAAA", title="Mix", start=1421)], "play", 0, 2, ["AAAAAAAAAAA", "BBBBBBBBBBB"])
    load = [c for c in cmds if isinstance(c, dict)][0]
    assert load["options"]["start"] == "1421"          # not a jump to the queued copy (it would not start there)
    assert ["playlist-play-index", 1] in cmds


def test_tab_strip_fits_a_phone():
    from hum.tui import Tabs, TABS
    t = Tabs()
    for w in (50,):
        badge, numbers, gap, labels = t.layout_for(w)
        assert sum(map(len, labels)) + len(TABS) * (2 + gap) <= w
    assert t.layout_for(120)[:2] == (True, True)


def test_play_is_a_fresh_queue():
    from hum import mpv
    songs = [dict(id=c * 11, title=c) for c in "ABC"]
    cmds = mpv.play_cmds(songs, 2)                         # an album from its third song: the first two stay for ⏮
    loads = [c for c in cmds if isinstance(c, dict)]
    assert [l["flags"] for l in loads] == ["replace", "append", "append"]
    assert cmds[-2:] == [["playlist-play-index", 2], ["set_property", "pause", False]]
    assert not any(c == ["playlist-play-index", 0] for c in mpv.play_cmds(songs[:1]))


def test_chapter_skip():
    from hum import chapters
    chs = [dict(start=0, end=60, title="a"), dict(start=60, end=120, title="b"), dict(start=120, end=180, title="c")]
    assert chapters.skip(chs, 0, 10, 1) == 1 and chapters.skip(chs, 2, 130, 1) is None   # the last: the next track
    assert chapters.skip(chs, 1, 90, -1) == 1            # well into a chapter: its start
    assert chapters.skip(chs, 1, 62, -1) == 0            # just started: the one before
    assert chapters.skip(chs, 0, 2, -1) is None          # the first, just started: the previous track
    assert chapters.skip([], -1, 5, 1) is None


def test_wrapped(tmp_path):
    import json as _json
    from hum import wrapped
    h = tmp_path / "history.jsonl"
    t0 = 1797467129                                          # Dec 2026
    rows = [dict(id="AAAAAAAAAAA", t=t0, title="A", sub="X", duration=200),
            dict(id="BBBBBBBBBBB", t=t0 + 200, title="B", sub="Y", duration=180),   # skipped after 10 s
            dict(id="AAAAAAAAAAA", t=t0 + 210, title="A", sub="X", duration=200),
            dict(id="MMMMMMMMMMM", t=t0 + 410, title="Mix", sub="Z and W", duration=3600)]
    h.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    s = wrapped.summary(2026, str(h))
    assert s["plays"] == 3 and s["top"][0]["title"] == "A" and s["top"][0]["plays"] == 2
    assert [m["title"] for m in s["mixes"]] == ["Mix"]          # a long video: a mix, not a top song
    assert {"Z", "W"} <= {a["name"] for a in s["top_artists"]}   # "Z and W": two artists
    assert wrapped.summary(2020, str(h)) is None


def test_wrapped_measured(tmp_path):
    import json as _json
    from hum import wrapped
    h = tmp_path / "history.jsonl"
    t0 = 1797467129
    rows = [dict(id="AAAAAAAAAAA", t=t0, title="A", sub="X", duration=200),
            dict(end="AAAAAAAAAAA", t=t0, secs=50),          # paused most of the hour: 50 s played
            dict(id="BBBBBBBBBBB", t=t0 + 3600, title="B", sub="Y", duration=180),
            dict(end="BBBBBBBBBBB", t=t0 + 3600, secs=10),   # a skip
            dict(end="BBBBBBBBBBB", t=t0 + 3600, secs=30)]   # ... then more after a restart: 40 s
    h.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    s = wrapped.summary(2026, str(h))
    assert s["secs"] == 90 and s["plays"] == 2
    # measured plays (m) are never guessed from the clock: one still going (no end line) and one under a second
    # (0 s) don't count, however long until the next song; an old line without m still gets its estimate
    rows += [dict(id="CCCCCCCCCCC", t=t0 + 7200, title="C", sub="Z", duration=300, m=1),
             dict(id="DDDDDDDDDDD", t=t0 + 9000, title="D", sub="Z", duration=300, m=1),
             dict(end="DDDDDDDDDDD", t=t0 + 9000, secs=0),
             dict(id="EEEEEEEEEEE", t=t0 + 12000, title="E", sub="Z", duration=120),
             dict(id="FFFFFFFFFFF", t=t0 + 13000, title="F", sub="Z", duration=100, m=1)]
    h.write_text("\n".join(_json.dumps(r) for r in rows) + "\n")
    ps = wrapped.plays(2026, str(h))
    assert [q["id"][0] for q in ps] == ["A", "B", "E"] and ps[-1]["secs"] == 120


def test_tail_and_atomic_json(tmp_path):
    from hum import paths
    f = tmp_path / "h.jsonl"
    f.write_text("".join(f'{{"n": {k}}}\n' for k in range(5000)))
    last = paths.tail(str(f), 3, block=100)                 # (blocks smaller than the lines asked for)
    assert [l.strip() for l in last] == ['{"n": 4997}', '{"n": 4998}', '{"n": 4999}']
    assert paths.tail(str(tmp_path / "none"), 3) == []
    paths.write_json(str(tmp_path / "x.json"), {"a": 1})
    assert (tmp_path / "x.json").read_text() == '{"a": 1}' and not list(tmp_path.glob("*.tmp"))


def test_cover_lookup_not_retried_offline(monkeypatch, tmp_path):
    from hum import art
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    calls = []

    def down(*a, **k):
        calls.append(1)
        raise OSError("offline")
    monkeypatch.setattr(art.urllib.request, "urlopen", down)
    art._missed.clear(), art._best.clear()
    assert art.fetch("ZZZZZZZZZZZ") is None
    n = len(calls)
    assert art.fetch("ZZZZZZZZZZZ") is None and art.best_url("ZZZZZZZZZZZ").endswith("mqdefault.jpg")
    assert len(calls) == n                                   # no second round of requests within 2 minutes


def test_companion_protocol_old_and_new_apps():
    """Apps that said hello get lyric lines and states with the line; older apps get neither (they took any
    line with "lyric" for a lyric line, so a state carrying it froze their widget)."""
    import asyncio as _a
    import json as _json
    from hum import daemon

    class W:
        def __init__(self):
            self.out = []

        def write(self, b):
            self.out.append(_json.loads(b))

        async def drain(self):
            pass

    d = daemon.Daemon.__new__(daemon.Daemon)
    new, old = W(), W()
    d.companions, d.caps = {new, old}, {new: {"cmd": "hello", "lyrics": True}}

    async def go():
        await d.push(dict(playing=True, title="T", lyric="la"))
        await d.push(dict(lyric="la la", vid="AAAAAAAAAAA"), need="lyrics")
        await d.push(dict(toast="saved"))
    _a.run(go())
    assert new.out == [dict(playing=True, title="T", lyric="la"), dict(lyric="la la", vid="AAAAAAAAAAA"), dict(toast="saved")]
    assert old.out == [dict(playing=True, title="T"), dict(toast="saved")]


def test_to_save_counts_each_unsaved_song_once(tmp_path, monkeypatch):
    from hum import download as d
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "Chan - Song.opus").write_bytes(b"x")
    d.save_index({"AAAAAAAAAAA": "Chan - Song.opus"})
    cfg = {"download_dir": str(tmp_path)}
    assert d.to_save(["AAAAAAAAAAA", "BBBBBBBBBBB", None, "BBBBBBBBBBB", "CCCCCCCCCCC"], cfg) == ["BBBBBBBBBBB", "CCCCCCCCCCC"]


def test_chapter_loop_refit_when_the_length_comes():
    from hum import chapters
    early = chapters.parse([{"time": 0, "title": "a"}, {"time": 100, "title": "b"}], None)   # length not known yet
    a, b = chapters.span(early, 1)
    assert b - a == 0.5                                       # the half-second loop that needed fixing
    later = chapters.parse([{"time": 0, "title": "a"}, {"time": 100, "title": "b"}], 300)
    assert chapters.refit(later, 1, a, b) == [["set_property", "ab-loop-b", chapters.span(later, 1)[1]]]
    assert chapters.refit(later, 0, a, b) == []               # a loop over another chapter: left alone
    assert chapters.refit(later, 1, a, chapters.span(later, 1)[1]) == []   # right already


def test_wrapped_month_and_the_month_before(tmp_path):
    import datetime as dt, json
    from hum import wrapped
    h = tmp_path / "history.jsonl"
    def at(y, m, d): return int(dt.datetime(y, m, d, 12).timestamp())
    rows = [dict(id="a", t=at(2026, 11, 3), title="A", sub="X", duration=200), dict(end="a", t=at(2026, 11, 3), secs=100),
            dict(id="b", t=at(2026, 12, 2), title="B", sub="Y", duration=200), dict(end="b", t=at(2026, 12, 2), secs=150),
            dict(id="a", t=at(2026, 12, 5), title="A", sub="X", duration=200), dict(end="a", t=at(2026, 12, 5), secs=50)]
    h.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s = wrapped.summary(2026, str(h), 12)
    assert s["label"] == "December 2026" and s["plays"] == 2 and s["secs"] == 200 and s["before"] == 100
    assert wrapped.versus(s) == "100% more than November"
    assert wrapped.summary(2026, str(h), 11)["before"] == 0          # nothing in October: no comparison line
    assert "December 2026" in str(wrapped.text(s))
    assert wrapped.summary(2026, str(h))["label"] == "2026" and wrapped.summary(2026, str(h))["plays"] == 3


def test_convert_opus_to_m4a_keeps_tags_and_chapters(tmp_path, monkeypatch):
    import shutil, subprocess
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    import mutagen
    from mutagen.mp4 import MP4
    from hum import download
    music = tmp_path / "music"
    music.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    src = music / "A - Mix.opus"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=6", "-c:a", "libopus", str(src)], check=True)
    f = mutagen.File(str(src))
    f["title"], f["artist"], f["comment"] = ["Mix"], ["A"], ["https://www.youtube.com/watch?v=MIXMIXMIX01"]
    f["lyrics"] = ["[00:01.00]hello"]
    f["CHAPTER001"], f["CHAPTER001NAME"] = ["00:00:00.000"], ["One = 1"]
    f["CHAPTER002"], f["CHAPTER002NAME"] = ["00:00:03.000"], ["Two; 2"]
    f.save()
    mine = music / "my recording.opus"                 # not saved by hum (no YouTube link): left alone
    shutil.copy(src, mine)
    g = mutagen.File(str(mine))
    g["comment"], g["genre"] = ["recorded at home"], ["Folk"]
    g.save()
    cfg = dict(download_dir=str(music))
    assert download.convert(cfg, say=lambda *_: None) == (1, 0)
    assert mine.exists() and not (music / "my recording.m4a").exists()
    out = music / "A - Mix.m4a"
    assert not src.exists() and out.exists()
    m = MP4(str(out))
    assert m["\xa9nam"] == ["Mix"] and m["\xa9lyr"] == ["[00:01.00]hello"]
    assert download.load_index(cfg) == {"MIXMIXMIX01": "A - Mix.m4a"}
    ch = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout
    assert "One = 1" in ch and "Two; 2" in ch


def test_http_helpers_offline(monkeypatch):
    """SponsorBlock, oEmbed and lyrics go through urllib.request (imported inside them): a faked urlopen must be
    reached and its JSON used. (0.4.21 broke these with a local `import urllib.request` that shadowed urllib.)"""
    import io
    import json
    import urllib.request
    vid = "u7K72X4eo_s"
    replies = {
        "sponsor.ajay.app": [dict(videoID=vid, segments=[dict(segment=[10.0, 20.0], category="music_offtopic")])],
        "oembed": dict(title="A Song", author_name="Band - Topic"),
    }

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

    def fake(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        key = next(k for k in replies if k in url)
        return Reply(json.dumps(replies[key]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert yt.sponsor_segments(vid) == [dict(start=10.0, end=20.0, category="music_offtopic")]
    o = yt.oembed(vid)
    assert (o["title"], o["sub"]) == ("A Song", "Band")


def test_companion_pairing(tmp_path, monkeypatch):
    """Port 47811 is open to every app on the phone: only an app that proves it holds the key (HMAC of hum's nonce)
    is let in, and hum proves itself back; a wrong or missing answer gets no state and no say."""
    import asyncio as _a
    import json as _json
    from hum import control, daemon
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    key = control.companion_key()
    assert key == control.companion_key() and len(key) == 64            # made once, then kept
    assert oct(os.stat(tmp_path / "hum" / "companion.key").st_mode & 0o777) == "0o600"

    class W:
        def __init__(self):
            self.out, self.closed = [], False

        def write(self, b):
            self.out.append(_json.loads(b))

        async def drain(self):
            pass

        def close(self):
            self.closed = True

    class R:
        def __init__(self, w, answer):
            self.w, self.answer = w, answer

        async def readline(self):
            return (_json.dumps(self.answer(self.w.out[0]["challenge"])) + "\n").encode() if self.answer else b""

    def fresh():
        d = daemon.Daemon.__new__(daemon.Daemon)
        d.ckey, d.old_app, d.companions, d.caps = key, [-1e9, -1e9], set(), {}
        return d

    good = lambda n: dict(cmd="hello", lyrics=True, nonce="abc", mac=control.companion_mac(key, "app", n))
    bad = lambda n: dict(cmd="hello", nonce="abc", mac=control.companion_mac("0" * 64, "app", n))
    for answer in (None, bad):
        d, w = fresh(), W()
        _a.run(d.companion_conn(R(w, answer), w))
        assert w.closed and not d.companions and len(w.out) == 1 and "playing" not in w.out[0]
    d, w = fresh(), W()
    hello = _a.run(d.pair(R(w, good), w))
    assert hello["lyrics"] is True
    assert w.out[1] == dict(auth=control.companion_mac(key, "hum", "abc"))
    assert w.out[0]["lyric"] == ""                     # an old app reads the challenge as an empty lyric line


@pytest.mark.parametrize("name,out,ok", [
    ("node", "v26.15.1", True), ("node", "v18.19.0", False),
    ("deno", "deno 2.9.9 (stable, release, aarch64)\nv8 14.1", True), ("deno", "deno 2.1.0", False),
    ("bun", "1.4.5", False), ("bun", "1.3.2", True),
    ("quickjs", "QuickJS-ng version 0.18.0", True), ("quickjs", "QuickJS-ng version 0.10.1", False),
    ("quickjs", "QuickJS version 2025-09-13", True), ("quickjs", "QuickJS version 2024-01-13", False),
    ("node", "", None),
])
def test_js_engine_versions(name, out, ok):
    assert yt._js_ok(name, out) is ok


def test_deleted_songs_stay_deleted(tmp_path, monkeypatch):
    """A song you delete goes on the unsaved list (auto-save leaves it be); a chapter doesn't; saving by hand clears it."""
    from hum import download
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    music = tmp_path / "music"
    music.mkdir()
    cfg = dict(download_dir=str(music))
    (music / "A - Song.m4a").write_bytes(b"x")
    (music / "A - Mix [1].m4a").write_bytes(b"x")
    download.save_index({"AAAAAAAAAAA": "A - Song.m4a", "BBBBBBBBBBB@60": "A - Mix [1].m4a"})
    download.delete("AAAAAAAAAAA", cfg)
    download.delete("BBBBBBBBBBB@60", cfg)
    assert download.unsaved() == {"AAAAAAAAAAA"} and not list(music.iterdir())
    download.mark_unsaved("AAAAAAAAAAA", False)
    assert download.unsaved() == set()


@pytest.mark.parametrize("url,key", [
    ("https://www.youtube.com/watch?v=u7K72X4eo_s", "u7K72X4eo_s"),
    ("https://www.youtube.com/watch?v=u7K72X4eo_s&t=125", "u7K72X4eo_s@125"),
    ("https://youtu.be/u7K72X4eo_s", "u7K72X4eo_s"),
    ("https://www.youtube.com/watch?list=PL1&v=u7K72X4eo_s", "u7K72X4eo_s"),
    ("https://example.com/x?v=u7K72X4eo_s", None),           # not YouTube
    ("https://www.youtube.com/watch?v=u7K72X4eo_sXX", None),   # not an exact id
    ("recorded at home", None),
])
def test_saved_file_link(url, key):
    from hum import download
    assert download.key_of_url(url) == key


def test_look_ahead(tmp_path, monkeypatch):
    """mpv's yt-dlp is a shim that asks the daemon: the daemon runs the real one with the hook's own arguments,
    once per song (the one looked up ahead is the one mpv then gets), keeps the answer, and forgets a link whose
    stream failed; with no daemon, the shim runs the real yt-dlp itself."""
    import asyncio as _a
    from hum import resolve
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    log = tmp_path / "runs"
    real = tmp_path / "yt-dlp"
    real.write_text(f"#!/bin/sh\necho \"$*\" >> '{log}'\necho '{{\"url\": \"'\"$*\"'\"}}'\n")
    real.chmod(0o700)
    hook = ["--no-warnings", "-J", "--format", "bestaudio/best", "--no-playlist", "--"]
    a, b = "https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb"
    assert resolve.url_of(hook + [a]) == a and resolve.url_of(["--exec", "x", a]) is None

    def shim(args):
        r = resolve.Resolver(str(real))
        return subprocess.run([r.wrapper(), *args], capture_output=True, text=True)

    async def scenario():
        r = resolve.Resolver(str(real))
        server = await r.serve()
        assert oct(os.stat(r.sock).st_mode & 0o777) == "0o600"
        out = await _a.to_thread(shim, hook + [a])                 # mpv asks for song A: one run
        assert out.returncode == 0 and a in out.stdout
        await r.ahead(b)                                           # B looked up while A plays
        out = await _a.to_thread(shim, hook + [b])                 # mpv asks for B: no new run
        assert out.returncode == 0 and b in out.stdout
        assert r.ahead(b) is None                                  # (and not looked up twice)
        r.forget(b)                                                # B's stream failed: its retry runs again
        await _a.to_thread(shim, hook + [b])
        out = await _a.to_thread(shim, ["--version"])              # not the hook's question: the real one runs
        assert out.returncode == 0
        server.close()
        await server.wait_closed()                                 # (which takes the socket away too)
        out = await _a.to_thread(shim, hook + [a])                 # no daemon: the real one runs
        assert out.returncode == 0 and a in out.stdout

    _a.run(scenario())
    assert [x.split()[-1] for x in log.read_text().splitlines()] == [a, b, b, "--version", a]


def test_retry_only_before_sound(monkeypatch):
    """A song whose stream fails to open gets one more try; one that dropped after it started doesn't (it would
    start again from 0:00), and neither does one already retried."""
    from hum import daemon
    d = daemon.Daemon.__new__(daemon.Daemon)
    d.retried, d.loading, tried = set(), [None, None], []
    d.sleep = None
    d.spawn = lambda coro: (coro.__name__ == "retry_entry" and tried.append(1), coro.close())
    bad = dict(event="end-file", reason="error", file_error="loading failed", playlist_entry_id=7)
    d.on_restart(dict(event="start-file", playlist_entry_id=7))
    d.on_end_file(bad)
    d.on_end_file(bad)                                             # (only once)
    assert tried == [1]
    d.on_restart(dict(event="start-file", playlist_entry_id=8))
    d.loading[1] = True                                            # it made a sound, then dropped
    d.on_end_file(dict(bad, playlist_entry_id=8))
    assert tried == [1]
    import threading as _t
    d.resolver, d.listen, d.tick = None, None, _t.Event()

    async def nothing():
        pass
    d.broadcast = nothing
    d.on_restart(dict(event="start-file", playlist_entry_id=9))     # a dead link: mpv says "restarted", then
    d.on_restart(dict(event="playback-restart"))                    # that nothing played
    d.look_ahead = lambda: None
    d.on_end_file(dict(bad, playlist_entry_id=9, file_error="no audio or video data played"))
    assert tried == [1, 1]


def test_skipped_lookup_stops(tmp_path, monkeypatch):
    """mpv kills the shim when a song is skipped mid-lookup: the daemon then stops that yt-dlp, unless it is the
    look-ahead's own (wanted next anyway)."""
    import asyncio as _a
    import signal
    import tempfile
    from hum import resolve
    monkeypatch.setenv("XDG_STATE_HOME", tempfile.mkdtemp(prefix="h"))      # (a socket path has ~100 bytes)
    real = tmp_path / "yt-dlp"
    real.write_text(f"#!/bin/sh\necho $$ > '{tmp_path}/pid-'\"$(echo \"$*\" | tr -dc a-c | tail -c 1)\"\nexec sleep 30\n")
    real.chmod(0o700)
    hook = ["-J", "--"]
    a, b = "https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://www.youtube.com/watch?v=bbbbbbbbbbb"

    def alive(name):
        try:
            os.kill(int((tmp_path / name).read_text()), 0)
            return True
        except (OSError, ValueError):
            return False

    async def scenario():
        r = resolve.Resolver(str(real))
        server = await r.serve()
        r.last = hook + [a]
        for url in (a, b):
            if url == b:
                r.ahead(b)                                         # b: the look-ahead started it
            p = subprocess.Popen([r.wrapper(), *hook, url])
            for _ in range(50):
                await _a.sleep(0.1)
                if (tmp_path / ("pid-" + url[-1])).exists():
                    break
            p.send_signal(signal.SIGKILL)                          # the song is skipped: mpv kills the shim
            p.wait()
            await _a.sleep(0.5)
        assert not alive("pid-a") and alive("pid-b")
        for t in list(r.busy.values()):
            t.cancel()
        await _a.sleep(0.3)
        server.close()
        await server.wait_closed()
        assert not alive("pid-b")

    _a.run(scenario())


def test_account_cookies(tmp_path, monkeypatch):
    """Signing in takes a YouTube session's cookies from whatever was pasted (headers, cURL, cookies.txt, the bare
    header) and keeps them owner-only; without the signing cookie there is no sign-in."""
    from hum import account
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    want = "SID=s1; __Secure-3PAPISID=abc/def"
    headers = "GET /browse HTTP/2\nHost: music.youtube.com\nX-Goog-AuthUser: 1\nCookie: SID=s1; __Secure-3PAPISID=abc/def\n"
    curl = "curl 'https://music.youtube.com/youtubei/v1/browse' -H 'x-goog-authuser: 0' -H 'cookie: SID=s1; __Secure-3PAPISID=abc/def'"
    jar = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\ts1\n" \
          "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PAPISID\tabc/def\n.google.com\tTRUE\t/\tTRUE\t0\tNID\tx\n"
    assert account.from_text(headers) == (want, "1")
    assert account.from_text(curl) == (want, "0")
    assert account.from_text(jar) == (want, "0")
    assert account.from_text(want) == (want, "0")
    assert account.from_text("SID=s1; HSID=x") is None and account.from_text("") is None
    monkeypatch.setattr(account, "who", lambda c, u="0": ("Someone", "@someone"))
    a = account.sign_in(want, "0", "paste")
    assert a["name"] == "Someone" and account.load()["cookie"] == want
    assert oct(os.stat(account.path()).st_mode & 0o777) == "0o600"
    h = account.headers(want)
    from ytmusicapi.auth.auth_parse import determine_auth_type
    from ytmusicapi.auth.types import AuthType
    assert determine_auth_type(h) == AuthType.BROWSER            # ytmusicapi signs these itself
    assert account.logout() and not account.signed_in() and not account.logout()


def test_mpv_hangup_is_quiet():
    """mpv dropping the socket mid-command: every caller gets MpvError, and asyncio logs nothing."""
    import asyncio
    import gc
    import tempfile

    async def go():
        p = os.path.join(tempfile.mkdtemp(), "s")

        async def srv(r, w):
            try:
                await r.readline()
            finally:
                w.transport.abort()

        server = await asyncio.start_unix_server(srv, p, limit=1 << 20)
        seen, errs = [], set()
        asyncio.get_running_loop().set_exception_handler(lambda loop, ctx: seen.append(ctx["message"]))
        c = await mpv.AsyncClient(p).connect()

        async def call():
            try:
                await c.command("get_property", "x" * 100000)
            except Exception as e:
                errs.add(type(e))

        for _ in range(20):
            await asyncio.gather(*(call() for _ in range(10)))
        gc.collect()
        await asyncio.sleep(0.1)
        server.close()
        return errs, seen

    errs, seen = asyncio.run(go())
    assert errs == {mpv.MpvError}
    assert seen == []


def test_likes_mix():
    """Radio from your likes: liked songs (one in three) between the radios of liked seeds; nothing to avoid, no repeats."""
    import random
    liked = [dict(id=f"L{i:010d}", title=f"liked {i}") for i in range(30)]
    asked = []

    def radio_of(vid):
        asked.append(vid)
        return [dict(id=f"R{vid[-6:]}{k:04d}", title="like it") for k in range(8)] + [liked[0]]   # (a radio can hold a liked song)

    avoid = {liked[1]["id"], liked[2]["id"]}
    out = yt.likes_mix(liked, 10, avoid, radio_of=radio_of, rnd=random.Random(1))
    ids = [i["id"] for i in out]
    assert len(out) == 10 and len(set(ids)) == 10 and not avoid & set(ids)
    assert len(asked) == 2 and not set(asked) & set(ids)        # two seeds: their radios are queued, not the seeds
    own = [i for i in ids if i.startswith("L")]
    assert 3 <= len(own) <= 5                                   # a mix, not just your likes again
    assert yt.likes_mix([], 10, radio_of=radio_of) == []
    assert len(yt.likes_mix(liked[:3], 10, radio_of=lambda v: [])) == 1   # no radio: just the liked songs left


def test_library_tab_fits():
    from hum.tui import TABS, Tabs
    assert ("library", "library") in TABS
    for w in (49, 50, 58, 64):
        badge, numbers, gap, labels = Tabs().layout_for(w)
        assert sum(map(len, labels)) + len(TABS) * (2 + gap) <= w, w


def test_tab_labels_shorten_only_as_needed():
    from hum.tui import Tabs
    assert Tabs().layout_for(58)[3] == ["search", "queue", "now", "lyrics", "past", "chap", "saved", "library"]
    assert Tabs().layout_for(49)[3][0] == "find"


def test_widget_like_and_yours(monkeypatch):
    """The ♥ toggles the song playing (like, then take it back); a YOURS tap plays a playlist; odd ids are refused."""
    import asyncio
    from hum import account, daemon
    rated, queued = [], []
    monkeypatch.setattr(account, "signed_in", lambda: True)
    monkeypatch.setattr(yt, "rate", lambda v, how: rated.append((v, how)))
    monkeypatch.setattr(yt, "playlist", lambda i: dict(playable=["AAAAAAAAAAA"], sections=[dict(items=[
        dict(type="video", id="AAAAAAAAAAA", title="a"), dict(type="video", id="BBBBBBBBBBB", title="not playable")])]))

    async def aenqueue(c, items, mode):
        queued.append(([i["id"] for i in items], mode))

    monkeypatch.setattr(daemon.mpv, "aenqueue", aenqueue)

    class C:
        async def command(self, *a):
            pass

    async def go():
        d = daemon.Daemon()
        d.c, d.vid = C(), "VVVVVVVVVVV"

        async def nothing(*a, **k):
            return {}
        d.broadcast, d.meta, d.push = nothing, nothing, nothing
        await d.like_toggle()
        assert "VVVVVVVVVVV" in d.liked_ids
        await d.like_toggle()
        assert "VVVVVVVVVVV" not in d.liked_ids
        await d.play_yours("playlist", "PLx_1")
        await d.play_yours("playlist", "../etc")
        await d.play_yours("artist", "UCx")

    asyncio.run(go())
    assert rated == [("VVVVVVVVVVV", "like"), ("VVVVVVVVVVV", "none")]
    assert queued == [(["AAAAAAAAAAA"], "replace")]
