"""
Per-API priority queues whose workers hold each request until a key is free.
"""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Optional

from ..common.constants import QUEUE_WAIT_HEARTBEAT_SECONDS
from ..common.exceptions import (
    QueueFullError,
    ReachedMaxQuotaError,
    ReachedMaxRetriesError,
    RequestExpiredError,
)
from .streaming import UpstreamStreamingResponse

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from starlette.responses import Response

    from ..common.models import ProxyRequest
    from ..services.metrics import MetricsCollector
    from .control import Lease, TrafficManager

Processor = Callable[["ProxyRequest"], Awaitable["Response"]]


class RequestQueue:
    def __init__(
        self,
        traffic_manager: "TrafficManager",
        processor: Processor,
        metrics_collector: Optional["MetricsCollector"] = None,
    ):
        """
        Args:
            processor: Makes one upstream attempt for a request that holds a key
        """
        self.control = traffic_manager
        self._processor = processor
        self.metrics_collector = metrics_collector

        self._queues: dict[str, asyncio.PriorityQueue] = {}
        self._worker_tasks: dict[str, list[asyncio.Task]] = {}
        # Workers between claiming a request and finishing it, and the ones
        # told to stop once they have: shrinking a pool never drops a request.
        self._busy: set[asyncio.Task] = set()
        self._retiring: set[asyncio.Task] = set()

        # Delayed retries are not in the priority queue while they sleep, so
        # they are tracked here for queue-control and shutdown to cancel.
        self._retry_tasks: dict[asyncio.Task, ProxyRequest] = {}

        # Requests a worker has claimed and is holding until a key or quota
        # frees. They have left the priority queue, so qsize() alone would
        # under-report the work that is waiting.
        self._waiting: dict[str, int] = {}

    async def enqueue_request(
        self, request: "ProxyRequest", priority: int | None = None
    ) -> asyncio.Future:
        """
        Queue a prepared request; the returned future resolves to its response.

        Raises:
            QueueFullError: The API's queue is at its configured size
        """
        api_name = request.api_name
        request.priority = priority or request.priority

        self._ensure_workers(api_name, request.settings.queue.max_workers)

        if self._queues[api_name].qsize() >= request.settings.queue.max_size:
            raise QueueFullError(api_name=api_name)

        request.future = asyncio.Future()
        await self._queues[api_name].put(request)

        if self.metrics_collector:
            self.metrics_collector.record_queue_hit(api_name)

        return request.future

    def _ensure_workers(self, api_name: str, count: int) -> None:
        """
        Size the API's worker pool to ``count``.

        A worker handles one request at a time, so the pool size is the API's
        concurrency limit.
        """
        self._queues.setdefault(api_name, asyncio.PriorityQueue())
        workers = self._worker_tasks.setdefault(api_name, [])

        while len(workers) < count:
            workers.append(asyncio.create_task(self._process_api_queue(api_name)))

        for task in workers[count:]:
            if task in self._busy:
                self._retiring.add(task)
            else:
                task.cancel()
        del workers[count:]

    async def _process_api_queue(self, api_name: str) -> None:
        task = asyncio.current_task()
        assert task is not None
        queue = self._queues[api_name]

        while task not in self._retiring:
            request: ProxyRequest = await queue.get()
            self._busy.add(task)
            try:
                await self._handle_claimed_request(api_name, request)
            except Exception:
                logger.exception(f"Error in queue processor for {api_name}")
                await asyncio.sleep(1)
            finally:
                self._busy.discard(task)

        self._retiring.discard(task)

    async def _handle_claimed_request(
        self, api_name: str, request: "ProxyRequest"
    ) -> None:
        # The client may have timed out or disconnected while queued.
        if request.future.done():
            return

        if self._is_request_expired(request):
            request.future.set_exception(
                RequestExpiredError(
                    api_name=api_name, wait_time=time.time() - request.added_at
                )
            )
            return

        self._waiting[api_name] = self._waiting.get(api_name, 0) + 1
        try:
            lease = await self._wait_for_key(api_name, request)
        finally:
            self._waiting[api_name] = max(0, self._waiting.get(api_name, 1) - 1)

        if lease is not None:
            await self._process_with_worker(request, lease)

    async def _wait_for_key(
        self, api_name: str, request: "ProxyRequest"
    ) -> Optional["Lease"]:
        """
        Wait until the request's quota and a key are available.

        Returns None after failing the request (expired, over quota) or when
        the client has gone away.

        Event-driven rather than polled: every constraint has a computable
        deadline (rate-limit window, cool-down, lock TTL, client quota), so
        the waiter sleeps exactly that long, and an explicit key release
        notifies the API's condition to wake it early. The condition shares
        the traffic lock, so checking, granting, and releasing are serialized.

        asyncio.Condition wakes waiters in the order they began waiting, which
        is the order workers claimed them from the priority heap, so grants
        approximate (priority, arrival) order.
        """
        api = request.settings
        limited = request._rate_limited
        recorded_hit = False
        started_waiting = time.time()
        cond = self.control.get_wait_condition(api_name)

        def _wake_on_client_exit(_future) -> None:
            # Free the worker now instead of at its next timed wake-up.
            self.control.notify_key_released(api_name)

        request.future.add_done_callback(_wake_on_client_exit)
        try:
            async with cond:
                while True:
                    client_wait = (
                        self.control.time_to_client_ready(
                            api_name, api, request.ip, request.user
                        )
                        if limited
                        else 0.0
                    )
                    remaining = api.queue.expiry_seconds - (
                        time.time() - request.added_at
                    )
                    if client_wait > max(remaining, 0.0):
                        if not request.future.done():
                            request.future.set_exception(
                                ReachedMaxQuotaError(api_name, client_wait)
                            )
                        return None

                    lease, resource_wait = None, 0.0
                    if client_wait <= 0:
                        lease, resource_wait = self.control.try_acquire(
                            api_name,
                            api,
                            rate_limited=limited,
                            ip=request.ip,
                            user=request.user,
                        )
                    if lease is not None:
                        waited = time.time() - started_waiting
                        if recorded_hit:
                            logger.debug(f"Acquired {api_name} key after {waited:.2f}s")
                        return lease

                    wait_time = max(client_wait, resource_wait)

                    # Once per waiting request, not once per pass.
                    if not recorded_hit:
                        recorded_hit = True
                        if self.metrics_collector:
                            self.metrics_collector.record_rate_limit_hit(api_name)
                        logger.debug(
                            f"Waiting for {api_name} capacity: "
                            f"~{wait_time:.2f}s until a key or quota frees"
                        )

                    if request.future.done() or self._is_request_expired(request):
                        if not request.future.done():
                            request.future.set_exception(
                                RequestExpiredError(
                                    api_name=api_name,
                                    wait_time=time.time() - request.added_at,
                                )
                            )
                        return None

                    timeout = min(
                        max(wait_time, 0.05),
                        max(remaining, 0.05),
                        QUEUE_WAIT_HEARTBEAT_SECONDS,
                    )
                    try:
                        # wait() releases the traffic lock while parked and
                        # re-acquires it on wake, timeout included.
                        await asyncio.wait_for(cond.wait(), timeout)
                    except TimeoutError:
                        pass
        finally:
            request.future.remove_done_callback(_wake_on_client_exit)

    async def _process_with_worker(
        self, request: "ProxyRequest", lease: "Lease"
    ) -> None:
        """Send one attempt upstream and settle the request or schedule a retry."""
        # The client may have gone away while this request waited for a key.
        if request.future.done():
            lease.release(refund=True)
            return

        request.api_key = lease.key
        request.attempts += 1
        attempt = asyncio.ensure_future(self._processor(request))
        try:
            # Stop waiting on the upstream as soon as the client is gone.
            await asyncio.wait(
                {attempt, request.future}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            abandoned = not attempt.done()
            if abandoned:
                attempt.cancel()
                lease.release(refund=True)
        if abandoned:
            return

        try:
            response = attempt.result()
        except Exception as e:
            lease.release(refund=True)
            if not request.future.done():
                request.future.set_exception(e)
            return

        if request.future.done():
            lease.release(refund=True)
            await self._discard(response)
            return

        status_code = response.status_code
        if status_code >= 400:
            lease.release(refund=True)
            self._block_key_for_status(request, lease, status_code)
            if self._should_retry(request, status_code):
                lease.block_key(request.settings.retry.retry_after_seconds)
                await self._discard(response)
                self._schedule_retry(request)
                return
        elif isinstance(response, UpstreamStreamingResponse):
            response.on_close(lease.complete)
        else:
            lease.complete()

        request.future.set_result(response)

    @staticmethod
    def _block_key_for_status(
        request: "ProxyRequest", lease: "Lease", status_code: int
    ) -> None:
        """Quarantine the key after a configured upstream failure."""
        blocking = request.settings.key_blocking
        if not blocking.enabled or status_code not in blocking.status_codes:
            return

        lease.block_key(blocking.duration_seconds)
        # Named by its position in the configured list, so that no part of
        # the credential reaches the log.
        keys = request.settings.keys
        logger.info(
            f"[Key Blocking] Quarantined {request.api_name} key "
            f"{keys.index(lease.key) + 1} of {len(keys)} "
            f"for {blocking.duration_seconds}s after upstream status {status_code}"
        )

    @staticmethod
    def _should_retry(request: "ProxyRequest", status_code: int) -> bool:
        retry = request.settings.retry
        return (
            retry.enabled
            and request.method.upper() in retry.retry_request_methods
            and status_code in retry.retry_status_codes
        )

    def _schedule_retry(self, request: "ProxyRequest") -> None:
        """
        Re-queue the request after the retry delay, or fail it when out of
        attempts.

        The delay runs in its own task so the worker is free for other
        traffic while the request waits.
        """
        api_name = request.api_name
        retry = request.settings.retry

        if request.future.done():
            return

        if request.attempts >= retry.attempts:
            request.future.set_exception(
                ReachedMaxRetriesError(api_name, retry.attempts)
            )
            return

        delay = random.uniform(
            0.8 * retry.retry_after_seconds, 1.6 * retry.retry_after_seconds
        )
        logger.debug(
            f"[Retry] {api_name} in {delay:.2f}s, "
            f"attempt {request.attempts}/{retry.attempts}"
        )
        task = asyncio.create_task(self._requeue_after_delay(request, delay))
        self._retry_tasks[task] = request
        task.add_done_callback(self._retry_tasks.pop)

    async def _requeue_after_delay(self, request: "ProxyRequest", delay: float) -> None:
        if delay > 0:
            await asyncio.sleep(delay)

        if request.future.done():
            return

        request.priority = 1  # retries go ahead of new requests
        await self._queues[request.api_name].put(request)

    @staticmethod
    def _is_request_expired(request: "ProxyRequest") -> bool:
        expiry_seconds = request.settings.queue.expiry_seconds
        return time.time() - request.added_at > expiry_seconds

    @staticmethod
    async def _discard(response: "Response") -> None:
        """Close an upstream response that will not reach the client."""
        if isinstance(response, UpstreamStreamingResponse):
            await response.aclose()

    async def clear_queue(self, api_name: str) -> int:
        """Fail every queued or retry-pending request of an API; returns the count."""
        error = f"Request cancelled: queue cleared for {api_name}"
        count = 0

        queue = self._queues.get(api_name)
        while queue is not None and not queue.empty():
            request = queue.get_nowait()
            if not request.future.done():
                request.future.set_exception(RuntimeError(error))
            count += 1

        retry_tasks = [
            task
            for task, request in list(self._retry_tasks.items())
            if request.api_name == api_name
        ]
        for task in retry_tasks:
            request = self._retry_tasks.get(task)
            if request and not request.future.done():
                request.future.set_exception(RuntimeError(error))
                count += 1
            task.cancel()
        if retry_tasks:
            await asyncio.gather(*retry_tasks, return_exceptions=True)

        if count:
            logger.info(f"Cleared queue for {api_name}: {count} requests cancelled")
        return count

    async def clear_all_queues(self) -> int:
        total = 0
        for api_name in list(self._queues):
            total += await self.clear_queue(api_name)
        return total

    def get_all_queue_sizes(self) -> dict[str, int]:
        return {api_name: queue.qsize() for api_name, queue in self._queues.items()}

    def get_all_waiting_counts(self) -> dict[str, int]:
        """Requests a worker is holding while it waits for a key or quota."""
        return {
            api_name: count for api_name, count in self._waiting.items() if count > 0
        }

    async def close(self) -> None:
        """Fail every pending request and stop all workers and retries."""
        await self.clear_all_queues()
        tasks = [
            *(task for workers in self._worker_tasks.values() for task in workers),
            *self._retiring,
            *self._retry_tasks.keys(),
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._worker_tasks.clear()
        self._retiring.clear()
        self._retry_tasks.clear()
