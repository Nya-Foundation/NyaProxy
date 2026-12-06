"""
Typed configuration for NyaProxy.

These models are the single source of truth for defaults, validation, and the
JSON Schema shipped as ``nya/schema.json``. A ``Settings`` instance is an
immutable snapshot: reloading builds a new one rather than mutating in place.
"""

import re
from functools import cached_property
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

__all__ = [
    "ApiSettings",
    "PolicySettings",
    "ServerSettings",
    "Settings",
    "format_validation_error",
    "json_schema",
]

TEMPLATE_VARIABLE = re.compile(r"\$\{\{([^}]+)\}\}")

Method = Literal["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"]
RateLimit = Annotated[
    str, StringConstraints(pattern=r"^(0|(\d+)/((\d+[smhd])|[smhd]))$")
]
RouteSegment = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]+$")]
ErrorStatus = Annotated[int, Field(ge=400, le=599)]

ALL_METHODS: list[Method] = ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------- server


class CorsSettings(_Model):
    allow_origins: list[str] = ["*"]
    allow_credentials: bool = False
    allow_methods: list[Method] = ["GET", "POST", "PUT", "DELETE", "OPTIONS"]
    allow_headers: list[str] = ["Content-Type", "Authorization"]

    @model_validator(mode="after")
    def _no_wildcard_with_credentials(self):
        if self.allow_credentials and "*" in self.allow_origins:
            raise ValueError(
                "allow_origins: wildcard origin cannot be used when "
                "allow_credentials is true"
            )
        return self


class LoggingSettings(_Model):
    enabled: bool = True
    level: Literal[
        "debug", "info", "warning", "error", "DEBUG", "INFO", "WARNING", "ERROR"
    ] = "INFO"
    log_file: str = "app.log"


class OutboundProxySettings(_Model):
    enabled: bool = Field(False, description="Send upstream requests via a proxy")
    address: str = Field("", description="Proxy URI, e.g. socks5://user:pass@host:1080")


class DashboardSettings(_Model):
    enabled: bool = True


class TimeoutSettings(_Model):
    request_timeout_seconds: int = Field(300, ge=1)


class ServerSettings(_Model):
    api_key: Union[
        None,
        Annotated[str, StringConstraints(min_length=1)],
        Annotated[
            list[Annotated[str, StringConstraints(min_length=1)]], Field(min_length=1)
        ],
    ] = Field(
        None,
        description=(
            "Key or keys that authenticate clients. The first one is the master "
            "key for the dashboard and config UI. Unset disables authentication."
        ),
    )
    logging: LoggingSettings = LoggingSettings()
    proxy: OutboundProxySettings = OutboundProxySettings()
    dashboard: DashboardSettings = DashboardSettings()
    trusted_proxies: list[str] = Field(
        [],
        description=(
            "Proxy IP addresses or CIDR networks trusted to supply client-IP headers"
        ),
    )
    cors: CorsSettings = CorsSettings()
    timeouts: TimeoutSettings = TimeoutSettings()

    @property
    def master_key(self) -> Optional[str]:
        """
        The first configured key, or None when it is absent or blank.

        A blank first entry locks the admin surfaces instead of promoting the
        next key to master.
        """
        first = self.api_key[0] if isinstance(self.api_key, list) else self.api_key
        return first.strip() or None if isinstance(first, str) else None


# ---------------------------------------------------------------- per-API policy


class AllowedPathsSettings(_Model):
    enabled: bool = False
    mode: Literal["whitelist", "blacklist"] = "whitelist"
    paths: list[str] = Field(
        ["*"], description="Exact paths; a trailing * performs a prefix match"
    )


class QueueSettings(_Model):
    max_size: int = Field(200, ge=1, description="Queued requests allowed per API")
    max_workers: int = Field(
        10, ge=1, description="Concurrent upstream requests per API"
    )
    expiry_seconds: float = Field(
        300, ge=1, description="How long a request may wait before it expires"
    )


class RateLimitSettings(_Model):
    """Limits use the form '10/m', '1/5s', or '0' for unlimited."""

    enabled: bool = False
    endpoint_rate_limit: RateLimit = "0"
    key_rate_limit: RateLimit = "0"
    key_rate_limits: list[RateLimit] = Field(
        [],
        description=(
            "Per-key limits enforced together, e.g. ['40/m', '1000/d']. "
            "Takes precedence over key_rate_limit."
        ),
    )
    ip_rate_limit: RateLimit = "0"
    user_rate_limit: RateLimit = "0"
    rate_limit_paths: list[str] = Field(
        ["*"], description="Paths the limits apply to; trailing * is a prefix match"
    )

    @property
    def key_limits(self) -> list[str]:
        return self.key_rate_limits or [self.key_rate_limit]


class RetrySettings(_Model):
    enabled: bool = True
    mode: Optional[Literal["default", "backoff", "key_rotation"]] = Field(
        None,
        deprecated=True,
        description="Deprecated and ignored; kept so existing configs validate.",
    )
    attempts: int = Field(3, ge=0)
    retry_after_seconds: float = Field(1.0, ge=0)
    retry_status_codes: list[int] = [429, 500, 502, 503, 504]
    retry_request_methods: list[Method] = ["GET", "POST", "PUT", "DELETE", "PATCH"]


class KeyBlockingSettings(_Model):
    enabled: bool = Field(
        False, description="Quarantine an upstream key after the listed statuses"
    )
    status_codes: list[ErrorStatus] = Field([403], min_length=1)
    duration_seconds: float = Field(300.0, gt=0)


