"""
Key selection and quota tracking for upstream APIs.
"""

import asyncio
import time
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from ..services.lb import LoadBalancer
from ..services.limit import RateLimiter
from ..services.state import state_key

if TYPE_CHECKING:
    from ..config.settings import ApiSettings, Settings

#: (api_name, scope, identity). Scope is one of "endpoint", "key", "ip",
#: "user"; identity is the key, IP, or user, and empty for "endpoint".
LimiterKey = Tuple[str, str, str]

#: Per-client scopes grow with traffic and are pruned when idle.
_CLIENT_SCOPES = ("ip", "user")


def _state_name(key: LimiterKey) -> str:
    """Name a limiter is persisted under; stable across releases."""
    api_name, scope, identity = key
    return f"{api_name}_{scope}_{identity}" if identity else f"{api_name}_{scope}"


class Lease:
    """
    One request's hold on an upstream key and the quota it consumed.

    The lease owns the limiters it touched, so giving them back never depends
    on the configuration still describing the API or the key.
    """

    def __init__(
        self,
        control: "TrafficManager",
        api_name: str,
        key: str,
        key_limiter: RateLimiter,
        quota_limiters: Tuple[RateLimiter, ...],
        balancer: LoadBalancer,
    ):
        self.key = key
        self._control = control
        self._api_name = api_name
        self._key_limiter = key_limiter
        self._quota_limiters = quota_limiters
        self._balancer = balancer
        self._started_at = time.time()
        self._released = False

    def release(self, *, refund: bool) -> None:
        """
        Return the key to rotation. Safe to call more than once.

        Args:
            refund: Also give back the quota this request consumed, for a
                request that failed or never reached the upstream.
        """
        if self._released:
            return
        self._released = True
        if refund:
            for limiter in self._quota_limiters:
                limiter.release()
        self._key_limiter.unlock()
        self._control.notify_key_released(self._api_name)

    def complete(self) -> None:
        """Release after a successful response, keeping the consumed quota."""
        if not self._released:
            self._balancer.record_response_time(
                self.key, time.time() - self._started_at
            )
        self.release(refund=False)

    def block_key(self, duration: float) -> None:
        """Take the key out of rotation for ``duration`` seconds."""
        self._key_limiter.block_for(duration)


