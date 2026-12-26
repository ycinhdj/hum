<p align="center"><img src="brand/banner.svg" alt="hum" width="100%"></p>

<p align="center"><a href="https://github.com/ycinhdj/hum/actions/workflows/ci.yml"><img src="https://github.com/ycinhdj/hum/actions/workflows/ci.yml/badge.svg" alt="ci"></a> <a href="https://github.com/ycinhdj/hum/releases/latest"><img src="https://img.shields.io/github/v/release/ycinhdj/hum?color=a855f7" alt="release"></a></p>

<p align="center"><img src="docs/hero.png" alt="hum: the queue, the player and search, playing The xx's Intro" width="100%"></p>

# hum

YouTube music in your terminal. Made on Termux, and it runs on any Linux box with mpv.

- **A real player screen**: the cover, blurred and darkened, fills the background. A large cover sits on top, with the
  title, seek bar and buttons drawn over it, all tinted by an accent colour taken from the artwork (it changes with
  every song, like YouTube Music). A full-screen **lyrics** view uses the same backdrop. Everything is drawn in
  half-block pixels and is clickable.
- **Search** YouTube Music (songs, artists, albums, playlists) or plain YouTube (`ctrl+t`), with live completions. Or paste any
  YouTube / YouTube Music link: a video, playlist, album, channel or `@handle`.
- **Browse** artist pages, albums, playlists and channels; `esc` goes back.
- **Queue**: play now, play next, add, play all, reorder, shuffle the upcoming tracks, remove.
- **Radio**: `r` starts a YouTube Music radio from any song. With autoplay on (`R`), the queue never runs dry: when the
  last track starts, its radio is appended, minus anything you just heard.
- **Synced lyrics** (YouTube Music's own, then [LRCLIB](https://lrclib.net)), scrolling with the song.
- **Most replayed**: YouTube's heatmap drawn over the seek bar; `m` jumps to the peak.
- **Chapters**, for videos that have them (long mixes, albums uploaded as one video): marked on the seek bar, named
  under it, and listed in their own tab (`6` or `c`). Jump to any chapter, or **loop one**: ⟲ cycles chapter → track
  → off. Uploader numbering ("03 - …", "[12:34] …") is stripped from the names. The phone gets them too (see below).
- **Download** the song, just one chapter, or everything up next, with ⤓ (or `D`): audio only, as an **.m4a**: YouTube's own
  AAC stream (128 kbps) as it is, never re-encoded, so it plays everywhere: Galaxy and other watches, cars, iPhones
  (`audio_format = "best"` keeps YouTube's best stream instead, usually Opus at ~150 kbps; `hum convert` turns Opus
  songs saved before into .m4a, tags, covers, lyrics and chapters kept). Named "Channel - Song" or "Channel - Chapter" (" (2)" when another one has that name), in the
  phone's **Music/hum** folder (music apps see it right away). Inside: the cover, the track info (a mix's "Song - Artist" chapter is
  tagged as that song by that artist, track 7/18 of the mix) and the lyrics, synced when there are some. While it
  downloads, a ring fills around its ⤓ on the widget (with the percentage under it), and its ⤓ shows the
  percentage in the TUI; tap it again to cancel. Once saved, ⤓ becomes ✓. A chapter is cut from the whole
  download, so the next one from the same mix is instant; a whole mix keeps its chapters.
- **⏭ / ⏮ by chapter** in a long mix, everywhere (the widget, the media card, a headset, the TUI, `hum next`): ⏭ twice
  quickly goes on to the next video; while a chapter loops, the loop moves along. `chapter_skip = false` to turn it off.
- **Lyrics on the widget**: the line being sung, under the clock, for songs with timed lyrics (from the saved file when
  there is one, so offline too). `widget_lyrics = false` turns it off.
- **Even volume** (off by default): `V` in the TUI or `hum even on` levels loud and quiet songs to a similar
  loudness, slowly, so a song keeps its own dynamics; it stays on across restarts. The bar says `≈ even`.
- **Sleep timer**: tap the total time on the widget (or `z` in the TUI, `hum sleep 30`) for 15 → 30 → 60 minutes →
  the end of this song → off. It shows as a moon and the minutes left ("☾ 29m" in the TUI); a timed stop fades out over 15 s, pauses, and puts the volume back.
