#!/usr/bin/env python3
"""
NyaProxy - A lightweight, header-based API proxy for managing authenticated upstream services.
"""

import argparse
import asyncio
import contextlib
import importlib.resources
import logging
import os
import shutil
import signal
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse, Response

from .. import __version__
from ..common.constants import (
    DEFAULT_CONFIG_NAME,
    DEFAULT_HOST,
    DEFAULT_PORT,
    SESSION_COOKIE,
)
from ..common.exceptions import ConfigurationError
from ..common.logging import configure_logging
from ..common.models import ProxyRequest
from ..config.manager import ConfigManager
from ..config.settings import Settings
from ..core.proxy import NyaProxyCore
from ..dashboard.api import DashboardAPI
from ..services.metrics import PROMETHEUS_CONTENT_TYPE, MetricsCollector
from ..services.state import load_state, resolve_state_path, save_state
from .auth import SESSION_TTL_SECONDS, AuthManager, AuthMiddleware

logger = logging.getLogger(__name__)

# Applied at import so Uvicorn's startup lines share the format too; the
# configured level and file sink are applied again once config is loaded.
configure_logging()

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


async def _client_disconnected(request: Request) -> None:
    """Return once the client has closed the connection."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


#: ``server`` sections read once at startup; changing them needs a restart.
_RESTART_ONLY_SECTIONS = ("cors", "proxy", "timeouts", "dashboard")


class NyaProxyApp:
    _loop: asyncio.AbstractEventLoop

    def __init__(
        self,
        config_path: str | None = None,
        remote_url: str | None = None,
        remote_api_key: str | None = None,
        remote_app_name: str | None = None,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
    ):
        self.host, self.port = host, port
        self.config = ConfigManager(
            config_path=config_path,
            remote_url=remote_url,
            remote_api_key=remote_api_key,
            remote_app_name=remote_app_name,
        )
        self.auth = AuthManager(config=self.config)
        self.metrics_collector = MetricsCollector()
        self.core = NyaProxyCore(
            config=self.config, metrics_collector=self.metrics_collector
        )
        self.dashboard: DashboardAPI | None = None

        self.app = self._create_main_app()

    def _create_main_app(self) -> FastAPI:
        app = FastAPI(
            title="NyaProxy",
            description="A lightweight, header-based API proxy for managing authenticated upstream services",
            lifespan=self.lifespan,
            version=__version__,
        )

        cors = self.config.settings.server.cors
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors.allow_origins,
            allow_credentials=cors.allow_credentials,
            allow_methods=cors.allow_methods,
            allow_headers=cors.allow_headers,
        )
        app.add_middleware(AuthMiddleware, auth=self.auth)

        self._setup_routes(app)
        self._mount_config_ui(app)
        self._mount_dashboard(app)
        # Registered last so the catch-all cannot shadow the mounts above.
        self._setup_proxy_routes(app)
        return app

    @contextlib.asynccontextmanager
    async def lifespan(self, app):
        logger.info("Starting NyaProxy...")
        self._loop = asyncio.get_running_loop()
        self.init_logging()
        self._warn_if_unauthenticated()
        self.restore_runtime_state()

        self.config.subscribe(self._on_settings_changed)
        self._install_reload_signal()

        yield

        logger.info("NyaProxy is shutting down...")
        # Persist first, so a restart does not reset quotas or release
        # quarantined keys.
        self.persist_runtime_state()
        await self.core.close()

    def _setup_routes(self, app: FastAPI) -> None:
        @app.get("/", include_in_schema=False)
        async def root():
            return {"message": "Welcome to NyaProxy!"}

        @app.get("/health", include_in_schema=False)
        async def health():
            return {"status": "ok"}

        @app.post("/login", include_in_schema=False)
        async def login(request: Request):
            """Exchange the master key for a session cookie."""
            try:
                body = await request.json()
                key, secure = str(body["key"]), bool(body.get("secure"))
            except Exception:
                return JSONResponse(status_code=400, content={"error": "Bad request"})

            token = self.auth.login(key)
            if token is None:
                return JSONResponse(status_code=401, content={"error": "Invalid key"})

            response = Response(status_code=204)
            response.set_cookie(
                SESSION_COOKIE,
                token,
                max_age=SESSION_TTL_SECONDS,
                path=request.scope.get("root_path") or "/",
                httponly=True,
                samesite="strict",
                secure=secure,
            )
            return response

        @app.get("/info")
        async def info():
            """Get information about the proxy."""
            apis = {
                name: {
                    "name": api.name,
                    "endpoint": api.endpoint,
                    "aliases": api.aliases,
                }
                for name, api in self.config.settings.apis.items()
            }
            return {"status": "running", "version": __version__, "apis": apis}

        @app.get("/metrics", include_in_schema=False)
        async def metrics():
            return Response(
                content=self.metrics_collector.render_prometheus(),
                media_type=PROMETHEUS_CONTENT_TYPE,
            )

    def _setup_proxy_routes(self, app: FastAPI) -> None:
        @app.api_route(
            "/api/{path:path}",
            methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
            name="proxy_request",
        )
        async def proxy_request(request: Request):
            work = asyncio.ensure_future(
                self.core.handle_request(await ProxyRequest.from_request(request))
            )
            gone = asyncio.ensure_future(_client_disconnected(request))
            try:
                await asyncio.wait({work, gone}, return_when=asyncio.FIRST_COMPLETED)
                # Nobody is left to read a reply; cancelling frees the key.
                return work.result() if work.done() else Response(status_code=499)
            finally:
                work.cancel()
                gone.cancel()

    def _warn_if_unauthenticated(self) -> None:
        if self.auth.is_auth_disabled():
            if self.host not in _LOOPBACK_HOSTS:
                logger.warning(
                    f"server.api_key is not set and NyaProxy is bound to {self.host}: "
                    "the proxy, dashboard, and config UI are reachable WITHOUT authentication. "
                    "Set server.api_key or bind to 127.0.0.1."
                )
            return

        # A blank first entry leaves no master key. Proxying still works; the
        # dashboard and config UI are locked, which is safe but baffling
        # without a warning.
        if self.auth.master_key() is None:
            logger.warning(
                "The first entry of server.api_key is empty, so no master key is "
                "configured: the dashboard and config UI will reject every key. "
                "Proxy traffic still works with the remaining keys."
            )

    def init_logging(self) -> None:
        log = self.config.settings.server.logging
        configure_logging(level=log.level, log_file=log.log_file, enabled=log.enabled)

    def _mount_config_ui(self, app: FastAPI) -> None:
        """The browser config editor, when configuration is a local file."""
        orchestrator = self.config.orchestrator
        if orchestrator is None:
            logger.info("Config UI disabled: configuration is served remotely")
            return

        app.mount("/config", orchestrator.app, name="config_app")
        logger.info(f"Config UI at http://{self.host}:{self.port}/config/ui")

    def _mount_dashboard(self, app: FastAPI) -> None:
        if not self.config.settings.server.dashboard.enabled:
            logger.info("Dashboard disabled in configuration")
            return

        self.dashboard = DashboardAPI(enable_control=True)
        self.dashboard.set_metrics_collector(self.metrics_collector)
        self.dashboard.set_request_queue(self.core.request_queue)
        self.dashboard.set_config_manager(self.config)

        app.mount("/dashboard", self.dashboard.app, name="dashboard_app")
        logger.info(f"Dashboard at http://{self.host}:{self.port}/dashboard")

    # ---------------------------------------------------------------- reload

    def _install_reload_signal(self) -> None:
        """SIGHUP re-reads the configuration source, for edits made on disk."""
        if not hasattr(signal, "SIGHUP"):
            return
        try:
            self._loop.add_signal_handler(signal.SIGHUP, self.config.reload)
        except (NotImplementedError, RuntimeError, ValueError):
            # Not the main thread, or a loop without signal support.
            logger.debug("SIGHUP reload is unavailable in this environment")

    def _on_settings_changed(self, old: Settings, new: Settings) -> None:
        # Nacho reports changes on whichever thread made them.
        self._loop.call_soon_threadsafe(self._apply_settings, old, new)

    def _apply_settings(self, old: Settings, new: Settings) -> None:
        """
        Finish a reload on the event loop.

        Requests read the new settings as soon as they are swapped in; this
        handles what is cached outside the request path.
        """
        if old.server.logging != new.server.logging:
            self.init_logging()
        if old.server.api_key != new.server.api_key:
            self.auth.sessions.clear()
        self.core.apply_settings(new)
        self._warn_if_unauthenticated()

        stale = [
            f"server.{section}"
            for section in _RESTART_ONLY_SECTIONS
            if getattr(old.server, section) != getattr(new.server, section)
        ]
        if stale:
            logger.warning(
                f"Configuration reloaded; restart NyaProxy to apply {', '.join(stale)}"
            )
        else:
            logger.info("Configuration reloaded")

    # ---------------------------------------------------------------- state

    def _state_path(self) -> Path:
        # Next to the config file rather than the working directory, so two
        # instances started from one directory do not share quotas.
        return resolve_state_path(self.config.config_path)

    def restore_runtime_state(self) -> int:
        """
        Re-apply rate-limit windows and key cool-downs from the previous run.

        Returns the number of staged limiter entries. Never fatal: cold
        counters are a degradation, refusing to start is an outage.
        """
        try:
            state = load_state(self._state_path())
            if not state:
                return 0
            staged = self.core.control.import_state(state)
            if staged:
                logger.info(f"Restored rate-limit state for {staged} limiters")
            return staged
        except Exception as e:
            logger.warning(f"Could not restore runtime state: {e}")
            return 0

    def persist_runtime_state(self) -> bool:
        """Write rate-limit windows and key cool-downs for the next run."""
        try:
            return save_state(self._state_path(), self.core.control.export_state())
        except Exception as e:
            logger.warning(f"Could not persist runtime state: {e}")
            return False


def parse_args():
    parser = argparse.ArgumentParser(
        description="NyaProxy - API proxy with dynamic token rotation"
    )
    parser.add_argument("--config", "-c", help="Path to configuration file")
    parser.add_argument("--port", "-p", type=int, help="Port to run the proxy on")
    parser.add_argument("--host", "-H", type=str, help="Host to run the proxy on")
    parser.add_argument(
        "--remote-url",
        "-r",
        type=str,
        help="Remote URL for the config server [optional]",
    )
    parser.add_argument(
        "--remote-api-key",
        "-k",
        type=str,
        help="API key for the remote config server [optional]",
    )
    parser.add_argument(
        "--remote-app-name",
        "-a",
        type=str,
        help="Name of the remote application for config [optional]",
    )
    parser.add_argument(
        "--allow-unauthenticated",
        action="store_true",
        help="Start on a non-loopback host even though server.api_key is not set",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate configuration and exit without starting the server",
    )
    # Accepted so existing commands keep working: configuration changes are
    # applied in-process now, so there is no reload supervisor to disable.
    parser.add_argument("--no-reload", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--version", action="version", version=f"NyaProxy {__version__}"
    )
    return parser.parse_args()


def _resolve_config_path(requested: str | None, *, create: bool) -> str:
    """
    The local configuration file to use.

    With nothing requested this is ``config.yaml`` in the working directory,
    seeded from the packaged starter config on a first run when ``create``.
    """
    if requested:
        if not os.path.isfile(requested):
            raise SystemExit(f"Configuration file not found: {requested}")
        return requested

    config_path = os.path.join(os.getcwd(), DEFAULT_CONFIG_NAME)
    if not os.path.exists(config_path):
        if not create:
            raise SystemExit(
                "No configuration file to validate; pass --config or create config.yaml"
            )
        starter = importlib.resources.files("nya") / DEFAULT_CONFIG_NAME
        with importlib.resources.as_file(starter) as default_config:
            shutil.copy(default_config, config_path)
        logger.warning(f"No config file provided, created a starter at {config_path}")
    return config_path


def create_app() -> FastAPI:
    """
    Application factory configured from the environment, for running under an
    external ASGI server (``uvicorn nya.server.app:create_app --factory``).
    """
    return NyaProxyApp(
        config_path=os.environ.get("CONFIG_PATH"),
        remote_url=os.environ.get("REMOTE_CONFIG_URL") or None,
        remote_api_key=os.environ.get("REMOTE_CONFIG_API_KEY") or None,
        remote_app_name=os.environ.get("REMOTE_CONFIG_APP_NAME") or None,
        host=os.environ.get("SERVER_HOST") or DEFAULT_HOST,
        port=int(os.environ.get("SERVER_PORT") or DEFAULT_PORT),
    ).app


def main():
    args = parse_args()

    # Each setting: CLI, then environment, then the built-in default.
    host = args.host or os.environ.get("SERVER_HOST") or DEFAULT_HOST
    port = int(args.port or os.environ.get("SERVER_PORT") or DEFAULT_PORT)
    remote_url = args.remote_url or os.environ.get("REMOTE_CONFIG_URL")
    config_path = None
    if not remote_url:
        config_path = _resolve_config_path(
            args.config or os.environ.get("CONFIG_PATH"), create=not args.check_config
        )

    try:
        nya_app = NyaProxyApp(
            config_path=config_path,
            remote_url=remote_url or None,
            remote_api_key=args.remote_api_key
            or os.environ.get("REMOTE_CONFIG_API_KEY"),
            remote_app_name=args.remote_app_name
            or os.environ.get("REMOTE_CONFIG_APP_NAME"),
            host=host,
            port=port,
        )
    except ConfigurationError as e:
        raise SystemExit("Invalid configuration:\n  " + "\n  ".join(e.errors)) from None

    if args.check_config:
        print(f"Configuration valid: {remote_url or config_path}")
        return

    if (
        nya_app.auth.is_auth_disabled()
        and host not in _LOOPBACK_HOSTS
        and not args.allow_unauthenticated
    ):
        raise SystemExit(
            f"Refusing to start: server.api_key is not set and the bind host is "
            f"{host}, so the proxy, dashboard, and config UI would be open to "
            "anyone who can reach it. Set server.api_key, bind to 127.0.0.1, or "
            "pass --allow-unauthenticated."
        )

    uvicorn.run(
        nya_app.app,
        host=host,
        port=port,
        timeout_keep_alive=30,
        server_header=False,
        # Uvicorn's default config would replace the shared handlers with its
        # own formatters; None leaves ours in place.
        log_config=None,
        # Forwarded client addresses are resolved by NyaProxy after checking
        # server.trusted_proxies. Letting Uvicorn do this first would allow a
        # direct client to influence request.client.host.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
