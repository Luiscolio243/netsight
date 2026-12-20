"""Seasonal traffic model: daily cycle, weekend dip and correlated noise."""

from __future__ import annotations

import math
from dataclasses import dataclass

from netsight_common.synth.noise import gaussian, value_noise

DAY_S = 86_400.0
_EPOCH_WEEKDAY = 3  # 1970-01-01 was a Thursday (Monday = 0)


@dataclass(frozen=True, slots=True)
class DailyProfile:
    base: float
    """Mean level (e.g. bit/s) on a weekday."""
    amplitude: float = 0.5
    """Relative daily swing: the peak is ``base * (1 + amplitude)``."""
    peak_hour: float = 15.0
    """UTC hour of the daily maximum."""
    noise: float = 0.08
    """Relative standard deviation of the noise."""
    weekend_factor: float = 0.75

    def shape(self, t: float) -> float:
        """Deterministic seasonal factor at epoch second ``t`` (mean ~1 on weekdays)."""
        hour = (t % DAY_S) / 3600.0
        daily = 1.0 + self.amplitude * math.cos(2.0 * math.pi * (hour - self.peak_hour) / 24.0)
        weekday = (math.floor(t / DAY_S) + _EPOCH_WEEKDAY) % 7
        weekly = self.weekend_factor if weekday >= 5 else 1.0
        return daily * weekly

    def value(self, t: float, seed: int, key: int) -> float:
        """Seasonal value with smooth (5 min) plus fast (10 s) noise, never negative."""
        smooth = value_noise(seed, key, t, 300.0)
        fast = gaussian(seed, key ^ 0x5BD1E995, math.floor(t / 10.0))
        z = 0.8 * smooth + 0.35 * fast
        return max(0.0, self.base * self.shape(t) * (1.0 + self.noise * z))
