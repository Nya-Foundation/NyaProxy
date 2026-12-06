"""
Chooses the next upstream key for an API.
"""

import random
from collections import deque

#: Recent response times kept per key for ``fastest_response``.
RESPONSE_TIME_WINDOW = 200


class LoadBalancer:
    """
    Picks among an API's keys by one strategy: ``round_robin``, ``random``,
    ``least_requests``, ``fastest_response``, or ``weighted``.
    """

    def __init__(
        self,
        keys: list[str],
        strategy: str = "round_robin",
        weights: list[int] | None = None,
    ):
        """
        Args:
            weights: One per key for ``weighted``; missing ones count as 1
        """
        self.keys = keys or [""]
        self._select = getattr(self, f"_{strategy}")
        weights = list(weights or [])[: len(self.keys)]
        self.weights = weights + [1] * (len(self.keys) - len(weights))
        self.requests_count = dict.fromkeys(self.keys, 0)
        self.response_times: dict[str, deque[float]] = {
            key: deque(maxlen=RESPONSE_TIME_WINDOW) for key in self.keys
        }
        self._next_index = 0

    def next(self) -> str:
        return self._select()

    def update_request_count(self, key: str, count: int) -> None:
        if key in self.requests_count:
            self.requests_count[key] += count

    def record_response_time(self, key: str, response_time: float) -> None:
        if key in self.response_times:
            self.response_times[key].append(response_time)

    def _round_robin(self) -> str:
        key = self.keys[self._next_index]
        self._next_index = (self._next_index + 1) % len(self.keys)
        return key

    def _random(self) -> str:
        return random.choice(self.keys)

    def _least_requests(self) -> str:
        fewest = min(self.requests_count.values())
        return random.choice(
            [key for key, count in self.requests_count.items() if count == fewest]
        )

    def _fastest_response(self) -> str:
        def average(key: str) -> float:
            times = self.response_times[key]
            # A key with no history yet goes first, so it gets measured.
            return sum(times) / len(times) if times else 0.0

        return min(self.keys, key=average)

    def _weighted(self) -> str:
        if not any(weight > 0 for weight in self.weights):
            return random.choice(self.keys)
        return random.choices(self.keys, weights=self.weights, k=1)[0]