- **hum wrapped**: your year in music from what hum played: hours, top songs, artists and mixes, your busiest
  day and hour (`hum wrapped`; `--card` draws a picture to share, in Pictures). Only the time a song really
  played counts: paused time is left out. `hum wrapped month` (or `2026-11`) does one month, and says how it
  compares with the month before.
- **Auto-save**: a song you've played 3 times (30 s or more each) is saved for offline by itself (long mixes
  aren't). `auto_save = 0` turns it off, another number changes the count.
- **Offline**: a song you saved plays from Music/hum instead of streaming (the one playing moves to its file as
  soon as it is saved, at the same spot): it starts at once, costs no data and
  works with no connection (the TUI's bar says `✓ offline`, the widget shows a small pin by the clock). Save a
  whole album or playlist for the road: queue it, then **⤓ N** on the widget's Up next (N: the songs left to save) (or `D` › everything
  up next, or `hum download queue`): what plays from now on, the saved songs skipped; a tap on "STOP 3/12" stops it. Set
  `offline = false` to always stream. The TUI's **saved** tab (`7`) and the widget's **SAVED** list show it all: a
  saved song plays your saved songs from there (an offline playlist), a saved chapter plays its mix from there, and
  in the TUI `x` twice deletes one. Their lyrics come from the files too, so they show with no connection.
- **Your YouTube Music account** (optional): `hum login` signs in. On the phone, the hum app opens Google's own
  sign-in page; on a computer, hum takes the session from your browser (`hum login firefox`, or `chrome`, `brave`…;
  `hum login paste` takes copied request headers). Then the TUI's home is your own, its **library** tab (`8`) has
  your playlists, liked songs, albums and the artists you follow (`hum liked`, `hum playlists` and `hum home` list
  them in a shell), `l` in the TUI (or `hum like`, `hum dislike`, `hum unlike`) rates the song, and what you play
  (30 s or more) goes in your YouTube Music history, so its recommendations learn from it (`yt_history = false`
  stops that). hum asks for no password: it keeps only the session cookies, in `~/.local/state/hum/account.json`
  (readable by you alone), renews them quietly when YouTube stops taking them, and `hum logout` deletes them.
- **Radio from your likes** (signed in): `hum radio likes`, or its row at the top of the library, plays your liked
  songs mixed with songs like them. `hum autoplay likes` (or `R` in the TUI, until it says "your likes") keeps any queue going that way
  when it runs out; `autoplay_from = "likes"` makes that the default.
- **SponsorBlock**: skips the non-music parts of music videos (intros, talking). The lookup sends only a 4-character
  hash prefix, never the video id.
- **Keeps playing** when you close it: playback lives in a background mpv. Quit and reopen, or drive it from the shell.
  The queue and position survive restarts, and even a phone reboot.
- **Android**: with the small companion app (`android/`, built on the phone by `android/build.sh`), hum is a real
  Android media session. You get the system media card with the cover, a seek bar and hum's ∞ (radio autoplay) and ⟲
  (repeat) buttons, plus lock-screen, Bluetooth headset and watch controls, and a **home-screen widget** that shows the
  queue or the chapters. Without the app, hum falls back to a Termux:API notification: a drawn card with the cover,
  progress, heatmap and chapter ticks, and buttons. It also holds a wake lock while playing, and reopens the audio output when Bluetooth or
  headphones come and go.

