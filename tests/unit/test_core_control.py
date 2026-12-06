"""TrafficManager and Lease: key rotation, quota, cool-downs, and reloads."""

import time
from collections import Counter

from nya.core.control import TrafficManager
from tests.unit.core_helpers import CoreConfig, acquire, key_limiter


def test_acquire_rotates_keys_and_waits_when_every_key_is_at_its_limit():
    config = CoreConfig()
    control = TrafficManager()

    first, _ = acquire(control, config)
    second, _ = acquire(control, config)
    third, wait = acquire(control, config)

    assert (first.key, second.key) == ("key-a", "key-b")
    assert third is None and 0 < wait <= 1


def test_exclusive_key_is_held_until_its_lease_is_released():
    config = CoreConfig()
    config.key_concurrency = False
    config.keys = ["only-key"]
    config.key_rate_limits = ["0"]
    control = TrafficManager()

    lease, _ = acquire(control, config)
    blocked, wait = acquire(control, config)
    assert blocked is None and wait > 0

    lease.release(refund=False)
    again, _ = acquire(control, config)
    assert again.key == "only-key"


def test_refund_gives_quota_back_and_release_is_idempotent():
    config = CoreConfig()
    config.keys = ["only-key"]
    config.endpoint_rate_limit = "1/m"
    control = TrafficManager()

    lease, _ = acquire(control, config)
    assert acquire(control, config)[0] is None

    lease.release(refund=True)
    lease.release(refund=True)
    lease.complete()

    retried, _ = acquire(control, config)
    assert retried is not None
    assert len(key_limiter(control, config, "only-key").request_timestamps) == 1


def test_complete_keeps_quota_and_feeds_the_load_balancer():
    config = CoreConfig()
    config.keys = ["only-key"]
    control = TrafficManager()

    lease, _ = acquire(control, config)
    lease.complete()

    balancer = control.get_load_balancer(config.api_name, config.api(""))
    assert len(balancer.response_times["only-key"]) == 1
    assert acquire(control, config)[0] is None


def test_blocked_key_is_skipped_even_without_a_rate_limit():
    config = CoreConfig()
    config.key_rate_limits = ["0"]
    control = TrafficManager()

    lease, _ = acquire(control, config)
    lease.block_key(30)
    lease.release(refund=True)

    keys = {acquire(control, config)[0].key for _ in range(4)}
    assert keys == {"key-b"}
    assert control.time_to_key_ready(config.api_name, config.api("")) == 0


def test_unlimited_requests_ignore_windows_but_respect_locks_and_cooldowns():
    config = CoreConfig()
    config.keys = ["only-key"]
    config.key_concurrency = False
    control = TrafficManager()

    acquire(control, config)[0].release(refund=False)
    assert acquire(control, config)[0] is None

    lease, _ = acquire(control, config, rate_limited=False)
    assert lease is not None
    assert acquire(control, config, rate_limited=False)[0] is None

    lease.block_key(30)
    lease.release(refund=False)
    assert acquire(control, config, rate_limited=False)[0] is None


def test_client_quota_tracks_ip_and_user_separately():
    config = CoreConfig()
    config.key_rate_limits = ["0"]
    config.ip_rate_limit = "1/m"
    config.user_rate_limit = "2/m"
    control = TrafficManager()
    api = config.api("")

    acquire(control, config, ip="203.0.113.1", user="alice")

    assert control.time_to_client_ready("mock", api, "203.0.113.1", "alice") > 0
    assert control.time_to_client_ready("mock", api, "203.0.113.2", "alice") == 0
    assert control.time_to_client_ready("mock", api, "203.0.113.2", "bob") == 0


def test_changed_rate_limit_applies_to_existing_limiters_and_keeps_usage():
    config = CoreConfig()
    config.keys = ["only-key"]
    control = TrafficManager()

    acquire(control, config)
    assert acquire(control, config)[0] is None

    config.key_rate_limits = ["5/m"]
    lease, _ = acquire(control, config)

    assert lease is not None
    assert len(key_limiter(control, config, "only-key").request_timestamps) == 2


def test_changed_keys_rebuild_the_load_balancer():
    config = CoreConfig()
    config.key_rate_limits = ["0"]
    control = TrafficManager()
    assert acquire(control, config)[0].key == "key-a"

    config.keys = ["key-x", "key-y"]

    assert {acquire(control, config)[0].key for _ in range(2)} == {"key-x", "key-y"}


def test_weighted_strategy_uses_configured_key_weights():
    config = CoreConfig()
    config.key_rate_limits = ["0"]
    config.strategy = "weighted"
    config.key_weights = [1, 0]
    control = TrafficManager()

    picks = Counter(acquire(control, config)[0].key for _ in range(50))

    assert picks == {"key-a": 50}


def test_forget_removed_drops_gone_keys_and_a_live_lease_still_releases():
    config = CoreConfig()
    config.key_concurrency = False
    control = TrafficManager()
    lease, _ = acquire(control, config)
    assert lease.key == "key-a"

    config.keys = ["key-b"]
    control.forget_removed(config.settings)
    assert ("mock", "key", "key-a") not in control.rate_limiters

    lease.release(refund=True)

    other = CoreConfig()
    other.api_name = "other"
    control.forget_removed(other.settings)
    assert control.rate_limiters == {} and control.load_balancers == {}


def test_prunes_idle_client_limiters_but_keeps_key_and_endpoint_limiters():
    config = CoreConfig()
    control = TrafficManager()
    api = config.api("")
    limiters = [
        control.ip_limiter("mock", api, "203.0.113.10"),
        control.user_limiter("mock", api, "user-a"),
        control.key_limiter("mock", api, "key-a"),
    ]
    for limiter in limiters:
        limiter.last_accessed = time.time() - 120
    control._last_limiter_prune = 0

    control.endpoint_limiter("mock", api)

    assert set(control.rate_limiters) == {
        ("mock", "key", "key-a"),
        ("mock", "endpoint", ""),
    }


def test_key_cooldown_survives_pruning_when_the_api_name_looks_like_a_scope():
    config = CoreConfig()
    config.api_name = "team_user_openai"
    control = TrafficManager()

    lease, _ = acquire(control, config)
    lease.block_key(300)
    key_limiter(control, config, lease.key).last_accessed -= 120
    control._last_limiter_prune = 0

    assert key_limiter(control, config, lease.key).blocked_until > time.time() + 200


def test_state_round_trip_restores_usage_under_the_current_limit():
    config = CoreConfig()
    config.keys = ["only-key"]
    config.key_rate_limits = ["2/m"]
    before = TrafficManager()
    acquire(before, config)
    acquire(before, config)

    after = TrafficManager()
    assert after.import_state(before.export_state()) >= 1
    assert acquire(after, config)[0] is None

    config.key_rate_limits = ["10/m"]
    assert acquire(after, config)[0] is not None
