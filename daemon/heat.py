"""Heat-based adaptive scan rate.

Each watched ticker gets a heat band based on distance from trigger price.
Closer to trigger = hotter = polled more often.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(order=True)
class HeatBand:
    max_distance_pct: float
    poll_seconds: int
    name: str


def load_bands(thresholds: dict) -> list[HeatBand]:
    raw = thresholds["heat_bands"]
    bands = [
        HeatBand(max_distance_pct=v["max_distance_pct"],
                 poll_seconds=v["poll_seconds"],
                 name=k)
        for k, v in raw.items()
    ]
    bands.sort()
    return bands


def classify(price: float, trigger: float, bands: list[HeatBand]) -> HeatBand:
    distance = abs(price - trigger) / trigger
    for band in bands:
        if distance <= band.max_distance_pct:
            return band
    return bands[-1]
