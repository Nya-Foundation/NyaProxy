"""
Sends prepared requests upstream and turns the result into a client response.
"""

import logging
import time
from typing import TYPE_CHECKING, Optional

import httpx
from starlette.responses import Response

from ..common.constants import HOP_BY_HOP_HEADERS
from ..utils.formatting import format_elapsed_time, json_safe_dumps
from ..utils.redaction import redact_sensitive_data
from .streaming import (
    UpstreamStreamingResponse,
    apply_response_headers,
    detect_streaming_content,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..common.models import ProxyRequest
    from ..config.manager import ConfigManager
    from ..services.metrics import MetricsCollector


class RequestExecutor:
    """Makes exactly one upstream call per ``execute``; retries live in the queue."""

    def __init__(
        self,
        config: "ConfigManager",
        metrics_collector: Optional["MetricsCollector"] = None,
    ):
        self.config = config
        self.client = self._create_client()
        self.metrics_collector = metrics_collector

    def _create_client(self) -> httpx.AsyncClient:
        server = self.config.settings.server
        proxy_timeout = server.timeouts.request_timeout_seconds

        proxy = server.proxy.address if server.proxy.enabled else None
        return httpx.AsyncClient(
            follow_redirects=True,
            timeout=self._get_timeout(proxy_timeout),
            limits=httpx.Limits(
                max_connections=2000,
                max_keepalive_connections=500,
                keepalive_expiry=min(120.0, proxy_timeout),
            ),
            proxy=proxy or None,
        )

    async def execute(self, request: "ProxyRequest") -> Response:
        """
        Send the request upstream and return the response for the client.

        A streamed body is returned as an ``UpstreamStreamingResponse`` whose
        upstream connection stays open until the body has been relayed.
        """
        started_at = time.time()
        api_name, api_key, path = request.api_name, request.api_key, request.trail_path
        metrics = self.metrics_collector

        def record(status_code: int) -> None:
            if metrics:
                metrics.record_response(
                    api_name, api_key, status_code, time.time() - started_at, path
                )

        if metrics:
            metrics.record_request(api_name, api_key, path)

        logger.debug(f"[Request] Method: {request.method.upper()}, URL: {request.url}")

        # Status 0 records a failure that produced no HTTP response, which
        # also keeps the active-request gauge balanced.
        try:
            upstream = await self._send(request)
        except BaseException:
            record(0)
            raise

        if upstream.status_code >= 400:
            logger.debug(f"[Request] Content: {json_safe_dumps(request.content)}")
        logger.debug(
            f"[Request] Headers: {json_safe_dumps(redact_sensitive_data(request.headers))}"
        )
        logger.debug(
            f"[Response] Headers: {json_safe_dumps(redact_sensitive_data(upstream.headers))}"
        )
        logger.debug(
            f"[Response] URL: {request.url}, Status: {upstream.status_code} "
            f"({format_elapsed_time(time.time() - started_at)})"
        )

        if detect_streaming_content(upstream.headers):
            streaming = UpstreamStreamingResponse(upstream)
            streaming.on_close(lambda: record(upstream.status_code))
            return streaming

        try:
            response = await self._buffer(upstream)
        except BaseException:
            record(0)
            raise
        record(upstream.status_code)
        return response

    async def _send(self, request: "ProxyRequest") -> httpx.Response:
        """Open the upstream response without reading its body."""
        timeout = self._get_timeout(request.settings.timeouts.request_timeout_seconds)
        upstream_request = self.client.build_request(
            method=request.method,
            url=request.url,
            headers=self._prepare_request_headers(request.headers),
            content=request.content,
            timeout=timeout,
        )
        return await self.client.send(upstream_request, stream=True)

    @staticmethod
    def _get_timeout(timeout: float) -> httpx.Timeout:
        return httpx.Timeout(
            connect=5.0,
            read=timeout * 0.95,
            write=min(60.0, timeout * 0.2),
            pool=10.0,
        )

    @staticmethod
    async def _buffer(upstream: httpx.Response) -> Response:
        """Read the whole upstream body, undecoded, into a client response."""
        try:
            content_type = upstream.headers.get("content-type", "")
            media_type = (
                content_type.split(";")[0].strip().lower()
                if content_type
                else "application/json"
            )
            body = b"".join([chunk async for chunk in upstream.aiter_raw()])
        finally:
            await upstream.aclose()

        response = Response(
            content=body, status_code=upstream.status_code, media_type=media_type
        )
        apply_response_headers(response, upstream.headers, streaming=False)
        return response

    async def close(self) -> None:
        await self.client.aclose()

    @staticmethod
    def _prepare_request_headers(headers: httpx.Headers):
        """Strip hop-by-hop headers before sending the upstream request."""
        connection_tokens = {
            token.strip().lower()
            for token in headers.get("connection", "").split(",")
            if token.strip()
        }
        excluded = HOP_BY_HOP_HEADERS | connection_tokens
        return [
            (name, value)
            for name, value in headers.multi_items()
            if name.lower() not in excluded
        ]
