"""Tiny in-process TTL cache + hit/miss stats.

One instance is shared by the aggregator. Keys are (source, ticker). Values
are lists of NewsItem. Not persisted — lives for the process lifetime, which
is exactly what a polling daemon needs (warm across cycles, cold on restart).
"""
from __future__ import annotations

import time
from typing import Any


class TTLCache:
    def __init__(self) -> None:
        self._d: dict[Any, tuple[float, Any]] = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: Any) -> Any | None:
        v = self._d.get(key)
        if v is None:
            self.misses += 1
            return None
        expiry, val = v
        if time.time() > expiry:
            self._d.pop(key, None)
            self.misses += 1
            return None
        self.hits += 1
        return val

    def set(self, key: Any, val: Any, ttl: float) -> None:
        self._d[key] = (time.time() + ttl, val)

    def stats(self) -> dict:
        total = self.hits + self.misses
        rate = (self.hits / total) if total else 0.0
        return {"hits": self.hits, "misses": self.misses,
                "entries": len(self._d), "hit_rate": round(rate, 3)}

    def clear(self) -> None:
        self._d.clear()
