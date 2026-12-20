"""Deterministic, random-access noise.

Values depend only on ``(seed, key, index)``, so the live simulator, the history backfill
and the offline dataset generator produce identical series for the same seed, at any
time and in any order, without keeping RNG state.
"""

from __future__ import annotations

import hashlib
import math

_MASK = (1 << 64) - 1
_GOLDEN = 0x9E3779B97F4A7C15


def _splitmix64(x: int) -> int:
    x = (x + _GOLDEN) & _MASK
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _MASK
    return x ^ (x >> 31)


def hash64(*parts: int) -> int:
    """Mix integers into a well-distributed 64-bit value."""
    h = 0x243F6A8885A308D3
    for part in parts:
        h = _splitmix64(h ^ (part & _MASK))
    return h


def stable_id(text: str) -> int:
    """64-bit id of a string that is stable across processes (unlike ``hash``)."""
    return int.from_bytes(hashlib.blake2b(text.encode(), digest_size=8).digest(), "big")


def uniform(*parts: int) -> float:
    """Uniform value in ``[0, 1)``."""
    return (hash64(*parts) >> 11) * (1.0 / (1 << 53))


def gaussian(*parts: int) -> float:
    """Standard normal value (Box-Muller on two hashed uniforms)."""
    u1 = max(uniform(*parts, 1), 1e-12)
    u2 = uniform(*parts, 2)
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def value_noise(seed: int, key: int, t: float, period: float) -> float:
    """Smooth noise: gaussian knots every ``period`` seconds, smoothstep in between."""
    x = t / period
    k = math.floor(x)
    frac = x - k
    a = gaussian(seed, key, k)
    b = gaussian(seed, key, k + 1)
    s = frac * frac * (3.0 - 2.0 * frac)
    return a + (b - a) * s
