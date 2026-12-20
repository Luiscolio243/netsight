"""In-process login throttling: after too many failures, a key is blocked for a while.

Keys combine the username and the client address, so one attacker cannot lock every
user out, and guessing passwords for one account is limited to a few tries per window.
A multi-replica deployment would move this state to Redis.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

MAX_KEYS = 10_000


class LoginThrottle:
    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._window_s = window_s
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def retry_after(self, key: str) -> float:
        """Seconds until ``key`` may try again; 0 when it is not blocked."""
        failures = self._recent(key)
        if len(failures) < self._max_failures:
            return 0.0
        return max(0.0, failures[0] + self._window_s - self._clock())

    def failure(self, key: str) -> None:
        if len(self._failures) >= MAX_KEYS:
            self._prune()
        self._failures.setdefault(key, deque()).append(self._clock())

    def success(self, key: str) -> None:
        self._failures.pop(key, None)

    def _recent(self, key: str) -> deque[float]:
        failures = self._failures.get(key)
        if failures is None:
            return deque()
        horizon = self._clock() - self._window_s
        while failures and failures[0] <= horizon:
            failures.popleft()
        while len(failures) > self._max_failures:
            failures.popleft()
        if not failures:
            del self._failures[key]
        return failures

    def _prune(self) -> None:
        for key in list(self._failures):
            self._recent(key)
        while len(self._failures) >= MAX_KEYS:  # still full: forget the oldest keys
            del self._failures[next(iter(self._failures))]
