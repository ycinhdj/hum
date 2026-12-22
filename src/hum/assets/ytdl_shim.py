"""mpv's ytdl_hook runs this in place of yt-dlp (hum points ytdl_hook-ytdl_path at a wrapper that runs it).

It asks hum's daemon (resolve.py), which has usually looked this song up already, while the one before it played.
When the daemon can't answer, it runs the real yt-dlp with the same arguments, as if it weren't there.
Standard library only (run with -I -S: it starts in a few hundredths of a second).

    python -I -S ytdl_shim.py SOCKET REAL_YTDLP  <yt-dlp's arguments, as ytdl_hook gives them>
"""
import json
import os
import socket
import sys


def main():
    sock, real, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(2)
        s.connect(sock)
        s.settimeout(180)                                  # (a cold lookup takes a few seconds; a stuck one, never)
        s.sendall((json.dumps(dict(args=args)) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
        r = json.loads(buf)
    except (OSError, ValueError):
        r = None
    if not isinstance(r, dict) or r.get("code") is None:
        os.execv(real, [real, *args])                      # no daemon (or it gave up): the real one
    sys.stdout.write(r.get("out") or "")
    sys.stderr.write(r.get("err") or "")
    sys.stdout.flush()
    return int(r["code"])


if __name__ == "__main__":
    sys.exit(main())
