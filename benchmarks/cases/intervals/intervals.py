"""Helpers for half-open integer intervals [start, end), used to book meeting rooms.

Specification:
  * An interval includes its start and excludes its end, so (1, 3) and (3, 5) do not overlap.
  * Every function raises ValueError if any interval has start >= end.
  * No function modifies its arguments.
"""
from __future__ import annotations

Interval = tuple[int, int]


def _check(items: list[Interval]) -> None:
    for start, end in items:
        if start >= end:
            raise ValueError(f"empty or reversed interval: {(start, end)}")


def overlaps(a: Interval, b: Interval) -> bool:
    """True if the two intervals share at least one point."""
    _check([a, b])
    return a[0] < b[1] and b[0] < a[1]


def merge(items: list[Interval]) -> list[Interval]:
    """Sorted, minimal list of intervals covering the same points. Touching intervals are joined."""
    _check(items)
    out: list[Interval] = []
    for start, end in sorted(items):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def free_slots(busy: list[Interval], day: Interval) -> list[Interval]:
    """The parts of `day` not covered by `busy`, in order. Busy time outside the day is ignored."""
    _check([day])
    slots: list[Interval] = []
    cursor = day[0]
    for start, end in merge(busy):
        if start > cursor and cursor < day[1]:
            slots.append((cursor, min(start, day[1])))
        cursor = max(cursor, end)
    if cursor < day[1]:
        slots.append((cursor, day[1]))
    return slots
