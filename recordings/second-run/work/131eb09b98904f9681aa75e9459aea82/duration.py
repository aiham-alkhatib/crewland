def short_duration(seconds):
    """Format a non-negative integer number of seconds as a short duration string.

    Formats:
      - 0 <= s < 60:      "{s}s" (no padding), e.g. "0s", "42s", "59s"
      - 60 <= s < 3600:   "{m}m {ss}s" (seconds zero-padded), e.g. "1m 00s", "3m 07s"
      - s >= 3600:        "{h}h {mm}m" (minutes zero-padded, seconds dropped), e.g. "1h 00m"

    Raises:
      TypeError: if seconds is not an int (bool and float are rejected).
      ValueError: if seconds is negative.
    """
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise TypeError("seconds must be an int, got %s" % type(seconds).__name__)
    if seconds < 0:
        raise ValueError("seconds must be non-negative, got %d" % seconds)
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm %02ds" % (seconds // 60, seconds % 60)
    return "%dh %02dm" % (seconds // 3600, (seconds % 3600) // 60)
