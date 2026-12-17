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
