"""
The shipped example configurations, run against provider-shaped upstreams.

Each test loads a file from ``configs/`` as a user would, points it at a mock
of that provider, and drives it the way a real client does. Only what a test
run cannot afford is changed: the upstream address, the keys, and the pacing.
"""

import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
import yaml

from tests.e2e.conftest import PROXY_KEY, get_free_port, serve, wait_for_http
from tests.e2e.mock_providers import (
    IMAGE_ARCHIVE,
    STREAM_FRAMES,
    ProviderState,
    novelai_app,
    openai_app,
)

pytestmark = pytest.mark.e2e

CONFIGS = Path(__file__).parents[2] / "configs"
KEYS = ["sk-pool-aaaa1111", "sk-pool-bbbb2222", "sk-pool-cccc3333"]
AUTH = {"Authorization": f"Bearer {PROXY_KEY}"}
# What the official OpenAI SDK sends besides the key and the body.
SDK_HEADERS = {
    **AUTH,
    "User-Agent": "OpenAI/Python 1.99.0",
    "X-Stainless-Lang": "python",
    "X-Stainless-Retry-Count": "0",
}
CHAT = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hi"}]}
GENERATE = {
    "input": "1girl, masterpiece",
    "model": "nai-diffusion-4-5-full",
    "action": "generate",
    "parameters": {"width": 832, "height": 1216, "steps": 23, "n_samples": 1},
}


def merge(base: dict, overrides: dict) -> dict:
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = value
    return base


