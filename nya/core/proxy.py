"""
The proxy pipeline: prepare a request, queue it for a key, send it upstream.
"""

import asyncio
import logging
import math
import random
import traceback
from typing import TYPE_CHECKING, Dict, Optional, Union

import httpx
from starlette.responses import JSONResponse, Response, StreamingResponse

from ..common.exceptions import (
    QueueFullError,
    ReachedMaxQuotaError,
    ReachedMaxRetriesError,
    RequestExpiredError,
)
from .control import TrafficManager
from .handler import RequestHandler
from .queue import RequestQueue
from .request import RequestExecutor

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..common.models import ProxyRequest
    from ..config.manager import ConfigManager
    from ..config.settings import Settings
    from ..services.metrics import MetricsCollector


class NyaProxyCore:
    """
    Runs every request through one pipeline: prepare, queue, send, respond.
    """

    def __init__(
        self,
        config: "ConfigManager",
        metrics_collector: Optional["MetricsCollector"] = None,
    ):
        self.config = config
        self.metrics_collector = metrics_collector

        self.control = TrafficManager()
        self.handler = RequestHandler(config=config)
        self.request_executor = RequestExecutor(
            config=config, metrics_collector=metrics_collector
        )
        self.request_queue = RequestQueue(
            traffic_manager=self.control,
            processor=self._process_queued_request,
            metrics_collector=metrics_collector,
        )

    def apply_settings(self, settings: "Settings") -> None:
        """Drop traffic state for APIs and keys a reload removed."""
        self.control.forget_removed(settings)

    async def close(self) -> None:
        await self.request_queue.close()
        await self.request_executor.close()

    async def handle_request(
        self, request: "ProxyRequest"
    ) -> Union[Response, JSONResponse, StreamingResponse]:
        """Proxy one request; upstream and queue failures become JSON errors."""
        try:
            self.handler.prepare_request(request)

            if not request.api_name:
                return self._error_response("NyaProxy: Unknown API endpoint", 404)

            denial = self.handler.validate_request_policy(request)
            if denial:
                status_code, message = denial
                return self._error_response(message, status_code)

            future = await self.request_queue.enqueue_request(request)
            timeout = request.settings.timeouts.request_timeout_seconds
            return await asyncio.wait_for(future, timeout=timeout)

        except ReachedMaxQuotaError as e:
            headers = (
                {"Retry-After": str(math.ceil(e.wait_time))} if e.wait_time else None
            )
            return self._error_response(e.message, 429, headers)
        except ReachedMaxRetriesError as e:
            return self._error_response(e.message, 429)
        except QueueFullError as e:
            return self._error_response(e.message, 503)
        except (asyncio.TimeoutError, RequestExpiredError):
            return self._error_response("NyaProxy: Request timed out in queue", 504)
        except httpx.TimeoutException:
            return self._error_response("NyaProxy: Upstream request timed out", 504)
        except httpx.TransportError as e:
            logger.warning(f"Upstream transport error for {request.api_name}: {e}")
            return self._error_response(
                "NyaProxy: Unable to reach upstream endpoint", 502
            )
        except Exception as e:
            logger.error(
                f"Unexpected error handling request: {e}, traceback: {traceback.format_exc()}"
            )
            return self._error_response("NyaProxy: Internal proxy error", 500)

    async def _process_queued_request(self, request: "ProxyRequest") -> Response:
        """One upstream attempt for a request that holds a key."""
        await self.handler.process_request_headers(request)
        self.handler.process_request_body(request)

        random_delay = request.settings.randomness
        if random_delay > 0:
            await asyncio.sleep(random.uniform(0, random_delay))

        return await self.request_executor.execute(request)

    def _error_response(
        self,
        message: str,
        status_code: int = 500,
        headers: Optional[Dict[str, str]] = None,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status_code, content={"error": message}, headers=headers
        )
