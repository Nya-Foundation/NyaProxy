"""
Relaying upstream responses to the client.
"""

import logging
from collections.abc import Callable

import httpx
from starlette.responses import StreamingResponse

from ..common.constants import HOP_BY_HOP_HEADERS

logger = logging.getLogger(__name__)

__all__ = [
    "UpstreamStreamingResponse",
    "apply_response_headers",
    "detect_streaming_content",
]


class UpstreamStreamingResponse(StreamingResponse):
    """
    Streams an upstream body to the client and closes the upstream when the
    body ends, the client disconnects, or the response is discarded unsent.
    """

    def __init__(self, upstream: httpx.Response):
        content_type = upstream.headers.get("content-type", "")
        media_type = (
            content_type.split(";")[0].strip().lower()
            if content_type
            else "application/octet-stream"
        )
        super().__init__(
            content=self._relay(upstream),
            status_code=upstream.status_code,
            media_type=media_type,
        )
        apply_response_headers(self, upstream.headers, streaming=True)
        self._upstream = upstream
        self._on_close: list[Callable[[], None]] = []
        self._closed = False

    @staticmethod
    async def _relay(upstream: httpx.Response):
        async for chunk in upstream.aiter_raw():
            if chunk:
                yield chunk

    def on_close(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` once the upstream is closed."""
        self._on_close.append(callback)

    async def aclose(self) -> None:
        """Close the upstream and run the callbacks. Safe to call again."""
        if self._closed:
            return
        self._closed = True
        try:
            await self._upstream.aclose()
        finally:
            # Callbacks give the upstream key back, so they must run even if
            # closing a broken stream raises or the await is cancelled.
            for callback in self._on_close:
                try:
                    callback()
                except Exception:
                    logger.exception("Stream close callback failed")

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.aclose()


def apply_response_headers(
    response, headers: httpx.Headers, *, streaming: bool
) -> None:
    """
    Copy the upstream's end-to-end headers onto ``response``, keeping
    duplicates and dropping hop-by-hop headers.
    """
    connection_tokens = {
        token.strip().lower()
        for token in headers.get("connection", "").split(",")
        if token.strip()
    }
    excluded = HOP_BY_HOP_HEADERS | connection_tokens
    if streaming:
        excluded.add("content-length")

    raw_headers = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in headers.multi_items()
        if name.lower() not in excluded
    ]
    present = {name for name, _ in raw_headers}

    # Keep Starlette's computed content-type/content-length only when the
    # upstream did not provide an end-to-end value.
    for name, value in response.raw_headers:
        if name not in present and name.decode("latin-1") not in excluded:
            raw_headers.append((name, value))
            present.add(name)

    if streaming:
        if b"cache-control" not in present:
            raw_headers.append((b"cache-control", b"no-cache"))
        if b"x-accel-buffering" not in present:
            raw_headers.append((b"x-accel-buffering", b"no"))

    response.raw_headers = raw_headers


_MEDIA_TYPES = {
    "application/vnd.apple.mpegurl",
    "application/dash+xml",
    "application/zip",
    "application/gzip",
    "application/pdf",
}


def detect_streaming_content(headers: httpx.Headers) -> bool:
    """
    Whether to relay the body chunk by chunk instead of buffering it.

    JSON is always buffered. Anything else is streamed when its length is
    unknown, or when it is range-capable media that may be large.
    """
    content_type = headers.get("content-type", "").lower().split(";")[0].strip()
    if content_type == "application/json":
        return False

    chunked = "chunked" in headers.get("transfer-encoding", "").lower()
    if chunked or headers.get("content-length") is None:
        return True

    is_media = content_type.startswith(("video/", "audio/")) or (
        content_type in _MEDIA_TYPES
    )
    return is_media and "bytes" in headers.get("accept-ranges", "").lower()
