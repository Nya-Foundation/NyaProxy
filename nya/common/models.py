"""
Data models for request handling in NyaProxy.
"""

import asyncio
import time
from typing import TYPE_CHECKING, Optional, Self

from httpx import Headers

if TYPE_CHECKING:
    from fastapi import Request
    from starlette.datastructures import URL

    from ..config.settings import ApiSettings


class ProxyRequest:
    """One client request and the state it gathers on its way upstream."""

    # Pinned by RequestHandler.prepare_request for the life of the request,
    # so a config reload cannot change them halfway through.
    settings: "ApiSettings"
    # Resolves to the client response; created when the request is queued.
    future: asyncio.Future

    def __init__(
        self,
        method: str,
        _url: "URL",
        headers: Headers,
        content: bytes,
        ip: str = "",
    ):
        self.method = method
        self._url = _url
        self.headers = headers
        self.content = content
        self.ip = ip

        # Lower number = higher priority (1=retry, 2=master key, 3=normal)
        self.priority = 3
        self.added_at = time.time()
        self.attempts = 0

        # Routing result; api_name stays empty when no configured API matches.
        self.api_name = ""
        self.trail_path = "/"
        self.url = ""
        self._rate_limited = False

        # Credential the client presented, and the upstream key selected.
        self.user: Optional[str] = None
        self.api_key = ""

    @classmethod
    async def from_request(cls, request: "Request") -> "ProxyRequest":
        """
        Create a ProxyRequest instance from a FastAPI Request object.
        """

        return cls(
            method=request.method,
            _url=request.url,
            headers=Headers(request.headers),
            content=await request.body(),
            ip=request.client.host if request.client else "",
        )

    def __lt__(self, other: Self):
        """
        Compare for heap ordering (priority first, then timestamp).
        """
        if self.priority != other.priority:
            return self.priority < other.priority
        return self.added_at < other.added_at