@pytest.fixture
def example_proxy(tmp_path):
    """Start NyaProxy from an example config; returns the URL of its one API."""
    processes = []

    def start(example: str, upstream_url: str, keys: list[str], **overrides) -> str:
        config = yaml.safe_load((CONFIGS / f"{example}.yaml").read_text())
        config["server"]["api_key"] = PROXY_KEY
        config["server"]["logging"] = {"log_file": str(tmp_path / "proxy.log")}
        ((api_name, api),) = config["apis"].items()
        api["endpoint"] = upstream_url + urlparse(api["endpoint"]).path
        api["variables"]["keys"] = keys
        merge(api, overrides)

        config_path = tmp_path / f"{example}.yaml"
        config_path.write_text(yaml.safe_dump(config, sort_keys=False))
        port = get_free_port()
        command = [sys.executable, "-m", "nya", "--config", str(config_path)]
        processes.append(
            subprocess.Popen(
                [*command, "--host", "127.0.0.1", "--port", str(port)],
                cwd=tmp_path,
                env={**os.environ, "PYTHONPATH": os.getcwd()},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        wait_for_http(f"http://127.0.0.1:{port}/health")
        return f"http://127.0.0.1:{port}/api/{api_name}"

    yield start

    for process in processes:
        process.terminate()
        process.wait(timeout=10)


# ------------------------------------------------------------------ OpenAI


@pytest.fixture
def openai(example_proxy):
    state = ProviderState(valid_keys=set(KEYS))
    with serve(openai_app(state)) as upstream:
        yield (
            example_proxy(
                "openai", upstream, KEYS, retry={"retry_after_seconds": 0.05}
            ),
            state,
        )


def test_openai_chat_completion_round_trip(openai):
    proxy, upstream = openai
    body = json.dumps(CHAT).encode()

    response = httpx.post(
        f"{proxy}/chat/completions",
        content=body,
        headers={**SDK_HEADERS, "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    completion = response.json()
    assert completion["object"] == "chat.completion"
    assert completion["choices"][0]["message"]["content"] == "Hello from the mock."
    assert completion["usage"]["total_tokens"] == 14
    assert response.headers["x-request-id"] == "req_mock"
    assert response.headers["x-ratelimit-remaining-requests"] == "99"

    (seen,) = upstream.records
    assert seen["key"] in KEYS
    assert seen["raw"] == body
    assert seen["headers"]["x-stainless-lang"] == "python"
    assert seen["headers"]["user-agent"] == "OpenAI/Python 1.99.0"
    assert PROXY_KEY not in json.dumps(seen["headers"])


def test_openai_stream_arrives_event_by_event(openai):
    proxy, _ = openai
    arrivals, events = [], []

    with httpx.stream(
        "POST", f"{proxy}/chat/completions", json={**CHAT, "stream": True}, headers=AUTH
    ) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                arrivals.append(time.monotonic())
                events.append(line.removeprefix("data: "))

    assert events[-1] == "[DONE]"
    deltas = [json.loads(event)["choices"][0]["delta"] for event in events[:-1]]
    assert (
        "".join(delta.get("content", "") for delta in deltas) == "Hello from the mock."
    )
    assert arrivals[-1] - arrivals[0] > 0.3, "the stream was buffered, not relayed"


def test_openai_alias_models_and_embeddings(openai):
    proxy, _ = openai
    alias = proxy.removesuffix("openai") + "oai"

    models = httpx.get(f"{alias}/models", headers=AUTH)
    embeddings = httpx.post(
        f"{proxy}/embeddings",
        json={"model": "text-embedding-3-small", "input": "hi"},
        headers=AUTH,
    )

    assert models.json()["data"][0]["id"] == "gpt-4o-mini"
    assert embeddings.json()["data"][0]["embedding"] == [0.1, 0.2, 0.3]


def test_openai_load_is_spread_over_the_key_pool(openai):
    proxy, upstream = openai

    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        statuses = list(
            pool.map(
                lambda _: (
                    httpx.post(
                        f"{proxy}/chat/completions", json=CHAT, headers=AUTH
                    ).status_code
                ),
                range(30),
            )
        )

    assert statuses == [200] * 30
    assert sorted(upstream.keys_used().count(key) for key in KEYS) == [10, 10, 10]


def test_openai_rate_limited_key_fails_over_unseen(openai):
    proxy, upstream = openai
    upstream.scripted = {key: [429] for key in KEYS[:2]}

    responses = [
        httpx.post(f"{proxy}/chat/completions", json=CHAT, headers=AUTH)
        for _ in range(3)
    ]

    assert [response.status_code for response in responses] == [200] * 3
    assert len(upstream.records) == 5


def test_openai_errors_reach_the_client_in_openai_format(openai):
    proxy, upstream = openai

    invalid = httpx.post(
        f"{proxy}/chat/completions", json={"model": "gpt-4o-mini"}, headers=AUTH
    )
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "missing_required_parameter"

    upstream.valid_keys.clear()
    revoked = httpx.post(f"{proxy}/chat/completions", json=CHAT, headers=AUTH)
    assert revoked.status_code == 401
    assert revoked.json()["error"]["code"] == "invalid_api_key"
    assert not any(key in revoked.text for key in KEYS)


def test_openai_requires_the_proxy_key(openai):
    proxy, upstream = openai

    for headers in ({}, {"Authorization": f"Bearer {KEYS[0]}"}):
        response = httpx.post(f"{proxy}/chat/completions", json=CHAT, headers=headers)
        assert response.status_code == 403
    assert upstream.records == []


def test_gemini_example_strips_the_fields_gemini_rejects(example_proxy):
    state = ProviderState(valid_keys=set(KEYS))
    request = {**CHAT, "frequency_penalty": 0.5, "presence_penalty": 0.2, "top_p": 0.9}

    with serve(openai_app(state)) as upstream:
        proxy = example_proxy("gemini", upstream, KEYS)
        response = httpx.post(f"{proxy}/chat/completions", json=request, headers=AUTH)

    assert response.status_code == 200
    (seen,) = state.records
    assert seen["path"] == "/v1beta/openai/chat/completions"
    assert seen["json"] == {**CHAT, "top_p": 0.9}


# ----------------------------------------------------------------- NovelAI

NOVELAI_KEYS = ["pst-novelai-aaaa1111", "pst-novelai-bbbb2222"]
# The example paces one image per key every 12s, with up to 4s of jitter.
FAST_PACING = {
    "randomness": 0.05,
    "rate_limit": {"key_rate_limit": "1/1s"},
    "retry": {"retry_after_seconds": 0.05},
}


@pytest.fixture
def novelai(example_proxy):
    state = ProviderState(valid_keys=set(NOVELAI_KEYS))
    with serve(novelai_app(state)) as upstream:

        def start(**overrides) -> str:
            return example_proxy(
                "novelai", upstream, NOVELAI_KEYS, **merge(dict(FAST_PACING), overrides)
            )

        yield start, state


def generate(proxy: str, **parameters) -> httpx.Response:
    payload = {**GENERATE, "parameters": {**GENERATE["parameters"], **parameters}}
    return httpx.post(
        f"{proxy}/ai/generate-image-stream",
        json=payload,
        headers={**AUTH, "User-Agent": "my-image-client/1.0"},
        timeout=30,
    )


def test_novelai_image_stream_round_trip(novelai):
    start, upstream = novelai
    proxy = start()

    response = generate(proxy)

    assert response.status_code == 200
    expected = hashlib.sha256(b"".join(STREAM_FRAMES)).hexdigest()
    assert hashlib.sha256(response.content).hexdigest() == expected
    assert response.content.endswith(IMAGE_ARCHIVE)

    (seen,) = upstream.records
    assert seen["key"] in NOVELAI_KEYS
    assert seen["json"] == GENERATE
    assert seen["headers"]["origin"] == "https://novelai.net"
    assert seen["headers"]["referer"] == "https://novelai.net"
    assert seen["headers"]["user-agent"].startswith("Mozilla/5.0")
    assert PROXY_KEY not in json.dumps(seen["headers"])


def test_novelai_burst_never_runs_two_generations_on_one_key(novelai):
    start, upstream = novelai
    proxy = start()

    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        statuses = [
            r.status_code for r in pool.map(lambda _: generate(proxy), range(6))
        ]

    assert statuses == [200] * 6
    assert upstream.concurrent_violations == 0
    assert sorted(upstream.keys_used().count(key) for key in NOVELAI_KEYS) == [3, 3]
    for key in NOVELAI_KEYS:
        starts = [entry["at"] for entry in upstream.records if entry["key"] == key]
        gaps = [
            later - earlier for earlier, later in zip(starts, starts[1:], strict=False)
        ]
        assert min(gaps) >= 0.9, f"key paced faster than 1/1s: {gaps}"


def test_novelai_key_locked_elsewhere_is_retried_on_another(novelai):
    start, upstream = novelai
    proxy = start()
    upstream.scripted = {NOVELAI_KEYS[0]: [429], NOVELAI_KEYS[1]: [429]}

    response = generate(proxy)

    assert response.status_code == 200
    assert len(upstream.records) == 3


def test_novelai_only_the_whitelisted_path_is_proxied(novelai):
    start, upstream = novelai
    proxy = start()

    legacy = httpx.post(f"{proxy}/ai/generate-image", json=GENERATE, headers=AUTH)
    account = httpx.get(f"{proxy}/user/subscription", headers=AUTH)

    assert legacy.status_code == account.status_code == 403
    assert upstream.records == []


def test_novelai_invalid_token_error_reaches_the_client(novelai):
    start, upstream = novelai
    proxy = start()
    upstream.valid_keys.clear()

    response = generate(proxy)

    assert response.status_code == 401
    assert response.json() == {"statusCode": 401, "message": "Invalid accessToken."}


@pytest.mark.parametrize(
    ("sent", "forwarded"),
    [
        ({"width": 832, "height": 1216, "steps": 23}, {}),
        ({"width": 1216, "height": 1216}, {"width": 832}),
        ({"width": 999, "height": 777}, {"width": 832, "height": 1216}),
        ({"steps": 50, "n_samples": 4}, {"steps": 28, "n_samples": 1}),
    ],
)
def test_novelai_opus_rules_clamp_costly_parameters(novelai, sent, forwarded):
    start, upstream = novelai
    proxy = start(request_body_substitution={"enabled": True})

    assert generate(proxy, **sent).status_code == 200

    expected = {**GENERATE["parameters"], **sent, **forwarded}
    assert upstream.records[0]["json"]["parameters"] == expected
