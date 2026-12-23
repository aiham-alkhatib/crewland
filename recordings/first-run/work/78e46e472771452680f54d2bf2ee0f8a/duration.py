"""Format a whole number of seconds as a short human-readable duration.

Rules:
- under 60 s:       "42s"
- 60 to 3599 s:     "3m 07s" (minutes unpadded, seconds 2-digit)
- 3600 s and up:    "1h 05m" (hours unpadded, not capped at 24, seconds dropped)

Only non-negative ints are accepted. Floats, bools and other types raise
TypeError; negative ints raise ValueError.
"""


def short_duration(seconds):
    """Return the short string form of ``seconds``."""
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise TypeError("seconds must be an int, not %s" % type(seconds).__name__)
    if seconds < 0:
        raise ValueError("seconds must be non-negative")
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        minutes, secs = divmod(seconds, 60)
        return f"{minutes}m {secs:02d}s"
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    return f"{hours}h {minutes:02d}m"
