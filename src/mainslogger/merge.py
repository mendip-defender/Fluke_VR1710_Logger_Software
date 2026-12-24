"""Decides which parts of a download are new.

The VR1710 stores no dates. A download is dated by counting back from the computer's clock, so when its
memory is read twice the older readings come back with slightly different times: the logger's own timing
drifts by a few seconds a day against the computer. Comparing times exactly would store everything twice.
"""

from __future__ import annotations

import numpy as np

from .model import Event

EVENT_TOLERANCE_MS = 180_000


def new_rows(stored: np.ndarray, incoming: np.ndarray, interval_ms: int) -> np.ndarray:
    """Mask of incoming times that are not within half an interval of something already stored."""
    if not len(stored) or not len(incoming):
        return np.ones(len(incoming), bool)
    after = np.searchsorted(stored, incoming)
    left = np.abs(incoming - stored[np.maximum(after - 1, 0)])
    right = np.abs(stored[np.minimum(after, len(stored) - 1)] - incoming)
    nearest = np.minimum(left, right)
    return nearest > interval_ms // 2


def new_events(stored: list, incoming: list[Event], interval_ms: int) -> list[Event]:
    """Events not already stored. The same event has the same kind and size at almost the same time."""
    tolerance = max(EVENT_TOLERANCE_MS, 2 * interval_ms)
    unmatched = list(stored)
    fresh = []
    for e in incoming:
        candidates = [s for s in unmatched if _same(s, e) and abs(s.start_ms - e.start_ms) <= tolerance]
        if candidates:
            # Each stored event answers for one incoming event, so a burst of equal events keeps its count
            unmatched.remove(min(candidates, key=lambda s: abs(s.start_ms - e.start_ms)))
        else:
            fresh.append(e)
    return fresh


def _same(a: Event, b: Event) -> bool:
    if a.kind != b.kind or a.channel != b.channel:
        return False
    if (a.value is None) != (b.value is None) or (a.value is not None and abs(a.value - b.value) > 0.01):
        return False
    # Outages and gaps are worked out from the clock, so their length can differ by a little
    return abs((a.duration_ms or 0) - (b.duration_ms or 0)) <= (0 if a.value is not None else 90_000)
