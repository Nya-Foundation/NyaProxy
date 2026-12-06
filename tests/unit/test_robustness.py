import asyncio

import pytest
from httpx import Headers
from starlette.datastructures import URL

from nya.common.models import ProxyRequest
from nya.core.handler import RequestHandler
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


@pytest.mark.asyncio
async def test_header_processing_allows_headers_without_key_template():
    config = DummyConfig()
    handler = RequestHandler(config=config)
    request = make_request()
    request.api_key = "upstream-secret"

    await handler.process_request_headers(request)

    assert request.headers["X-Static"] == "nyaproxy"
    assert request.headers["host"] == "upstream.test"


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
