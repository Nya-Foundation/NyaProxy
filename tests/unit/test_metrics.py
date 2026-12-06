"""MetricsCollector: Prometheus instruments and the dashboard's JSON view."""

from nya.services.metrics import PROMETHEUS_CONTENT_TYPE, MetricsCollector


def api_metrics(collector: MetricsCollector, api_name: str = "openai") -> dict:
    return collector.get_all_metrics()["apis"][api_name]


def test_request_is_active_until_its_response():
    mc = MetricsCollector()
    mc.record_request("openai", "sk-secret-key-123")
    assert api_metrics(mc)["requests"] == 1
    assert api_metrics(mc)["active_requests"] == 1
    assert api_metrics(mc)["last_request_time"] is not None

    mc.record_response("openai", "sk-secret-key-123", 200, 0.5)
    assert api_metrics(mc)["active_requests"] == 0
    assert api_metrics(mc)["responses"] == {200: 1}


def test_errors_include_http_failures_and_transport_failures():
    mc = MetricsCollector()
    for status in (200, 200, 404, 500, 0):
        mc.record_request("openai", "key")
        mc.record_response("openai", "key", status, 0.1)

    assert api_metrics(mc)["errors"] == 3
    assert api_metrics(mc)["active_requests"] == 0


def test_average_response_time_is_in_milliseconds():
    mc = MetricsCollector()
    mc.record_response("openai", "key", 200, 0.2)
    mc.record_response("openai", "key", 200, 0.4)

    assert abs(api_metrics(mc)["avg_response_time_ms"] - 300.0) < 1.0


def test_rate_limit_and_queue_hits_are_counted():
    mc = MetricsCollector()
    mc.record_rate_limit_hit("openai")
    mc.record_rate_limit_hit("openai")
    mc.record_queue_hit("openai")

    assert api_metrics(mc)["rate_limit_hits"] == 2
    assert api_metrics(mc)["queue_hits"] == 1


def test_key_usage_is_tracked_per_masked_key():
    mc = MetricsCollector()
    mc.record_request("openai", "sk-aaaaaaaaaaaa")
    mc.record_request("openai", "sk-aaaaaaaaaaaa")
    mc.record_request("openai", "sk-bbbbbbbbbbbb")

    key_usage = api_metrics(mc)["key_usage"]
    assert sorted(key_usage.values()) == [1, 2]
    assert not any("aaaaaaaa" in key_id for key_id in key_usage)


def test_global_totals_sum_the_apis():
    mc = MetricsCollector()
    mc.record_request("openai", "key")
    mc.record_response("openai", "key", 200, 0.1)
    mc.record_request("gemini", "key")
    mc.record_response("gemini", "key", 503, 0.1)
    mc.record_queue_hit("gemini")

    metrics = mc.get_all_metrics()
    assert list(metrics["apis"]) == ["gemini", "openai"]
    assert metrics["global"]["total_requests"] == 2
    assert metrics["global"]["total_errors"] == 1
    assert metrics["global"]["total_queue_hits"] == 1
    assert metrics["global"]["uptime_seconds"] >= 0


def test_history_logs_responses_with_masked_keys():
    mc = MetricsCollector()
    mc.record_request("openai", "sk-supersecretvalue")
    mc.record_response("openai", "sk-supersecretvalue", 200, 0.1, "/v1/chat")

    (entry,) = mc.get_recent_history()
    assert entry["type"] == "response"
    assert entry["status_code"] == 200
    assert entry["path"] == "/v1/chat"
    assert "supersecret" not in entry["key_id"]


def test_reset_clears_metrics_and_history():
    mc = MetricsCollector()
    mc.record_request("openai", "key")
    mc.record_response("openai", "key", 200, 0.1)

    mc.reset()

    assert mc.get_all_metrics()["apis"] == {}
    assert mc.get_all_metrics()["global"]["total_requests"] == 0
    assert mc.get_recent_history() == []


def test_prometheus_exposition():
    mc = MetricsCollector()
    mc.record_request("openai", "key")
    mc.record_response("openai", "key", 200, 0.3)

    body = mc.render_prometheus().decode()
    assert "nyaproxy_requests_total" in body
    assert "nyaproxy_request_duration_seconds_bucket" in body
    assert 'api="openai"' in body
    assert "text/plain" in PROMETHEUS_CONTENT_TYPE