class TrafficManager:
    """
    Tracks load balancers and rate limiters per API.

    Settings arrive with each call rather than being looked up, so requests
    accepted before a configuration change finish under the settings they
    were accepted with.
    """

    def __init__(self) -> None:
        self.load_balancers: Dict[str, LoadBalancer] = {}
        # What each balancer was built from, to rebuild it when that changes.
        self._balancer_sources: Dict[str, tuple] = {}
        self.rate_limiters: Dict[LimiterKey, RateLimiter] = {}
        self._limiter_prune_interval_seconds = 60.0
        self._last_limiter_prune = 0.0
        # Limiter state carried over from a previous process, applied lazily
        # as each limiter is recreated. See import_state.
        self._restorable_state: Dict[str, Any] = {}

        self._lock = asyncio.Lock()
        # One wakeup channel per API, sharing the traffic lock so that a
        # waiter's check-then-wait and a releaser's grant-then-notify are
        # serialized: a release can never slip between the two.
        self._wait_conditions: Dict[str, asyncio.Condition] = {}

    # ------------------------------------------------------------ registries

    def get_load_balancer(self, api_name: str, api: "ApiSettings") -> LoadBalancer:
        source = (tuple(api.keys), api.load_balancing_strategy, tuple(api.key_weights))
        lb = self.load_balancers.get(api_name)
        if lb is None or self._balancer_sources.get(api_name) != source:
            lb = LoadBalancer(api.keys, api.load_balancing_strategy)
            if api.key_weights:
                lb.set_weights(list(api.key_weights))
            self.load_balancers[api_name] = lb
            self._balancer_sources[api_name] = source
        return lb

    def get_limiter(self, key: LimiterKey, rate_limit) -> RateLimiter:
        """Get or create a limiter, applying ``rate_limit`` if it changed."""
        self._prune_idle_limiters()
        limiter = self.rate_limiters.get(key)
        if limiter is None:
            limiter = RateLimiter(rate_limit=rate_limit)
            restored = self._restorable_state.pop(state_key(_state_name(key)), None)
            if restored:
                limiter.restore_state(restored)
            self.rate_limiters[key] = limiter
        else:
            if limiter.configured != rate_limit:
                limiter.configure(rate_limit)
            limiter.touch()
        return limiter

    def key_limiter(self, api_name: str, api: "ApiSettings", key: str) -> RateLimiter:
        return self.get_limiter((api_name, "key", key), api.rate_limit.key_limits)

    def endpoint_limiter(self, api_name: str, api: "ApiSettings") -> RateLimiter:
        rate = api.rate_limit.endpoint_rate_limit
        return self.get_limiter((api_name, "endpoint", ""), rate)

    def ip_limiter(self, api_name: str, api: "ApiSettings", ip: str) -> RateLimiter:
        return self.get_limiter((api_name, "ip", ip), api.rate_limit.ip_rate_limit)

    def user_limiter(self, api_name: str, api: "ApiSettings", user: str) -> RateLimiter:
        return self.get_limiter(
            (api_name, "user", user), api.rate_limit.user_rate_limit
        )

    def _prune_idle_limiters(self) -> None:
        """Remove stale per-client limiters to avoid unbounded growth."""
        current_time = time.time()
        if (
            current_time - self._last_limiter_prune
            < self._limiter_prune_interval_seconds
        ):
            return

        self._last_limiter_prune = current_time
        stale = []
        for key, limiter in self.rate_limiters.items():
            if key[1] not in _CLIENT_SCOPES:
                continue

            idle_ttl = max(float(limiter.window_seconds or 0) * 2, 60.0)
            if current_time - limiter.last_accessed > idle_ttl:
                stale.append(key)

        for key in stale:
            self.rate_limiters.pop(key, None)

    def forget_removed(self, settings: "Settings") -> None:
        """Drop state for APIs and keys that are no longer configured."""
        for api_name in list(self.load_balancers):
            if api_name not in settings.apis:
                del self.load_balancers[api_name]

        for key in list(self.rate_limiters):
            api_name, scope, identity = key
            api = settings.apis.get(api_name)
            if api is None or (scope == "key" and identity not in api.keys):
                del self.rate_limiters[key]

    # ------------------------------------------------------------ persistence

    def export_state(self) -> Dict[str, Any]:
        """
        Snapshot limiter state for the next process, so a restart does not
        hand out a fresh burst allowance or release quarantined keys.

        Entries are keyed by a hash of the limiter name, because the name
        contains the upstream credential or a client IP.
        """
        limiters = {}
        for key, limiter in self.rate_limiters.items():
            state = limiter.export_state()
            if state:
                limiters[state_key(_state_name(key))] = state
        return {"rate_limiters": limiters}

    def import_state(self, state: Dict[str, Any]) -> int:
        """
        Stage limiter state from a previous run; returns the entry count.

        Entries are applied when each limiter is first recreated, so they pick
        up the current rate. Entries never touched again are dropped.
        """
        staged = state.get("rate_limiters") or {}
        if not isinstance(staged, dict):
            return 0
        self._restorable_state = {
            name: value for name, value in staged.items() if isinstance(value, dict)
        }
        return len(self._restorable_state)

    # ------------------------------------------------------------ waiting

    def get_wait_condition(self, api_name: str) -> asyncio.Condition:
        """
        The condition a queued request waits on for this API's capacity.

        Built over the traffic lock itself, so holding the condition is
        holding the lock: try_acquire can be called directly and a release
        cannot race the decision to wait.
        """
        cond = self._wait_conditions.get(api_name)
        if cond is None:
            cond = asyncio.Condition(lock=self._lock)
            self._wait_conditions[api_name] = cond
        return cond

    def notify_key_released(self, api_name: str) -> None:
        """
        Wake waiters after a key was explicitly freed.

        Only explicit releases need this: rate-limit windows, cool-downs, and
        lock TTLs have computable deadlines that waiters already sleep on.
        Release paths are synchronous and notifying needs the condition's
        lock, so the notification is scheduled as a task.
        """
        cond = self._wait_conditions.get(api_name)
        if cond is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _notify() -> None:
            async with cond:
                cond.notify_all()

        loop.create_task(_notify())

    # ------------------------------------------------------------ acquisition

    def time_to_client_ready(
        self, api_name: str, api: "ApiSettings", ip: str, user: Optional[str]
    ) -> float:
        """Seconds until the client's IP and user quotas both have room."""
        return max(
            self.ip_limiter(api_name, api, ip).time_until_reset(),
            self.user_limiter(api_name, api, user or "").time_until_reset(),
        )

    def try_acquire(
        self,
        api_name: str,
        api: "ApiSettings",
        *,
        rate_limited: bool = True,
        ip: str = "",
        user: Optional[str] = None,
    ) -> Tuple[Optional[Lease], float]:
        """
        Take a key and the request's quota in one atomic step.

        The caller MUST hold the traffic lock (via ``get_wait_condition``);
        nothing here awaits. Returns ``(lease, 0)`` on success, otherwise
        ``(None, seconds_to_wait)``.

        Args:
            rate_limited: Whether quota windows apply to this request. Key
                locks and cool-downs always apply.
        """
        endpoint = self.endpoint_limiter(api_name, api)
        endpoint_wait = endpoint.time_until_reset() if rate_limited else 0.0
        key_wait = self.time_to_key_ready(api_name, api, rate_limited=rate_limited)
        if endpoint_wait > 0 or key_wait > 0:
            return None, max(endpoint_wait, key_wait)

        lb = self.get_load_balancer(api_name, api)
        for _ in range(len(lb.keys)):
            key = lb.next()
            key_limiter = self.key_limiter(api_name, api, key)
            if self._key_is_unavailable(key_limiter, rate_limited=rate_limited):
                continue

            quota: Tuple[RateLimiter, ...] = ()
            if rate_limited:
                quota = (
                    key_limiter,
                    endpoint,
                    self.ip_limiter(api_name, api, ip),
                    self.user_limiter(api_name, api, user or ""),
                )
                for limiter in quota:
                    limiter.record()
            if not api.key_concurrency:
                key_limiter.lock(self._lock_ttl(api))
            lb.update_request_count(key, 1)
            return Lease(self, api_name, key, key_limiter, quota, lb), 0.0

        return None, 1.0

    @staticmethod
    def _lock_ttl(api: "ApiSettings") -> float:
        """
        Ceiling on how long one request may hold a key exclusively.

        Generous on purpose: expiring a key that is still in use would put two
        requests on one credential, and a streamed response can outlive the
        request timeout. This only bounds the damage of a missed release.
        """
        return max(api.timeouts.request_timeout_seconds * 2, 60.0)

    @staticmethod
    def _key_is_unavailable(key_limiter: RateLimiter, *, rate_limited: bool) -> bool:
        if key_limiter.locked or time.time() < key_limiter.blocked_until:
            return True
        return rate_limited and key_limiter.is_limited()

    def time_to_key_ready(
        self, api_name: str, api: "ApiSettings", *, rate_limited: bool = True
    ) -> float:
        """Seconds until the soonest key is usable; 0 if one is usable now."""
        min_reset = float("inf")

        for key in api.keys:
            key_limiter = self.key_limiter(api_name, api, key)
            if rate_limited:
                reset_time = key_limiter.time_until_reset()
            else:
                reset_time = max(0.0, key_limiter.blocked_until - time.time())
            if key_limiter.locked:
                # The lock TTL is the worst case; a release wakes waiters early.
                reset_time = max(reset_time, key_limiter.time_until_unlocked())
            if reset_time == 0:
                return 0

            min_reset = min(min_reset, reset_time)

        return 1.0 if min_reset == float("inf") else min_reset