<p align="center"><img src="docs/chapters.png" alt="the chapters tab looping Turquoise Hexagon Sun, and the player with the chapter ticks on its seek bar" width="80%"></p>

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/ycinhdj/hum/main/install.sh | sh
```

One command, on Termux (aarch64, arm, x86_64, i686) and desktop Linux:

- **Termux:** installs `mpv`, `nodejs`, `python-pillow` and `termux-api` with `pkg` when they're missing. It also opens the
  Android installer for the companion app (one tap). Install the Termux:API app from F-Droid too, for the wake lock.
- **Linux:** needs `mpv` and Python 3.11+ (with `venv`), and `ffmpeg` for downloads. YouTube's challenges need a JavaScript engine yt-dlp supports (node 22+, deno 2.3+, bun 1.2.11–1.3.14, QuickJS-ng 0.12+): when there is none (your distro's node is often older, and ignored), the installer adds deno to hum's own folder. If one is missing, the installer says what to install.
- **Either way:** hum goes into its own virtualenv (`~/.local/share/hum`), checked against the release's `SHA256SUMS`.

`hum update` updates hum, yt-dlp and the companion app. Options:
`… | sh -s -- --version 0.2.0`, `--no-app`, `--uninstall`.

## Use

```sh
hum                          # the player
hum play daft punk one more time
hum play https://youtu.be/…  # or any YouTube link
hum add portishead roads     # end of the queue
hum next-up teardrop         # right after this song
hum radio                    # radio from what is playing
hum toggle | next | prev | stop | status | queue
hum vol +5 | seek -10 | autoplay off
hum chapters                 # list them (▶ playing, ⟲ looping)
hum chapter 5 | next | prev  # jump
hum loop chapter | track | off
hum download                 # save the song to Music/hum (best audio, cover, tags, lyrics)
hum download chapter [N]     # just this chapter (or chapter N)
hum download queue           # every song up next (again: stop)
hum sleep 30                 # pause in 30 minutes, fading out (song: at the end of this one; off)
hum wrapped --card           # your year in music, and a picture of it
hum wrapped month            # this month (2026-11: that one), against the month before
hum quit                     # stop the music and the background player
```

### Keys

| | |
|---|---|
| `space` | play / pause |
| `.` `,` | next / previous; in a mix, the next / previous chapter (`.` twice quickly: the next video) |
| `]` `[` | the next / previous video, past the chapters |
| `←` `→` | seek 10 s |
| `+` `-` | volume |
| `/` | search (`ctrl+t` switches YouTube Music / YouTube) |
| `tab`, `1`–`8` | search · queue · now · lyrics · history · chapters · saved · library |
| `enter` | play now, as a new queue: a song with its radio behind it, or (in an album or playlist) that list from this song; on an album, artist or playlist: open it |
| `n` / `a` | play next / add to the queue (works on albums and playlists too) |
| `P` / `A` | play all / add all from the page |
| `r` / `R` | radio from the song / autoplay: the last song's radio → your likes (signed in) → off |
| `c` · `L` · `m` | chapters tab · loop: chapter → track → off · jump to the most replayed part |
| `D` | download: this song, this chapter, or everything up next |
| `V` | even volume on / off |
| `z` | sleep timer: 15 → 30 → 60 min → the end of this song → off |
| `7` | saved: what is in Music/hum (`enter` play, `P` play all saved songs offline, `x` twice: delete) |
| `8` | library (signed in): your playlists, liked songs, albums and artists; the radio from your likes; `u` refresh |
| `l` | like the song playing (signed in) |
| chapters: `enter` `l` `d` | play the chapter · loop it (again to stop) · download it; a tap on its ⟲ or ⤓ does the same |
| queue: `d` `J` `K` `s` `C` | remove · move down / up · shuffle upcoming · clear |
| `q` / `Q` | close (music keeps playing) / stop everything |

The mouse works too: click tabs, rows and the seek bar; click the chapter name to open the chapters.

## Android companion app

<p align="center"><img src="docs/widget.png" alt="the hum widget: Last Resort by Papa Roach with its radio up next (1 / 26), the time played and the total, ⤓ to save it and SAVE ALL for everything up next" width="360">&nbsp;&nbsp;<img src="docs/widget-chapters.png" alt="the hum widget on its Chapters tab: a long mix at chapter 14 of 40, each chapter with its start time and a loop button" width="360"></p>
<p align="center"><img src="docs/android-card.png" alt="hum as the Android media card: cover, seek bar, and the ∞ autoplay and ⟲ repeat buttons" width="460"></p>

**The widget** changes with its size. At 1×1 it shows the cover with a play button. At 2×2 the cover fills it, with the
title (in a video with chapters: the chapter playing, and "14/40"). At 4×1 it is one row with the controls. At 4×2 it is a player card. Taller, it adds the **Up next** list with
thumbnails (tap a song to play it), and a **Chapters** tab when the video has them. Everything is tinted with the cover's colour. The buttons are ∞ (radio autoplay),
previous, play, next and ⟲ (repeat), as in the terminal, and a title or artist too long for the space scrolls.
Long-press it, then **Settings**, to pick the background (the blurred cover, dark, or the cover's colour), its
opacity, and whether to use the cover's colour at all. When hum isn't running, it keeps the last song; a tap on it
opens Termux.

**Chapters on the phone.** When a video has chapters, the media card shows the chapter's name, with "5/12 · the video"
after it, and its ⟲ button cycles chapter → track → off. The widget gets a **Chapters** tab next to **Up next**:
tap a chapter to play it, its ⟲ to loop it, or its ⤓ to download it; the ⤓ beside the title, at the top, downloads
the song. Under the controls: the time played, the bar and the total. A second notification, **Chapters**, sits under the media card: a bar
of every chapter in proportion (tap one to jump to it), the cover, and previous / loop / next / download chapter
buttons. A toast says when a download is saved.
Android 13+ asks once for the permission to show it; the media card itself doesn't need it.

Tip: on One UI, swiping the media card away while **playing** pauses the music; swiping it while **paused** hides
the card. Press play (from the TUI, `hum toggle`, the widget or a headset) and it comes back.

Termux can't register a media session, so `android/` holds a tiny app (plain Java, no Gradle) that can.
The daemon serves line-JSON state on `127.0.0.1:47811` and launches the app with `am start`. The app mirrors that
state into a `MediaSession` and the widget, and sends button presses back. Covers come from hum's own cache over
localhost, so each one is downloaded once. Releases ship it signed, and the installer installs it.
To build it yourself (on the phone: `pkg install openjdk-21 aapt2 d8 apksigner`, plus an `android.jar`):
`bash android/build.sh`.

## Releases

`scripts/release.sh X.Y.Z` bumps the version, then tags and pushes. GitHub Actions then runs the tests on Python
3.11–3.14, lint, and the installer end to end in real Termux on all four architectures. Finally it publishes the wheel,
the signed companion APK and `SHA256SUMS`.

## Config

`~/.config/hum/config.toml`, every key optional:

```toml
volume = 70            # first-run volume (after that, the last one is kept)
autoplay = true        # radio top-up when the queue runs out
radio_batch = 10
autoplay_from = "song" # what autoplay goes on with: the last song's radio, or "likes" (signed in)
sponsorblock = true
notification = true    # Android media notification
wake_lock = true
companion = true       # use the Android companion app when installed
scope = "music"        # or "video"
mpv_args = []          # e.g. ["--af=loudnorm"]
download_dir = ""      # default: Music/hum on the phone, ~/Music/hum elsewhere
offline = true         # play saved songs from the download folder instead of streaming them
js_runtime = ""        # yt-dlp's JavaScript engine: node, deno, bun or quickjs; empty: the first one installed
chapter_skip = true    # ⏭ / ⏮ go chapter by chapter in a video that has chapters
even_volume = false    # level loud and quiet songs (V in the TUI switches it, and that choice is kept)
widget_lyrics = true   # the line being sung, on the widget
auto_save = 3          # save a song for offline once you've played it this many times (0: never)
audio_format = "m4a"   # saved songs: m4a (AAC, plays on watches and cars) or best (usually Opus)
yt_history = true      # signed in: songs you play go in your YouTube Music history
```

## How it works

`hum daemon` (started on demand) runs `mpv --idle` with a JSON IPC socket at `~/.local/state/hum/mpv.sock`. mpv's
playlist **is** the queue, and track metadata lives in mpv's `user-data/hum/meta`, so the TUI, the CLI and the
notification buttons all talk to the same player. The daemon watches it for radio top-ups, SponsorBlock skips, history
(`history.jsonl`), the notification and saving the queue. YouTube Music lookups use
[ytmusicapi](https://github.com/sigma67/ytmusicapi), and streams go through mpv's yt-dlp hook.

The YouTube layer is ported from pi-eq, a Raspberry Pi music hub.
