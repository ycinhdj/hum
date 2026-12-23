"""What hum's commands need of the daemon: start it, find it, stop it (kept light: no asyncio, no rich,
so `hum status` and friends start quickly)."""
import fcntl
import hashlib
import hmac
import os
import secrets
import shutil
import subprocess
import sys
import time

from . import config, mpv, paths, yt


def ytdlp_path():
    """The yt-dlp that belongs to this Python (an installed hum lives in a venv, off PATH), else PATH's."""
    own = os.path.join(os.path.dirname(sys.executable), "yt-dlp")
    return own if os.access(own, os.X_OK) else (shutil.which("yt-dlp") or "yt-dlp")


def _mpv_has(option):
    """Does this mpv know an option? (Asked once, when the daemon starts it.)"""
    try:
        out = subprocess.run(["mpv", "--no-config", "--list-options"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return f"--{option} " in out


def mpv_args(sock, ytdl=None):
    """ytdl: what mpv runs as yt-dlp (the daemon's look-ahead wrapper), else the real one."""
    c = config.load()
    # mpv 0.40+ opens the desktop's clipboard (Wayland/X11) as it starts, even idle with no video; hum never uses it,
    # and under a broken compositor (WSLg's weston crashing) mpv hangs there before its socket: so, none
    quiet = ["--clipboard-backends-clr"] if _mpv_has("clipboard-backends") else []
    return ["mpv", "--idle=yes", "--no-video", "--no-terminal", "--force-window=no",
            f"--input-ipc-server={sock}",
            f"--script-opts-append=ytdl_hook-ytdl_path={ytdl or ytdlp_path()}",
            "--ytdl-format=bestaudio/best",
            f"--ytdl-raw-options-append=js-runtimes={yt.js_runtime()}",
            # (no --prefetch-playlist: for a YouTube link it fetched the watch *page*, not the audio; the daemon
            # looks the next song up itself, and a saved one opens at once)
            "--cache=yes", "--demuxer-max-bytes=64MiB",
            f"--volume={saved_volume(c['volume'])}", "--volume-max=130",
            f"--log-file={paths.state('mpv.log')}",
            f"--script={os.path.join(os.path.dirname(__file__), 'assets', 'offline.lua')}",   # saved copies, not streams
            *quiet, *c["mpv_args"]]


def saved_volume(default):
    try:
        with open(paths.state("volume")) as f:
            return max(0, min(130, int(float(f.read()))))
    except (OSError, ValueError):
        return default


COMPANION = "user-data/hum/companion"                     # true while the Android companion app is connected
NOTE_ID = os.environ.get("HUM_NOTIFICATION_ID", "hum")    # the Termux:API notification (another id for tests)


def on_termux():
    return "com.termux" in os.environ.get("PREFIX", "")


def companion_key():
    """The secret hum and its Android app share (made once, readable by Termux only). The app gets it when hum
    starts it; on the socket each side only shows it knows it (an HMAC of the other's nonce), never the key."""
    f = paths.state("companion.key")
    try:
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(f) as fh:
            return fh.read().strip()
    k = secrets.token_hex(32)
    with os.fdopen(fd, "w") as fh:
        fh.write(k)
    return k


def companion_mac(key, who, nonce):
    """who: "app" (the app's answer to hum's nonce) or "hum" (hum's answer to the app's); "cover": the covers' key."""
    return hmac.new(key.encode(), f"{who}:{nonce}".encode(), hashlib.sha256).hexdigest()


def wake_companion(extra=()):
    """Ask Android to start the companion app (and hand it the pairing key). It only works while Termux is on screen
    (Android blocks activity starts from the background), so the daemon retries, and every hum command or TUI start calls this.
    extra: more intent extras (e.g. --es login start: open the app's sign-in page). True if `am` was there to ask."""
    if on_termux() and shutil.which("am"):
        subprocess.Popen(["am", "start", "-n", "com.ycinhdj.hum/.Launch", "--es", "key", companion_key(), *extra],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    return False


def running():
    try:
        mpv.Client(timeout=2).close()
        return True
    except OSError:
        return False


def ensure():
    """Start the daemon (and mpv) unless it is already up. Returns True once the socket answers."""
    if running():
        return True
    log = open(paths.state("daemon.log"), "a")
    subprocess.Popen([sys.executable, "-m", "hum", "daemon"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                     start_new_session=True, close_fds=True)
    if not mpv.wait_socket(timeout=15):
        return False
    end = time.time() + 15                                 # the daemon restores the last queue first
    while time.time() < end:
        try:
            c = mpv.Client(timeout=2)
            ready = c.get("user-data/hum/ready")
            c.close()
            if ready:
                return True
        except OSError:
            pass
        time.sleep(0.1)
    return True




def quit():
    """Stop the player: through the daemon (it saves the spot first), straight to mpv if it doesn't."""
    try:
        c = mpv.Client(timeout=3)
        c.command("script-message", "hum-quit")
        end = time.monotonic() + 3
        while time.monotonic() < end:
            time.sleep(0.1)
            c.command("get_property", "pause")             # raises once mpv is gone
        c.command("quit")                                  # (still there: an older daemon, or a stuck one)
    except (OSError, mpv.MpvError):
        pass


def wait_gone(timeout=15):
    """After `quit`: wait until the daemon has finished exiting (its lock is free), so a restart starts clean."""
    end = time.monotonic() + timeout
    with open(paths.state("daemon.lock"), "w") as lock:
        while time.monotonic() < end:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock, fcntl.LOCK_UN)
                return True
            except BlockingIOError:
                time.sleep(0.2)
    return False
