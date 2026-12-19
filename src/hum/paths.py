"""Where hum keeps things (XDG dirs; the mpv socket path stays short for Android's 108-byte limit)."""
import json
import os
import threading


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


def write_json(path, obj):
    """Write JSON so a reader never sees half a file (a temp file, then a rename; unique per writer)."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def tail(path, n, block=65536):
    """The last n lines of a text file, read from its end (history.jsonl only grows)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            end = pos = f.tell()
            data = b""
            while pos > 0 and data.count(b"\n") <= n:
                pos = max(0, pos - block)
                f.seek(pos)
                data = f.read(end - pos)
    except FileNotFoundError:
        return []
    lines = data.decode("utf-8", "replace").splitlines(True)
    if pos > 0:
        lines = lines[1:]                       # (cut in the middle)
    return lines[-n:]
