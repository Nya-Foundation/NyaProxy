"""
Authentication for NyaProxy: API keys, browser sessions, and the middleware
that enforces them on HTTP requests and WebSocket handshakes.
"""

import hmac
import importlib.resources
import json
import secrets
import time
from typing import TYPE_CHECKING, Dict, List, Optional

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SESSION_COOKIE = "nyaproxy_session"
SESSION_TTL_SECONDS = 7200


class SessionStore:
    """
    Browser sessions for the admin surfaces.

    The cookie holds a random token, never the master key, so the key is not
    kept anywhere a script in the page could read it. Sessions live in memory
    and end when the process restarts.
    """

    def __init__(self, ttl: float = SESSION_TTL_SECONDS):
        self.ttl = ttl
        self._expiry: Dict[str, float] = {}

    def create(self) -> str:
        now = time.monotonic()
        self._expiry = {t: exp for t, exp in self._expiry.items() if exp > now}
        token = secrets.token_urlsafe(32)
        self._expiry[token] = now + self.ttl
        return token

    def is_valid(self, token: Optional[str]) -> bool:
        return token is not None and self._expiry.get(token, 0.0) > time.monotonic()

    def clear(self) -> None:
        self._expiry.clear()


if TYPE_CHECKING:
    from nya.config import ConfigManager  # pragma: no cover


class AuthManager:
    """
    Centralized authentication manager for NyaProxy
    """

    def __init__(self, config: Optional["ConfigManager"] = None):
        """
        Initialize the authentication manager.

        Args:
            config: The configuration manager instance
        """
        self.config = config
        self.sessions = SessionStore()

    def get_api_key(self):
        """
        Get the configured API key
        """
        return self.config.settings.server.api_key

    def usable_keys(self) -> List[str]:
        """
        Configured keys that can actually authenticate, in configured order.

        Blank and non-string entries are dropped: an unset ``${VAR}`` or a
        stray ``-`` in YAML must never authenticate anything. Returns an empty
        list for an unrecognised config shape, which callers treat as
        "nothing matches" rather than "no auth".
        """
        configured_key = self.get_api_key()
        if isinstance(configured_key, str):
            configured_key = [configured_key]
        elif not isinstance(configured_key, list):
            return []

        return [
            entry.strip()
            for entry in configured_key
            if isinstance(entry, str) and entry.strip()
        ]

    def master_key(self) -> Optional[str]:
        """
        The single credential allowed on the admin surfaces.

        This is the *first configured entry*, not the first usable one: if the
        operator left it blank, the admin surfaces lock rather than silently
        promoting a proxy key to master.
        """
        configured_key = self.get_api_key()
        if isinstance(configured_key, str):
            first = configured_key
        elif isinstance(configured_key, list) and configured_key:
            first = configured_key[0]
        else:
            return None

        return first.strip() if isinstance(first, str) and first.strip() else None

    def is_auth_disabled(self) -> bool:
        """
        True when no usable API key is configured, i.e. every request is allowed.
        """
        configured_key = self.get_api_key()
        if configured_key is None:
            return True
        if isinstance(configured_key, str):
            stripped = configured_key.strip()
            return not stripped or stripped.lower() in ("none", "null")
        if isinstance(configured_key, list):
            # A list holding only blank entries is the same as no key at all.
            return not self.usable_keys()
        return False

    def verify_api_key(self, key: str, verify_master: bool = False) -> bool:
        """
        Verify if the provided key matches the configured API key.

        Args:
            key: The api key to verify
            verify_master: If True, only verify against the master key

        Returns:
            bool: True if valid, False otherwise
        """
        if not isinstance(key, str):
            raise ValueError("API key must be a string")

        # Strip the key to ensure consistent comparison
        key = key.strip()

        if self.is_auth_disabled():
            return True

        if verify_master:
            # Only the first configured key administers the proxy; a blank
            # master entry locks the admin surfaces instead of opening them.
            master = self.master_key()
            if not master:
                return False
            return self._secrets_equal(key, master)

        return any(self._secrets_equal(key, k) for k in self.usable_keys())

    @staticmethod
    def _secrets_equal(provided: str, expected: str) -> bool:
        """
        Compare two secrets in constant time to avoid timing attacks.

        ``hmac.compare_digest`` only accepts ASCII strings; a non-ASCII key
        cannot match an ASCII-only configured key anyway, so treat it as a
        mismatch instead of raising.
        """
        try:
            return hmac.compare_digest(provided, expected)
        except TypeError:
            return False

    def login(self, key: str) -> Optional[str]:
        """Start a session for the master key; None when the key is wrong."""
        if self.is_auth_disabled() or not self.verify_api_key(key, verify_master=True):
            return None
        return self.sessions.create()

    def verify_session_cookie(self, request: HTTPConnection) -> bool:
        return self.sessions.is_valid(request.cookies.get(SESSION_COOKIE))

    def verify_api_key_header(
        self, request: HTTPConnection, verify_master: bool = False
    ) -> bool:
        """
        Check the ``Authorization`` header.

        Args:
            verify_master: Accept only the master key, as the admin surfaces
                require. Proxy traffic accepts any configured key.
        """
        api_key = request.headers.get("Authorization", "")
        if api_key.startswith("Bearer "):
            api_key = api_key[7:]

        return self.verify_api_key(api_key, verify_master=verify_master)