class SubstitutionCondition(BaseModel):
    field: str = Field(description="JMESPath to the field to evaluate")
    operator: Literal[
        "eq",
        "ne",
        "gt",
        "lt",
        "ge",
        "le",
        "in",
        "nin",
        "like",
        "nlike",
        "contains",
        "ncontains",
        "between",
        "nbetween",
        "startswith",
        "endswith",
        "exists",
        "nexists",
        "isnull",
        "notnull",
    ]
    value: Any = None


class SubstitutionRule(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    operation: Literal["set", "remove"]
    path: str = Field(description="JMESPath expression targeting the field")
    value: Any = None
    conditions: list[SubstitutionCondition] = []


class BodySubstitutionSettings(_Model):
    enabled: bool = False
    rules: list[SubstitutionRule] = []


class PolicySettings(_Model):
    """Settings every API has; ``default_settings`` supplies shared values."""

    key_variable: str = Field(
        "keys", description="Name of the variable that holds the upstream keys"
    )
    key_concurrency: bool = Field(
        True, description="Whether one key may serve several requests at once"
    )
    randomness: float = Field(
        0.0, ge=0, description="Maximum random delay in seconds before a request"
    )
    load_balancing_strategy: Literal[
        "round_robin", "random", "least_requests", "fastest_response", "weighted"
    ] = "round_robin"
    allowed_paths: AllowedPathsSettings = AllowedPathsSettings()
    allowed_methods: list[Method] = ALL_METHODS
    queue: QueueSettings = QueueSettings()
    rate_limit: RateLimitSettings = RateLimitSettings()
    retry: RetrySettings = RetrySettings()
    key_blocking: KeyBlockingSettings = KeyBlockingSettings()
    timeouts: TimeoutSettings = TimeoutSettings()
    request_body_substitution: BodySubstitutionSettings = BodySubstitutionSettings()


class ApiSettings(PolicySettings):
    name: str = Field(description="Human-readable API name")
    endpoint: Annotated[str, StringConstraints(pattern=r"^https?://.+")]
    aliases: list[Annotated[str, StringConstraints(pattern=r"^/?[a-zA-Z0-9_-]+$")]] = (
        Field([], description="Extra route segments that reach this API")
    )
    headers: dict[str, str] = Field(
        min_length=1, description="Upstream headers; values may use ${{variable}}"
    )
    variables: dict[
        str, Annotated[list[Union[str, int, float]], Field(min_length=1)]
    ] = Field(min_length=1)
    key_weights: list[int] = Field(
        [],
        description=("Selection weights in key order, used by the 'weighted' strategy"),
    )

    @field_validator("aliases")
    @classmethod
    def _strip_leading_slash(cls, aliases: list[str]) -> list[str]:
        return [alias.removeprefix("/") for alias in aliases]

    @model_validator(mode="after")
    def _check_variables(self):
        if self.key_variable not in self.variables:
            raise ValueError(f"variables: missing key variable '{self.key_variable}'")

        for header_name, template in self.headers.items():
            for variable in TEMPLATE_VARIABLE.findall(template):
                if variable.strip() not in self.variables:
                    raise ValueError(
                        f"headers.{header_name}: references undefined "
                        f"variable '{variable.strip()}'"
                    )

        if self.load_balancing_strategy == "weighted":
            if len(self.key_weights) != len(self.keys):
                raise ValueError(
                    f"key_weights: expected {len(self.keys)} weights, "
                    f"got {len(self.key_weights)}"
                )
            if not any(weight > 0 for weight in self.key_weights):
                raise ValueError("key_weights: at least one weight must be positive")
        return self

    def values(self, variable: str) -> list[str]:
        return [str(value) for value in self.variables.get(variable, [])]

    @cached_property
    def keys(self) -> list[str]:
        return self.values(self.key_variable)

    @cached_property
    def body_rules(self) -> list[dict[str, Any]]:
        """Substitution rules in the dict form the engine consumes."""
        subst = self.request_body_substitution
        if not subst.enabled:
            return []
        return [rule.model_dump(exclude_unset=True) for rule in subst.rules]


# ---------------------------------------------------------------- root


def _merge(base: dict, override: dict) -> dict:
    """Overlay ``override`` on ``base``; nested mappings merge, the rest replace."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


class Settings(_Model):
    model_config = ConfigDict(
        extra="forbid", frozen=True, title="NyaProxy Configuration"
    )

    server: ServerSettings = ServerSettings()
    default_settings: PolicySettings = PolicySettings()
    apis: dict[RouteSegment, ApiSettings] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _inherit_defaults(cls, data: Any) -> Any:
        """Resolve each API against ``default_settings`` before validation."""
        if not isinstance(data, dict):
            return data
        defaults, apis = data.get("default_settings"), data.get("apis")
        if not isinstance(defaults, dict) or not isinstance(apis, dict):
            return data
        resolved = {
            name: _merge(defaults, api) if isinstance(api, dict) else api
            for name, api in apis.items()
        }
        return {**data, "apis": resolved}

    @model_validator(mode="after")
    def _unique_routes(self):
        self.routes  # noqa: B018 - raises on a duplicate route
        return self

    @cached_property
    def routes(self) -> dict[str, str]:
        """Route segment (API name or alias) to API name."""
        routes = {name: name for name in self.apis}
        for name, api in self.apis.items():
            for alias in api.aliases:
                owner = routes.setdefault(alias, name)
                if owner != name:
                    raise ValueError(
                        f"apis.{name}.aliases: route '{alias}' is already "
                        f"claimed by '{owner}'"
                    )
        return routes


def format_validation_error(error: ValidationError) -> list[str]:
    """One ``path: message`` line per problem, for logs and CLI output."""
    lines = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "root"
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"{location}: {message}")
    return lines


def json_schema() -> dict[str, Any]:
    """JSON Schema of the configuration file."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **Settings.model_json_schema(),
    }
