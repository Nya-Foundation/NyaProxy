"""
The monitoring dashboard: one page and the JSON endpoints it polls.
"""

import importlib.resources
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from ._version import __version__

if TYPE_CHECKING:
    from .core.queue import RequestQueue
    from .services.metrics import MetricsCollector

WWW_DIR = Path(str(importlib.resources.files("nya") / "html"))


def create_dashboard_app(metrics: "MetricsCollector", queue: "RequestQueue") -> FastAPI:
    app = FastAPI(title="NyaProxy Dashboard", version=__version__)
    app.mount("/static", StaticFiles(directory=WWW_DIR / "static"), name="static")

    @app.get("/", include_in_schema=False)
    async def index(request: Request):
        html = (WWW_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(
            html.replace("{{ root_path }}", request.scope.get("root_path", ""))
        )

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(WWW_DIR / "favicon.ico")

    @app.get("/api/metrics")
    async def get_metrics():
        """Counters since the last reset, overall and per API."""
        return metrics.get_all_metrics()

    @app.get("/api/history")
    async def get_history():
        """The most recent upstream responses, oldest first."""
        return {"history": metrics.get_recent_history()}

    @app.get("/api/queue")
    async def get_queue_status():
        """Requests still queued, and those a worker holds until a key frees."""
        return {
            "queue_sizes": queue.get_all_queue_sizes(),
            "waiting": queue.get_all_waiting_counts(),
        }

    @app.post("/api/queue/clear/{api_name}")
    async def clear_queue(api_name: str):
        return {"cleared_count": await queue.clear_queue(api_name)}

    @app.post("/api/queue/clear")
    async def clear_all_queues():
        return {"cleared_count": await queue.clear_all_queues()}

    @app.post("/api/metrics/reset")
    async def reset_metrics():
        metrics.reset()
        return {"status": "ok"}

    return app
