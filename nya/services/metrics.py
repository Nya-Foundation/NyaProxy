"""
Metrics collection, backed by ``prometheus_client``.

The Prometheus instruments are the single source of truth: ``/metrics``
exposes them as they are, and the dashboard reads a JSON projection of them.
The only other state is a bounded log of recent responses for the dashboard's
activity views.
"""

import time
from collections import deque
from typing import Any

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from ..utils.redaction import mask_secret

PROMETHEUS_CONTENT_TYPE = CONTENT_TYPE_LATEST

_LATENCY_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
_HISTORY_SIZE = 2000


class MetricsCollector:
    def __init__(self) -> None:
        self.start_time = time.time()
        self.registry = CollectorRegistry()
        self.request_history: deque[dict[str, Any]] = deque(maxlen=_HISTORY_SIZE)
        self._last_request: dict[str, float] = {}

        def counter(name: str, help_text: str, *labels: str) -> Counter:
            return Counter(name, help_text, ["api", *labels], registry=self.registry)

        self._requests = counter(
            "nyaproxy_requests", "Total requests received, by API."
        )
        self._responses = counter(
            "nyaproxy_responses",
            "Total responses, by API and HTTP status code.",
            "status",
        )
        self._rate_limit_hits = counter(
            "nyaproxy_rate_limit_hits", "Total rate-limit hits, by API."
        )
        self._queue_hits = counter(
            "nyaproxy_queue_hits", "Total requests routed through the queue, by API."
        )
        self._key_requests = counter(
            "nyaproxy_key_requests", "Total requests, by API and masked key id.", "key"
        )
        self._duration = Histogram(
            "nyaproxy_request_duration_seconds",
            "Upstream request duration in seconds, by API.",
            ["api"],
            buckets=_LATENCY_BUCKETS,
            registry=self.registry,
        )
        self._active = Gauge(
            "nyaproxy_active_requests",
            "Requests currently in flight, by API.",
            ["api"],
            registry=self.registry,
        )

    def record_request(self, api_name: str, api_key: str) -> None:
        """Record a request being sent upstream."""
        self._requests.labels(api=api_name).inc()
        self._active.labels(api=api_name).inc()
        self._key_requests.labels(api=api_name, key=mask_secret(api_key)).inc()
        self._last_request[api_name] = time.time()

    def record_response(
        self,
        api_name: str,
        api_key: str,
        status_code: int,
        elapsed: float,
        path: str | None = None,
    ) -> None:
        """
        Record an upstream response; status 0 means no response arrived.

        ``path`` goes to the history log only, never to a metric label: paths
        are unbounded, and a label per path would grow the series forever.
        """
        self._responses.labels(api=api_name, status=str(status_code)).inc()
        self._duration.labels(api=api_name).observe(elapsed)
        self._active.labels(api=api_name).dec()
        self.request_history.append(
            {
                "type": "response",
                "api_name": api_name,
                "key_id": mask_secret(api_key),
                "status_code": status_code,
                "elapsed_ms": elapsed * 1000,
                "path": path or "/",
                "timestamp": time.time(),
            }
        )

    def record_rate_limit_hit(self, api_name: str) -> None:
        """Record a request delayed or refused by a rate limit."""
        self._rate_limit_hits.labels(api=api_name).inc()

    def record_queue_hit(self, api_name: str) -> None:
        self._queue_hits.labels(api=api_name).inc()

    def render_prometheus(self) -> bytes:
        return generate_latest(self.registry)

    def get_recent_history(self) -> list[dict[str, Any]]:
        """The most recent responses, oldest first."""
        return list(self.request_history)

    def get_all_metrics(self) -> dict[str, Any]:
        """Totals and a per-API breakdown, in the shape the dashboard reads."""
        apis = self._per_api()

        def total(field: str) -> int:
            return sum(api[field] for api in apis.values())

        return {
            "global": {
                "total_requests": total("requests"),
                "total_errors": total("errors"),
                "total_rate_limit_hits": total("rate_limit_hits"),
                "total_queue_hits": total("queue_hits"),
                "uptime_seconds": time.time() - self.start_time,
            },
            "apis": apis,
            "timestamp": time.time(),
        }

    def reset(self) -> None:
        """Clear every metric and the history log."""
        for metric in (
            self._requests,
            self._responses,
            self._duration,
            self._active,
            self._rate_limit_hits,
            self._queue_hits,
            self._key_requests,
        ):
            metric.clear()
        self.request_history.clear()
        self._last_request.clear()
        self.start_time = time.time()

    def _per_api(self) -> dict[str, dict[str, Any]]:
        samples: dict[str, dict[str, Any]] = {}
        for metric in self.registry.collect():
            for sample in metric.samples:
                api = samples.setdefault(
                    sample.labels["api"], {"responses": {}, "key_usage": {}}
                )
                name, value = sample.name.removeprefix("nyaproxy_"), sample.value
                if name == "responses_total":
                    api["responses"][int(sample.labels["status"])] = int(value)
                elif name == "key_requests_total":
                    api["key_usage"][sample.labels["key"]] = int(value)
                elif "le" not in sample.labels:
                    api[name] = value

        apis = {}
        for api_name in sorted(samples):
            api = samples[api_name]
            count = api.get("request_duration_seconds_count", 0)
            duration = api.get("request_duration_seconds_sum", 0.0)
            apis[api_name] = {
                "requests": int(api.get("requests_total", 0)),
                # Status 0 marks a transport failure, with no HTTP response.
                "errors": sum(
                    n
                    for code, n in api["responses"].items()
                    if code >= 400 or code == 0
                ),
                "active_requests": int(api.get("active_requests", 0)),
                "avg_response_time_ms": duration / count * 1000 if count else 0.0,
                "rate_limit_hits": int(api.get("rate_limit_hits_total", 0)),
                "queue_hits": int(api.get("queue_hits_total", 0)),
                "last_request_time": self._last_request.get(api_name),
                "responses": api["responses"],
                "key_usage": api["key_usage"],
            }
        return apis
