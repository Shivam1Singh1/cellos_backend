"""In-process sliding-window rate limiting.

Frappe has its own limiter, but with this service in front of it every request
reaches Frappe from the service's own address, so Frappe's per-IP buckets would
collapse into one shared bucket. Limiting here, keyed on the real caller, is
what keeps one noisy client from locking out everyone else.

Single-process only: it holds counters in memory. Behind more than one worker,
move this to Redis before relying on the numbers.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from app.core.exceptions import RateLimited


class SlidingWindowLimiter:
	def __init__(self) -> None:
		self._hits: dict[str, deque[float]] = defaultdict(deque)
		self._lock = threading.Lock()

	def check(self, key: str, limit: int, window_seconds: float) -> None:
		"""Record a hit for `key`, raising RateLimited once it exceeds `limit`."""
		now = time.monotonic()
		cutoff = now - window_seconds

		with self._lock:
			hits = self._hits[key]
			while hits and hits[0] <= cutoff:
				hits.popleft()

			if len(hits) >= limit:
				raise RateLimited()

			hits.append(now)

	def reset(self) -> None:
		with self._lock:
			self._hits.clear()


limiter = SlidingWindowLimiter()
