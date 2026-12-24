"""From per-sample alarm flags to anomaly episodes (hysteresis).

An anomaly **opens** on a flagged sample when at least one of the two samples before it
was flagged too (two of the last three), and **closes** on the fourth consecutive
unflagged sample. One isolated spike opens nothing; a short dip inside an anomaly does
not split it; and a link flapping faster than the polling interval, which shows up as
alternating flagged and unflagged samples, still opens one anomaly.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

import numpy as np

from netsight_ml.synth_np import Bools

LOOKBACK = 2
"""An opening sample needs another flagged sample among this many before it."""
CLOSE_AFTER = 4


@dataclass(frozen=True, slots=True)
class Episode:
    opened: int
    """Index of the sample that opened the anomaly."""
    closed: int | None
    """Index of the sample that closed it, ``None`` if still open at the end."""


def _quiet_runs(flags: Bools) -> np.ndarray:
    """Length of the run of unflagged samples ending at each index."""
    quiet = ~flags
    index = np.arange(flags.shape[0])
    last_flag = np.maximum.accumulate(np.where(quiet, -1, index))
    return np.where(quiet, index - last_flag, 0)


def episodes(flags: Bools) -> list[Episode]:
    """Batch hysteresis; equivalent to feeding ``Hysteresis`` sample by sample."""
    n = flags.shape[0]
    if n == 0:
        return []
    flags = flags.astype(np.bool_)
    earlier = np.zeros(n, dtype=np.bool_)
    for k in range(1, LOOKBACK + 1):
        earlier[k:] |= flags[:-k]
    opens = np.flatnonzero(flags & earlier)
    closes = np.flatnonzero(_quiet_runs(flags) == CLOSE_AFTER)
    out: list[Episode] = []
    position = 0
    while True:
        i = int(np.searchsorted(opens, position, side="left"))
        if i == opens.shape[0]:
            return out
        opened = int(opens[i])
        j = int(np.searchsorted(closes, opened, side="right"))
        if j == closes.shape[0]:
            out.append(Episode(opened, None))
            return out
        closed = int(closes[j])
        out.append(Episode(opened, closed))
        position = closed + 1


class Hysteresis:
    """Online state machine for one series."""

    def __init__(self) -> None:
        self.open = False
        self._quiet = 0
        self._recent: deque[bool] = deque(maxlen=LOOKBACK)

    def update(self, flag: bool) -> Literal["open", "close"] | None:
        result: Literal["open", "close"] | None = None
        if not self.open:
            if flag and any(self._recent):
                self.open, self._quiet = True, 0
                result = "open"
        elif flag:
            self._quiet = 0
        else:
            self._quiet += 1
            if self._quiet >= CLOSE_AFTER:
                self.open, self._quiet = False, 0
                result = "close"
        self._recent.append(flag)
        return result
