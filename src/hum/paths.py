"""Where hum keeps things (XDG dirs; the mpv socket path stays short for Android's 108-byte limit)."""
import os


def _xdg(var, default):
    return os.environ.get(var) or os.path.expanduser(default)


def _dir(*p):
    os.makedirs(os.path.join(*p), exist_ok=True)
    return os.path.join(*p)


def state(*name):
    return os.path.join(_dir(_xdg("XDG_STATE_HOME", "~/.local/state"), "hum"), *name)


def cache(sub, name):
    return os.path.join(_dir(_xdg("XDG_CACHE_HOME", "~/.cache"), "hum", sub), name)


def config(*name):
    return os.path.join(_xdg("XDG_CONFIG_HOME", "~/.config"), "hum", *name)


def socket():
    return os.environ.get("HUM_SOCKET") or state("mpv.sock")
