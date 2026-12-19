"""Small text helpers shared by the TUI, the CLI and the daemon."""


def clock(t):
    """Seconds as 3:07 or 1:02:03 ("--:--" when unknown)."""
    if t is None:
        return "--:--"
    t = int(t)
    return f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"
