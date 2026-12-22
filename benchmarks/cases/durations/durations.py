"""Parse and format durations such as "1h30m".

Specification:
  * Units are d, h, m and s, each used at most once, always in that order (largest first).
  * Surrounding spaces and letter case are ignored: " 2H " means two hours.
  * Anything else, including an empty string, raises ValueError.
"""
from __future__ import annotations

import re

UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_PATTERN = re.compile(r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


def parse(text: str) -> int:
    """Duration in seconds. parse("1h30m") == 5400."""
    cleaned = text.strip().lower()
    match = _PATTERN.fullmatch(cleaned)
    if not cleaned or match is None:
        raise ValueError(f"not a duration: {text!r}")
    return sum(int(n) * size for n, size in zip(match.groups(), UNITS.values()) if n)


def format_duration(seconds: int) -> str:
    """Shortest text that parses back to `seconds`: zero parts are left out and 0 is "0s".

    Raises ValueError for negative input.
    """
    if seconds < 0:
        raise ValueError("seconds must be non-negative")
    parts = []
    for unit, size in UNITS.items():
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count}{unit}")
    return "".join(parts) or "0s"


def round_up(seconds: int, step: int) -> int:
    """Smallest multiple of `step` that is >= seconds. Raises ValueError unless step is positive."""
    if step <= 0:
        raise ValueError("step must be positive")
    return -(-seconds // step) * step
