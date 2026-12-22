"""A fixed-size cache whose entries expire, evicting the least recently used entry when full.

Specification:
  * An entry expires `ttl` seconds after it was last SET. At exactly `ttl` seconds it is expired.
  * Reading an entry marks it as recently used but does not extend its life.
  * When a new key is added to a full cache, expired entries are dropped first; only if the cache
    is still full is the least recently used entry evicted.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from typing import Any


class TTLCache:
    def __init__(self, capacity: int, ttl: float, clock: Callable[[], float]) -> None:
        """`clock` returns the current time in seconds. Raises ValueError unless capacity and ttl are positive."""
        if capacity <= 0 or ttl <= 0:
            raise ValueError("capacity and ttl must be positive")
        self.capacity = capacity
        self.ttl = ttl
        self._clock = clock
        self._data: OrderedDict[Any, tuple[Any, float]] = OrderedDict()

    def _purge(self) -> None:
        now = self._clock()
        for key in [k for k, (_, t) in self._data.items() if now - t >= self.ttl]:
            del self._data[key]

    def get(self, key: Any, default: Any = None) -> Any:
        """The cached value, or `default` if the key is missing or expired."""
        self._purge()
        if key not in self._data:
            return default
        self._data.move_to_end(key)
        return self._data[key][0]

    def set(self, key: Any, value: Any) -> None:
        """Store a value. Setting an existing key replaces it, restarts its life and marks it as used."""
        self._purge()
        if key not in self._data and len(self._data) >= self.capacity:
            self._data.popitem(last=False)
        self._data[key] = (value, self._clock())
        self._data.move_to_end(key)

    def __len__(self) -> int:
        """Number of entries that have not expired."""
        self._purge()
        return len(self._data)
