"""RequestExecutor: one upstream call, buffered or streamed, with metrics."""

import pytest

from nya.core.request import RequestExecutor
from nya.core.streaming import UpstreamStreamingResponse
from tests.unit.core_helpers import CoreConfig, FakeUpstream, bind, make_request


class FakeClient:
    def __init__(self, upstream=None, error=None):
        self.upstream, self.error = upstream, error
        self.sent = {}

    def build_request(self, **kwargs):
        self.sent = kwargs
        return kwargs

    async def send(self, request, stream):
        assert stream is True
        if self.error:
            raise self.error
        return self.upstream

    async def aclose(self):
        self.closed = True


class Metrics:
    def __init__(self):
        self.requests, self.statuses = 0, []

    def record_request(self, api_name, api_key, path):
        self.requests += 1

    def record_response(self, api_name, api_key, status_code, elapsed, path):
        self.statuses.append(status_code)


def make_executor(upstream=None, error=None):
    config = CoreConfig()
    metrics = Metrics()
    executor = RequestExecutor(config, metrics)
    executor.client = FakeClient(upstream, error)
    request = bind(
        make_request(headers={"connection": "x-hop", "x-hop": "1", "x-keep": "1"}),
        config,
    )
    request.url = "https://upstream.test/v1/chat"
    request.api_key = "key-a"
    return executor, request, metrics


async def test_json_response_is_buffered_closed_and_recorded():
    upstream = FakeUpstream(
        [b'{"a":', b"1}"], headers={"content-type": "application/json"}
    )
    executor, request, metrics = make_executor(upstream)

    response = await executor.execute(request)

    assert response.body == b'{"a":1}'
    assert upstream.closed
    assert (metrics.requests, metrics.statuses) == (1, [200])
    sent = executor.client.sent
    assert sent["url"] == request.url
    assert sent["timeout"].read == pytest.approx(4.75)
    assert [name for name, _ in sent["headers"]] == ["x-keep"]


async def test_streamed_response_is_recorded_when_its_body_closes():
    upstream = FakeUpstream(headers={"content-type": "text/event-stream"})
    executor, request, metrics = make_executor(upstream)

    response = await executor.execute(request)

    assert isinstance(response, UpstreamStreamingResponse)
    assert metrics.statuses == [] and not upstream.closed

    await response.aclose()
    assert metrics.statuses == [200] and upstream.closed


async def test_transport_failure_is_recorded_as_status_zero():
    executor, request, metrics = make_executor(error=ConnectionError("refused"))

    with pytest.raises(ConnectionError):
        await executor.execute(request)

    assert metrics.statuses == [0]


async def test_failure_while_buffering_closes_the_upstream():
    upstream = FakeUpstream(headers={"content-type": "application/json"}, fail=True)
    executor, request, metrics = make_executor(upstream)

    with pytest.raises(RuntimeError, match="stream failed"):
        await executor.execute(request)

    assert upstream.closed and metrics.statuses == [0]


async def test_client_uses_the_configured_outbound_proxy(monkeypatch):
    config = CoreConfig()
    config.proxy_enabled = True
    captured = {}

    class Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def aclose(self):
            captured["closed"] = True

    monkeypatch.setattr("nya.core.request.httpx.AsyncClient", Client)

    await RequestExecutor(config).close()

    assert captured["proxy"] == "http://proxy.test"
    assert captured["closed"] is True
