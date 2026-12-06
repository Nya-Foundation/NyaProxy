"""RequestQueue: waiting for keys, retries, releases, and worker pools."""

import asyncio
import time

import pytest
from starlette.responses import Response

from nya.common.exceptions import (
    QueueFullError,
    ReachedMaxQuotaError,
    ReachedMaxRetriesError,
    RequestExpiredError,
)
from nya.core.control import TrafficManager
from nya.core.queue import RequestQueue
from nya.core.streaming import UpstreamStreamingResponse
from tests.unit.core_helpers import (
    CoreConfig,
    FakeUpstream,
    acquire,
    bind,
    key_limiter,
    make_request,
)


class Recorder:
    """Processor that answers with scripted statuses and records the keys used."""

    def __init__(self, *statuses):
        self.statuses = list(statuses)
        self.keys = []

    async def __call__(self, request):
        self.keys.append(request.api_key)
        return Response(status_code=self.statuses.pop(0) if self.statuses else 200)


class Metrics:
    def __init__(self):
        self.queue_hits = self.rate_limit_hits = 0

    def record_queue_hit(self, api_name):
        self.queue_hits += 1

    def record_rate_limit_hit(self, api_name):
        self.rate_limit_hits += 1


@pytest.fixture
def config():
    config = CoreConfig()
    config.key_rate_limits = ["0"]
    return config


@pytest.fixture
async def make_queue():
    queues = []

    def build(processor=None, metrics=None):
        queue = RequestQueue(TrafficManager(), processor or Recorder(), metrics)
        queues.append(queue)
        return queue

    yield build
    for queue in queues:
        await queue.close()


async def submit(queue, config, **kwargs):
    request = bind(make_request(**kwargs), config)
    return request, await queue.enqueue_request(request)


async def test_request_is_processed_with_a_key_and_counted(config, make_queue):
    processor, metrics = Recorder(), Metrics()
    queue = make_queue(processor, metrics)

    request, future = await submit(queue, config)
    response = await asyncio.wait_for(future, 1)

    assert response.status_code == 200
    assert processor.keys == ["key-a"]
    assert (request.attempts, metrics.queue_hits, metrics.rate_limit_hits) == (1, 1, 0)


async def test_full_queue_rejects_new_requests(config, make_queue):
    config.queue_size = 0
    queue = make_queue()

    with pytest.raises(QueueFullError):
        await submit(queue, config)


async def test_request_that_outlives_its_expiry_is_failed(config, make_queue):
    config.queue_expiry = 0.05
    queue = make_queue()
    request = bind(make_request(), config)
    request.added_at = time.time() - 1

    future = await queue.enqueue_request(request)

    with pytest.raises(RequestExpiredError):
        await asyncio.wait_for(future, 1)


async def test_client_quota_longer_than_the_expiry_fails_fast(config, make_queue):
    config.ip_rate_limit = "1/h"
    config.queue_expiry = 2
    queue = make_queue()

    _, first = await submit(queue, config)
    await asyncio.wait_for(first, 1)
    _, second = await submit(queue, config)

    with pytest.raises(ReachedMaxQuotaError):
        await asyncio.wait_for(second, 1)


async def test_waiting_request_expires_and_counts_one_rate_limit_hit(
    config, make_queue
):
    config.keys = ["only-key"]
    config.key_rate_limits = ["1/h"]
    config.queue_expiry = 0.2
    metrics = Metrics()
    queue = make_queue(metrics=metrics)

    _, first = await submit(queue, config)
    await asyncio.wait_for(first, 1)
    _, second = await submit(queue, config)
    await asyncio.sleep(0.05)
    assert queue.get_all_waiting_counts() == {"mock": 1}

    with pytest.raises(RequestExpiredError):
        await asyncio.wait_for(second, 1)
    assert metrics.rate_limit_hits == 1
    assert queue.get_all_waiting_counts() == {}


async def test_waiter_wakes_as_soon_as_the_key_is_released(config, make_queue):
    config.keys = ["only-key"]
    config.key_concurrency = False
    queue = make_queue()
    held, _ = acquire(queue.control, config)

    _, future = await submit(queue, config)
    await asyncio.sleep(0.05)
    assert not future.done()

    held.release(refund=False)
    assert (await asyncio.wait_for(future, 0.5)).status_code == 200


async def test_retryable_status_rotates_to_the_next_key(config, make_queue):
    config.retry_enabled = True
    config.retry_attempts = 3
    processor = Recorder(429, 200)
    queue = make_queue(processor)

    request, future = await submit(queue, config)
    response = await asyncio.wait_for(future, 1)

    assert response.status_code == 200
    assert processor.keys == ["key-a", "key-b"]
    assert request.priority == 1


async def test_retries_stop_at_the_configured_attempts(config, make_queue):
    config.retry_enabled = True
    config.retry_attempts = 2
    processor = Recorder(429, 429, 429)
    queue = make_queue(processor)

    _, future = await submit(queue, config)

    with pytest.raises(ReachedMaxRetriesError):
        await asyncio.wait_for(future, 1)
    assert len(processor.keys) == 2


async def test_retry_delay_does_not_hold_the_worker(config, make_queue):
    config.retry_enabled = True
    config.retry_attempts = 2
    config.retry_after = 0.3
    queue = make_queue(Recorder(429))

    _, retrying = await submit(queue, config)
    await asyncio.sleep(0.05)
    _, other = await submit(queue, config)

    assert (await asyncio.wait_for(other, 0.2)).status_code == 200
    assert not retrying.done()


