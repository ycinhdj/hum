"""Offline tests: nothing here talks to YouTube (CI runners get rate-limited)."""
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
