"""The dashboard app: its page and the JSON endpoints the page polls."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from nya.dashboard import create_dashboard_app


class FakeMetrics:
    reset_called = False

    def get_all_metrics(self):
        return {"apis": {"openai": {"requests": 4}}}

    def get_recent_history(self):
        return [{"type": "response", "api_name": "openai", "status_code": 200}]

    def reset(self):
        self.reset_called = True


class FakeQueue:
    def get_all_queue_sizes(self):
        return {"openai": 2, "gemini": 0}

    def get_all_waiting_counts(self):
        return {"openai": 3}

    async def clear_queue(self, api_name):
        return 2

    async def clear_all_queues(self):
        return 5


@pytest.fixture
def metrics():
    return FakeMetrics()


@pytest.fixture
def client(metrics):
    return TestClient(create_dashboard_app(metrics, FakeQueue()))


def test_page_and_assets_are_served(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "{{" not in page.text
    assert client.get("/favicon.ico").status_code == 200
    assert client.get("/static/js/dashboard.js").status_code == 200


def test_page_links_assets_under_its_mount_path(metrics):
    root = FastAPI()
    root.mount("/dashboard", create_dashboard_app(metrics, FakeQueue()))

    assert (
        "/dashboard/static/js/dashboard.js" in TestClient(root).get("/dashboard/").text
    )


def test_read_endpoints(client):
    assert client.get("/api/metrics").json() == {"apis": {"openai": {"requests": 4}}}
    assert client.get("/api/history").json()["history"][0]["api_name"] == "openai"
    assert client.get("/api/queue").json() == {
        "queue_sizes": {"openai": 2, "gemini": 0},
        "waiting": {"openai": 3},
    }


def test_control_endpoints(client, metrics):
    assert client.post("/api/queue/clear/openai").json() == {"cleared_count": 2}
    assert client.post("/api/queue/clear").json() == {"cleared_count": 5}
    assert client.post("/api/metrics/reset").status_code == 200
    assert metrics.reset_called