async def test_non_retryable_failure_is_returned_and_its_quota_refunded(
    config, make_queue
):
    config.keys = ["only-key"]
    config.key_rate_limits = ["1/h"]
    config.retry_enabled = True
    config.retry_methods = ["POST"]
    queue = make_queue(Recorder(500))

    _, future = await submit(queue, config)

    assert (await asyncio.wait_for(future, 1)).status_code == 500
    assert not key_limiter(queue.control, config, "only-key").request_timestamps


@pytest.mark.parametrize("status, blocked", [(403, True), (500, False)])
async def test_key_blocking_quarantines_only_on_configured_statuses(
    config, make_queue, status, blocked
):
    config.key_blocking_enabled = True
    config.key_blocking_duration = 30
    queue = make_queue(Recorder(status))

    _, future = await submit(queue, config)
    await asyncio.wait_for(future, 1)

    limiter = key_limiter(queue.control, config, "key-a")
    assert (limiter.blocked_until > time.time() + 20) is blocked


async def test_processor_error_releases_the_key_and_reaches_the_client(
    config, make_queue
):
    config.keys = ["only-key"]
    config.key_concurrency = False

    async def explode(request):
        raise RuntimeError("upstream exploded")

    queue = make_queue(explode)
    _, future = await submit(queue, config)

    with pytest.raises(RuntimeError, match="upstream exploded"):
        await asyncio.wait_for(future, 1)
    assert not key_limiter(queue.control, config, "only-key").locked


async def test_streamed_response_holds_the_key_until_its_body_is_done(
    config, make_queue
):
    config.keys = ["only-key"]
    config.key_concurrency = False
    upstream = FakeUpstream()

    async def stream(request):
        return UpstreamStreamingResponse(upstream)

    queue = make_queue(stream)
    _, future = await submit(queue, config)
    response = await asyncio.wait_for(future, 1)
    limiter = key_limiter(queue.control, config, "only-key")
    assert limiter.locked

    await response.aclose()

    assert upstream.closed and not limiter.locked


async def test_response_for_a_departed_client_is_closed_and_refunded(
    config, make_queue
):
    config.keys = ["only-key"]
    config.key_rate_limits = ["1/h"]
    upstream = FakeUpstream()

    async def answer_as_the_client_leaves(request):
        request.future.cancel()
        return UpstreamStreamingResponse(upstream)

    queue = make_queue(answer_as_the_client_leaves)
    await submit(queue, config)
    await asyncio.sleep(0.05)

    assert upstream.closed
    assert not key_limiter(queue.control, config, "only-key").request_timestamps


async def test_attempt_in_flight_is_cancelled_when_the_client_leaves(
    config, make_queue
):
    config.keys = ["only-key"]
    config.key_concurrency = False
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def never_answers(request):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    queue = make_queue(never_answers)
    _, future = await submit(queue, config)
    await started.wait()
    limiter = key_limiter(queue.control, config, "only-key")
    assert limiter.locked

    future.cancel()
    await asyncio.wait_for(cancelled.wait(), 0.5)

    assert not limiter.locked


async def test_request_whose_client_left_while_queued_never_takes_a_key(
    config, make_queue
):
    processor = Recorder()
    queue = make_queue(processor)
    request = bind(make_request(), config)
    request.future = asyncio.Future()
    request.future.cancel()
    queue._ensure_workers("mock", 1)

    await queue._queues["mock"].put(request)
    await asyncio.sleep(0.05)

    assert processor.keys == []


async def test_worker_pool_follows_max_workers_without_dropping_work(
    config, make_queue
):
    release = asyncio.Event()

    async def held(request):
        await release.wait()
        return Response(status_code=200)

    config.max_workers = 3
    queue = make_queue(held)
    futures = [(await submit(queue, config))[1] for _ in range(3)]
    await asyncio.sleep(0.05)
    assert len(queue._busy) == 3

    config.max_workers = 1
    futures.append((await submit(queue, config))[1])
    assert len(queue._worker_tasks["mock"]) == 1
    assert len(queue._retiring) == 2

    release.set()
    responses = await asyncio.wait_for(asyncio.gather(*futures), 1)
    await asyncio.sleep(0)

    assert [r.status_code for r in responses] == [200] * 4
    assert not queue._retiring


async def test_idle_workers_take_no_key(config, make_queue):
    queue = make_queue()

    queue._ensure_workers("mock", 2)
    await asyncio.sleep(0.05)

    assert queue.control.rate_limiters == {}


async def test_clear_queue_fails_queued_and_retrying_requests(config, make_queue):
    config.retry_enabled = True
    config.retry_attempts = 3
    config.retry_after = 5
    queue = make_queue(Recorder(429))
    _, retrying = await submit(queue, config)
    await asyncio.sleep(0.05)

    queue._ensure_workers("mock", 0)
    _, queued = await submit(queue, config)
    config.max_workers = 0

    assert queue.get_all_queue_sizes() == {"mock": 1}
    assert await queue.clear_all_queues() == 2
    for future in (retrying, queued):
        with pytest.raises(RuntimeError, match="queue cleared"):
            future.result()
