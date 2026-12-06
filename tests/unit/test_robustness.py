import asyncio
import time

import pytest
from httpx import Headers
from starlette.datastructures import URL

from nya.common.models import ProxyRequest
from nya.core.control import TrafficManager
from nya.core.handler import RequestHandler
from nya.core.queue import RequestQueue
from nya.core.request import RequestExecutor
from nya.utils.redaction import redact_sensitive_data
from tests.unit.core_helpers import CoreConfig, bind


class DummyConfig(CoreConfig):
    api_name = "example"

    def __init__(self):
        super().__init__()
        self.key_variable = "keys"
        self.keys = ["key-1"]
        self.headers = {"X-Static": "nyaproxy"}
        self.key_rate_limits = ["1/m"]
        self.ip_rate_limit = "1/s"
        self.user_rate_limit = "1/s"
        self.max_workers = 2
        self.queue_expiry = 5
        self.timeout = 30
        self.server_timeout = 30


def make_request() -> ProxyRequest:
    request = ProxyRequest(
        method="POST",
        _url=URL("http://proxy.test/api/example/messages"),
        headers=Headers({"authorization": "Bearer proxy-key"}),
        content=b"{}",
        ip="127.0.0.1",
    )
    bind(request, DummyConfig())
    request.url = "https://upstream.test/messages"
    request.user = "proxy-key"
    request.future = asyncio.Future()
    return request


async def cancel_worker_tasks(queue: RequestQueue, api_name: str) -> None:
    tasks = queue._worker_tasks.get(api_name, [])
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_queue_workers_do_not_acquire_keys_while_idle():
    config = DummyConfig()
    control = TrafficManager(config)
    queue = RequestQueue(traffic_manager=control)

    queue._setup_endpoint_processor("example", 2)
    await asyncio.sleep(0.05)

    assert not any(
        scope in ("key", "endpoint") for _, scope, _ in control.rate_limiters
    )

    await cancel_worker_tasks(queue, "example")


@pytest.mark.asyncio
async def test_acquire_key_records_selection_atomically():
    config = DummyConfig()
    control = TrafficManager(config)

    results = [control.try_acquire_key("example") for _ in range(2)]

    acquired = [key for key, wait_time in results if key and wait_time == 0]
    limited = [wait_time for key, wait_time in results if key is None]

    assert acquired == ["key-1"]
    assert len(limited) == 1
    assert limited[0] > 0


@pytest.mark.asyncio
async def test_clear_queue_drains_pending_requests_without_stopping_workers():
    config = DummyConfig()
    control = TrafficManager(config)
    queue = RequestQueue(traffic_manager=control)
    api_name = "example"
    queue._queues[api_name] = asyncio.PriorityQueue()
    worker = asyncio.create_task(asyncio.sleep(10))
    queue._worker_tasks[api_name] = [worker]

    request = make_request()
    await queue._queues[api_name].put(request)

    cleared = await queue.clear_queue(api_name)

    assert cleared == 1
    assert request.future.done()
    assert not worker.cancelled()

    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_header_processing_allows_headers_without_key_template():
    config = DummyConfig()
    handler = RequestHandler(config=config)
    request = make_request()
    request.api_key = "upstream-secret"

    await handler.process_request_headers(request)

    assert request.headers["X-Static"] == "nyaproxy"
    assert request.headers["host"] == "upstream.test"


def test_prunes_idle_ip_and_user_limiters_but_keeps_static_limiters():
    config = DummyConfig()
    control = TrafficManager(config)

    ip_limiter = control.get_ip_limiter("example", "203.0.113.10")
    user_limiter = control.get_user_limiter("example", "user-a")
    key_limiter = control.get_key_limiter("example", "key-1")
    old_timestamp = time.time() - 120
    ip_limiter.last_accessed = old_timestamp
    user_limiter.last_accessed = old_timestamp
    key_limiter.last_accessed = old_timestamp
    control._last_limiter_prune = 0

    control.get_endpoint_limiter("example")

    assert ("example", "ip", "203.0.113.10") not in control.rate_limiters
    assert ("example", "user", "user-a") not in control.rate_limiters
    assert ("example", "key", "key-1") in control.rate_limiters
    assert ("example", "endpoint", "") in control.rate_limiters


def test_key_cooldown_survives_idle_pruning_for_api_names_that_look_like_scopes():
    """An API called ``team_user_openai`` must not have its key limiters
    mistaken for per-user limiters and pruned along with the cool-down."""
    control = TrafficManager(DummyConfig())

    control.block_key("team_user_openai", "key-1", 300)
    control.get_key_limiter("team_user_openai", "key-1").last_accessed -= 120
    control._last_limiter_prune = 0

    limiter = control.get_key_limiter("team_user_openai", "key-1")
    assert limiter.blocked_until > time.time() + 200


def test_redact_sensitive_data_masks_common_secret_fields():
    redacted = redact_sensitive_data(
        {
            "Authorization": "Bearer upstream-secret",
            "nested": {"x-api-key": "abcdef123456"},
            "safe": "value",
        }
    )

    assert redacted["Authorization"] == "Bear...cret"
    assert redacted["nested"]["x-api-key"] == "abcd...3456"
    assert redacted["safe"] == "value"


class FakeResponse:
    status_code = 200
    headers = Headers({"content-type": "text/plain"})

    async def aiter_raw(self):
        yield b"hello "
        yield b"world"


@pytest.mark.asyncio
async def test_normal_response_buffers_chunks_without_repeated_concatenation():
    executor = RequestExecutor(config=DummyConfig())
    try:
        response = await executor.handle_normal_response(FakeResponse())
        assert response.body == b"hello world"
    finally:
        await executor.close()
