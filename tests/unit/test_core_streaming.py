"""Relaying upstream responses: when to stream, and closing the upstream."""

import asyncio

import pytest
from httpx import Headers
from starlette.requests import ClientDisconnect

from nya.core.streaming import (
    UpstreamStreamingResponse,
    apply_response_headers,
    detect_streaming_content,
)
from tests.unit.core_helpers import FakeUpstream

SCOPE = {"type": "http", "asgi": {"spec_version": "2.4"}}


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"content-type": "application/json"}, False),
        ({"content-type": "text/event-stream"}, True),
        ({"transfer-encoding": "chunked", "content-type": "text/plain"}, True),
        (
            {
                "accept-ranges": "bytes",
                "content-type": "video/mp4",
                "content-length": "10",
            },
            True,
        ),
        ({"content-type": "video/mp4", "content-length": "10"}, False),
        ({"content-type": "text/plain", "content-length": "10"}, False),
    ],
)
def test_detect_streaming_content(headers, expected):
    assert detect_streaming_content(Headers(headers)) is expected


async def never_disconnects():
    await asyncio.Event().wait()


async def test_body_is_relayed_then_the_upstream_is_closed_once():
    upstream = FakeUpstream([b"a", b"", b"b"], headers={"content-type": "text/x; q=1"})
    response = UpstreamStreamingResponse(upstream)
    closed, sent = [], []
    response.on_close(lambda: closed.append(True))

    async def send(message):
        sent.append(message)

    await response(SCOPE, never_disconnects, send)
    await response.aclose()

    body = b"".join(m.get("body", b"") for m in sent if m["type"].endswith("body"))
    headers = dict(sent[0]["headers"])
    assert body == b"ab"
    assert headers[b"content-type"] == b"text/x; q=1"
    assert headers[b"x-accel-buffering"] == b"no"
    assert upstream.closed and closed == [True]


async def test_client_gone_before_the_body_still_closes_the_upstream():
    upstream = FakeUpstream()
    response = UpstreamStreamingResponse(upstream)
    closed = []
    response.on_close(lambda: closed.append(True))

    async def send(message):
        raise OSError("client disconnected")

    with pytest.raises((OSError, ClientDisconnect)):
        await response(SCOPE, never_disconnects, send)

    assert upstream.closed and closed == [True]


async def test_callbacks_run_even_when_closing_the_upstream_fails():
    upstream = FakeUpstream()

    async def broken_close():
        raise RuntimeError("already broken")

    upstream.aclose = broken_close
    response = UpstreamStreamingResponse(upstream)
    closed = []
    response.on_close(lambda: 1 / 0)
    response.on_close(lambda: closed.append(True))

    with pytest.raises(RuntimeError, match="already broken"):
        await response.aclose()

    assert closed == [True]


async def test_callbacks_run_when_closing_is_cancelled():
    upstream = FakeUpstream()

    async def hanging_close():
        await asyncio.Event().wait()

    upstream.aclose = hanging_close
    response = UpstreamStreamingResponse(upstream)
    closed = []
    response.on_close(lambda: closed.append(True))

    task = asyncio.create_task(response.aclose())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert closed == [True]


def test_response_headers_keep_duplicates_and_drop_hop_by_hop():
    from starlette.responses import Response

    response = Response(content=b"ok", media_type="text/plain")
    upstream = Headers(
        [
            ("content-type", "text/plain"),
            ("set-cookie", "a=1; Path=/"),
            ("set-cookie", "b=2; Path=/"),
            ("connection", "keep-alive, x-private"),
            ("keep-alive", "timeout=5"),
            ("x-private", "remove-me"),
        ]
    )

    apply_response_headers(response, upstream, streaming=False)

    names = [name for name, _ in response.raw_headers]
    assert names.count(b"set-cookie") == 2
    assert names.count(b"content-length") == 1
    assert not {b"connection", b"keep-alive", b"x-private"} & set(names)
