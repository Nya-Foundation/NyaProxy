"""
Request headers: resolving the client IP and rendering upstream templates.
"""

import ipaddress
import re
from collections.abc import Iterable
from typing import Any

from httpx import Headers

from ..common.constants import EXCLUDED_REQUEST_HEADERS, SESSION_COOKIE

_VARIABLE = re.compile(r"\$\{\{([^}]+)\}\}")
_CLIENT_IP_HEADERS = (
    "x-forwarded-for",
    "x-real-ip",
    "cf-connecting-ip",
    "true-client-ip",
    "fastly-client-ip",
    "x-client-ip",
    "x-forwarded",
)


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def parse_source_ip_address(headers: Headers) -> str | None:
    """
    The client IP a forwarding proxy reported, or None.

    These headers are client-supplied, so a malformed value is ignored.
    """
    for name in _CLIENT_IP_HEADERS:
        first = headers.get(name, "").split(",")[0].strip()
        if _is_ip(first):
            return first

    forwarded = re.search(r"for=([^;,]+)", headers.get("forwarded", ""))
    if forwarded:
        ip = forwarded.group(1).strip('"').strip("[]")
        if _is_ip(ip):
            return ip
    return None


def is_trusted_proxy(peer_ip: str | None, trusted_proxies: Iterable[str]) -> bool:
    """Whether the socket peer is a listed address or inside a listed CIDR."""
    try:
        peer = ipaddress.ip_address(peer_ip or "")
    except ValueError:
        return False

    for entry in trusted_proxies or ():
        try:
            if peer in ipaddress.ip_network(str(entry), strict=False):
                return True
        except ValueError:
            continue
    return False


def extract_required_variables(header_templates: dict[str, Any]) -> set[str]:
    """Names of the ``${{variable}}`` placeholders the templates use."""
    return {
        match.group(1).strip()
        for template in header_templates.values()
        if isinstance(template, str)
        for match in _VARIABLE.finditer(template)
    }


def _without_session_cookie(cookie_header: str) -> str:
    """Drop NyaProxy's own session cookie, which is as good as the master key."""
    pairs = (pair.strip() for pair in cookie_header.split(";"))
    return "; ".join(
        pair
        for pair in pairs
        if pair and pair.partition("=")[0].strip() != SESSION_COOKIE
    )


def process_headers(
    header_templates: dict[str, Any],
    variable_values: dict[str, Any],
    original_headers: dict[str, str] | None = None,
) -> Headers:
    """
    The headers to send upstream: the client's, minus those that belong to
    its connection with NyaProxy, overlaid with the rendered templates.

    Raises:
        KeyError: A template uses a variable that has no value
    """
    headers = Headers()

    for name, value in (original_headers or {}).items():
        # Authorization authenticates the caller to NyaProxy; an upstream
        # that needs one gets it from a template.
        if name.lower() in EXCLUDED_REQUEST_HEADERS or name.lower() == "authorization":
            continue
        if name.lower() == "cookie":
            value = _without_session_cookie(value)
            if not value:
                continue
        headers[name] = value

    for name, template in header_templates.items():
        if template is not None:
            headers[name] = _VARIABLE.sub(
                lambda match: str(variable_values[match.group(1).strip()]),
                str(template),
            )
    return headers
