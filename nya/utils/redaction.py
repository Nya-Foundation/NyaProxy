"""
Secret redaction for logs and metrics.
"""

from collections.abc import Mapping
from typing import Any

#: Field names whose values must never appear verbatim in logs or metrics.
SENSITIVE_FIELD_NAMES = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "apikey",
    "access-token",
    "x-access-token",
    "refresh-token",
    "token",
    "secret",
    "password",
}


def mask_secret(secret: str | None) -> str:
    """A recognisable but non-reversible label for a secret, e.g. ``abcd...wxyz``."""
    if not secret:
        return "unknown_secret"
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}...{secret[-4:]}"


def redact_sensitive_data(value: Any) -> Any:
    """Copy a mapping or sequence with the values of sensitive fields masked."""
    if isinstance(value, Mapping):
        return {
            key: (mask_secret(str(item)) if item else item)
            if str(key).lower() in SENSITIVE_FIELD_NAMES
            else redact_sensitive_data(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(redact_sensitive_data(item) for item in value)
    return value
