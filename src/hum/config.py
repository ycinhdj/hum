"""~/.config/hum/config.toml (every key optional)."""
import tomllib

from . import paths

DEFAULTS = dict(
    volume=70,            # start volume (0-130)
    autoplay=True,        # when the queue runs out, continue with the last track's radio
    radio_batch=10,       # tracks added per radio top-up
    autoplay_from="song", # what autoplay goes on with: "song" (the last song's radio) or "likes" (signed in: your likes)
    sponsorblock=True,    # skip non-music parts of music videos (SponsorBlock "music_offtopic")
    notification=True,    # Android media notification with lock screen controls (needs Termux:API)
    wake_lock=True,       # hold a Termux wake lock while playing, so the screen-off CPU sleep can't stall audio
    companion=True,       # talk to the hum Android companion app (real media card) when it is installed
    companion_port=47811, # its port on 127.0.0.1 (the next one serves it the covers)
    scope="music",        # default search: "music" (YouTube Music) or "video" (YouTube)
    mpv_args=[],          # extra mpv options, e.g. ["--af=loudnorm"]
    download_dir="",      # where downloads go; empty: Music/hum on the phone (Termux), else ~/Music/hum
    even_volume=False,    # level loud and quiet songs to a similar volume (`V` in the TUI, hum even on|off)
    audio_format="m4a",   # saved songs: "m4a" (AAC: plays on watches, cars, iPhones) or "best" (usually Opus)
    auto_save=3,          # a song you played this many times (30 s or more each) is saved for offline; 0: never
    widget_lyrics=True,   # the line of the lyrics being sung, on the widget (when the song has timed lyrics)
    chapter_skip=True,    # in a video with chapters, ⏭ / ⏮ go chapter by chapter (⏭ twice quickly: the next video)
    js_runtime="",        # yt-dlp's JavaScript engine: "node", "deno", "bun" or "quickjs"; empty: the first one installed
    offline=True,         # play a song from the download folder, when it is saved there, instead of streaming it
    yt_history=True,      # signed in: a song played 30 s (half of a shorter one) goes in your YouTube Music history
)


def load():
    c = dict(DEFAULTS)
    try:
        with open(paths.config("config.toml"), "rb") as f:
            c.update({k: v for k, v in tomllib.load(f).items() if k in DEFAULTS})
    except FileNotFoundError:
        pass
    return c