#: Reachable without credentials: liveness, and signing in.
PUBLIC_PATHS = ("/", "/health", "/login")

#: Assets the sign-in page needs before the user has a session.
PUBLIC_ASSET_SUFFIXES = (
    "/dashboard/static/logo.svg",
    "/dashboard/favicon.ico",
    "/dashboard/static/fonts/SpaceGrotesk-var.woff2",
)

ADMIN_PREFIXES = ("/dashboard", "/config")


class AuthMiddleware:
    """
    Enforces authentication on every HTTP request and WebSocket handshake,
    including those to mounted applications.

    Pure ASGI rather than ``BaseHTTPMiddleware``, which never sees WebSocket
    connections: the config editor streams the full configuration, upstream
    keys included, over one.
    """

    def __init__(self, app: ASGIApp, auth: AuthManager):
        self.app = app
        self.auth = auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request = HTTPConnection(scope)
        is_admin_surface = self._is_admin_surface(request)

        if self._is_allowed(request, is_admin_surface):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        elif is_admin_surface:
            await self._login_page(request)(scope, receive, send)
        else:
            response = JSONResponse(
                status_code=403,
                content={"error": "Unauthorized: NyaProxy - Invalid API key"},
            )
            await response(scope, receive, send)

    @staticmethod
    def _path(request: HTTPConnection) -> str:
        """The request path without a reverse-proxy mount prefix."""
        path = request.url.path
        root_path = request.scope.get("root_path", "")
        if root_path and path.startswith(root_path):
            path = path[len(root_path) :] or "/"
        return path

    @classmethod
    def _is_admin_surface(cls, request: HTTPConnection) -> bool:
        """True for the dashboard and config UI, which require the master key."""
        path = cls._path(request)
        return any(
            path == prefix or path.startswith(f"{prefix}/") for prefix in ADMIN_PREFIXES
        )

    def _is_allowed(self, request: HTTPConnection, is_admin_surface: bool) -> bool:
        # Browsers send CORS preflight without credentials. Any other OPTIONS
        # request is proxy traffic and is authenticated like the rest.
        if (
            request.scope.get("method") == "OPTIONS"
            and "origin" in request.headers
            and "access-control-request-method" in request.headers
        ):
            return True

        path = self._path(request)
        if path in PUBLIC_PATHS or path.endswith(PUBLIC_ASSET_SUFFIXES):
            return True

        if self.auth.is_auth_disabled():
            return True

        # A session always belongs to the master key. Otherwise the admin
        # surfaces need the master key and proxy traffic any configured key.
        return self.auth.verify_session_cookie(
            request
        ) or self.auth.verify_api_key_header(request, verify_master=is_admin_surface)

    @staticmethod
    def _login_page(request: HTTPConnection):
        try:
            template_path = importlib.resources.files("nya") / "html" / "login.html"
            with template_path.open("r") as f:
                html_content = f.read()
        except (FileNotFoundError, TypeError, ImportError):
            return JSONResponse(
                status_code=500,
                content={"error": "Internal server error: Login page unavailable"},
            )

        # The template quotes these placeholders inside JS string literals;
        # substitute JSON-escaped literals so a crafted percent-encoded path
        # cannot break out of the string (reflected XSS). <> are \u-escaped
        # too so '</script>' cannot terminate the block.
        def js_literal(value: str) -> str:
            return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e")

        root_path = request.scope.get("root_path", "")
        html_content = (
            html_content.replace('"{{ return_path }}"', js_literal(request.url.path))
            .replace('"{{ login_url }}"', js_literal(root_path + "/login"))
            .replace("{{ asset_root }}", root_path + "/dashboard")
        )
        return HTMLResponse(content=html_content, status_code=401)
