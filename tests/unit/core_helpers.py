"""Shared fakes and helpers for the nya/core unit test modules."""

from httpx import Headers
from pydantic import BaseModel
from starlette.datastructures import URL

from nya.common.models import ProxyRequest
from nya.config.settings import (
    ApiSettings,
    BodySubstitutionSettings,
    PolicySettings,
    ServerSettings,
    Settings,
)


def construct(model_cls, data):
    """Build a settings model from nested dicts without validating values,
    so tests can use limits the schema would reject (sub-second expiries)."""
    values = {}
    for name, value in data.items():
        annotation = model_cls.model_fields[name].annotation
        if isinstance(value, dict) and isinstance(annotation, type):
            if issubclass(annotation, BaseModel):
                value = construct(annotation, value)
        values[name] = value
    return model_cls.model_construct(**values)


class CoreConfig:
    """ConfigManager stand-in. Attributes may be changed at any time; the
    settings are rebuilt from them on every access."""

    api_name = "mock"

    def __init__(self):
        self.endpoint = "https://upstream.test"
        self.aliases = ["alias"]
        self.api_keys = ["master", "secondary"]
        self.key_variable = "api_key"
        self.keys = ["key-a", "key-b"]
        self.variables = {"region": ["us"]}
        self.allowed_enabled = True
        self.allowed_mode = "whitelist"
        self.allowed_paths = ["/v1/*"]
        self.allowed_methods = ["GET", "POST"]
        self.rate_limit_enabled = True
        self.rate_limit_paths = ["*"]
        self.key_rate_limits = ["1/s"]
        self.endpoint_rate_limit = "0"
        self.ip_rate_limit = "0"
        self.user_rate_limit = "0"
        self.retry_enabled = False
        self.retry_methods = ["GET"]
        self.retry_status_codes = [429]
        self.retry_after = 0
        self.retry_attempts = 2
        self.key_blocking_enabled = False
        self.key_blocking_status_codes = [403]
        self.key_blocking_duration = 300
        self.key_concurrency = True
        self.strategy = "round_robin"
        self.key_weights = []
        self.random_delay = 0
        self.body_substitution_enabled = False
        self.body_rules = []
        self.headers = {"Authorization": "Bearer ${{api_key}}"}
        self.proxy_enabled = False
        self.trusted_proxies = []
        self.queue_size = 10
        self.queue_expiry = 2
        self.max_workers = 1
        self.timeout = 5
        self.server_timeout = 10

    @property
    def settings(self) -> Settings:
        api = construct(
            ApiSettings,
            {
                "name": self.api_name,
                "endpoint": self.endpoint,
                "aliases": self.aliases,
                "headers": self.headers,
                "variables": {**self.variables, self.key_variable: self.keys},
                "key_variable": self.key_variable,
                "key_concurrency": self.key_concurrency,
                "randomness": self.random_delay,
                "load_balancing_strategy": self.strategy,
                "key_weights": self.key_weights,
                "allowed_methods": self.allowed_methods,
                "allowed_paths": {
                    "enabled": self.allowed_enabled,
                    "mode": self.allowed_mode,
                    "paths": self.allowed_paths,
                },
                "queue": {
                    "max_size": self.queue_size,
                    "max_workers": self.max_workers,
                    "expiry_seconds": self.queue_expiry,
                },
                "rate_limit": {
                    "enabled": self.rate_limit_enabled,
                    "endpoint_rate_limit": self.endpoint_rate_limit,
                    "key_rate_limits": self.key_rate_limits,
                    "ip_rate_limit": self.ip_rate_limit,
                    "user_rate_limit": self.user_rate_limit,
                    "rate_limit_paths": self.rate_limit_paths,
                },
                "retry": {
                    "enabled": self.retry_enabled,
                    "attempts": self.retry_attempts,
                    "retry_after_seconds": self.retry_after,
                    "retry_status_codes": self.retry_status_codes,
                    "retry_request_methods": self.retry_methods,
                },
                "key_blocking": {
                    "enabled": self.key_blocking_enabled,
                    "status_codes": self.key_blocking_status_codes,
                    "duration_seconds": self.key_blocking_duration,
                },
                "timeouts": {"request_timeout_seconds": self.timeout},
                "request_body_substitution": BodySubstitutionSettings(
                    enabled=self.body_substitution_enabled, rules=self.body_rules
                ),
            },
        )
        server = construct(
            ServerSettings,
            {
                "api_key": self.api_keys,
                "trusted_proxies": self.trusted_proxies,
                "proxy": {
                    "enabled": self.proxy_enabled,
                    "address": "http://proxy.test",
                },
                "timeouts": {"request_timeout_seconds": self.server_timeout},
            },
        )
        return Settings.model_construct(
            server=server,
            default_settings=PolicySettings(),
            apis={self.api_name: api},
        )

    def api(self, api_name):
        """Every API name resolves to the one configured API."""
        return self.settings.apis[self.api_name]


class _LiveSettings:
    """Resolves against the fake config on every read, so a test can change
    the config after the request was bound."""

    def __init__(self, config):
        self._config = config

    def __getattr__(self, name):
        return getattr(self._config.api(self._config.api_name), name)


def bind(request, config):
    """Mark a request as routed, the way ``prepare_request`` would."""
    request.api_name = config.api_name
    request.settings = _LiveSettings(config)
    request._rate_limited = config.rate_limit_enabled
    return request


def make_request(
    path="/api/mock/v1/chat",
    method="GET",
    headers=None,
    content=b"{}",
):
    return ProxyRequest(
        method=method,
        _url=URL(f"http://proxy.test{path}"),
        headers=Headers(headers or {"authorization": "Bearer user-key"}),
        content=content,
        ip="198.51.100.1",
    )


class FakeUpstream:
    """Stand-in for an ``httpx.Response`` opened with ``stream=True``."""

    def __init__(self, chunks=(b"ok",), status_code=200, headers=None, fail=False):
        self.status_code = status_code
        self.headers = Headers(headers or {"content-type": "text/plain"})
        self._chunks = chunks
        self.fail = fail
        self.closed = False

    async def aiter_raw(self):
        if self.fail:
            raise RuntimeError("stream failed")
        for chunk in self._chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


def acquire(control, config, **kwargs):
    """``try_acquire`` for the fake config's one API."""
    return control.try_acquire(config.api_name, config.api(""), **kwargs)


def key_limiter(control, config, key):
    return control.key_limiter(config.api_name, config.api(""), key)
