import time

import pytest

from nya.core.control import TrafficManager
from tests.unit.core_helpers import CoreConfig


@pytest.mark.asyncio
async def test_traffic_manager_key_selection_release_and_blocking():
    config = CoreConfig()
    config.key_concurrency = False
    control = TrafficManager(config)

    key, wait_time = control.try_acquire_key("mock")
    assert (key, wait_time) == ("key-a", 0)
    assert control.time_to_key_ready("mock") == 0
    control.block_key("mock", "key-b", 1)
    assert control.time_to_key_ready("mock") > 0
    control.release_key("mock", "key-a")
    control.unlock_key("mock", "key-b")
    control.record_ip_request("mock", "ip")
    control.record_user_request("mock", "user")
    control.release_ip("mock", "ip")
    control.release_user("mock", "user")
    control.release_endpoint("mock")


def test_all_keys_locked_recovers_instead_of_deadlocking():
    """
    Reproduces the production deadlock: with key_concurrency disabled, every
    key locked made time_to_key_ready fall through to its `inf` branch and
    return a constant 1.0s forever, because nothing expired a lock.
    """
    config = CoreConfig()
    config.key_concurrency = False
    control = TrafficManager(config)

    for key in config.keys:
        control.get_key_limiter("mock", key).lock(ttl=0.05)

    # The wait is now the honest lock deadline, not the old hardcoded 1.0
    # that told operators nothing.
    wait = control.time_to_key_ready("mock")
    assert 0 < wait <= 0.05

    time.sleep(0.06)

    assert control.time_to_key_ready("mock") == 0
