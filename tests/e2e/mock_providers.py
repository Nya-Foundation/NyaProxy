"""
Mock upstreams shaped like the providers NyaProxy is mostly used with.

They copy what matters to a proxy: routes, authentication, error bodies, and
how responses are framed and paced. The payloads themselves are placeholders.
"""

import asyncio
import io
import json
import threading
import time
import zipfile
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, Response, StreamingResponse


@dataclass
class ProviderState:
    valid_keys: set[str]
    records: list[dict[str, Any]] = field(default_factory=list)
    #: Statuses to answer with before behaving normally, per key.
    scripted: dict[str, list[int]] = field(default_factory=dict)
    generation_seconds: float = 0.3
    #: Requests that arrived on a key that was still generating.
    concurrent_violations: int = 0
    _busy: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, request: Request, key: str, body: bytes) -> dict[str, Any]:
        entry = {
            "at": time.time(),
            "method": request.method,
            "path": request.url.path,
            "key": key,
            "headers": dict(request.headers),
            "raw": body,
            "json": json.loads(body) if body[:1] in (b"{", b"[") else None,
        }
        with self._lock:
            self.records.append(entry)
        return entry

    def next_scripted(self, key: str) -> int | None:
        with self._lock:
            statuses = self.scripted.get(key)
            return statuses.pop(0) if statuses else None

    def keys_used(self) -> list[str]:
        return [entry["key"] for entry in self.records]


def bearer(request: Request) -> str:
    return request.headers.get("authorization", "").removeprefix("Bearer ").strip()


# ------------------------------------------------------------------ OpenAI


def openai_error(status: int, message: str, kind: str, code: str | None) -> Response:
    headers = {"x-request-id": "req_mock"}
    if status == 429:
        headers["retry-after"] = "1"
    return JSONResponse(
        status_code=status,
        headers=headers,
        content={
            "error": {"message": message, "type": kind, "param": None, "code": code}
        },
    )


_OPENAI_ERRORS = {
    429: ("Rate limit reached for requests", "requests", "rate_limit_exceeded"),
    500: ("The server had an error", "server_error", None),
    503: ("The engine is currently overloaded", "server_error", None),
}


def openai_app(state: ProviderState) -> FastAPI:
    """
    An OpenAI-compatible API, served under ``/v1`` and ``/v1beta/openai``.
    """
    app = FastAPI()

    async def authorised(request: Request) -> tuple[str, bytes, Response | None]:
        key, body = bearer(request), await request.body()
        state.record(request, key, body)
        if key not in state.valid_keys:
            message = f"Incorrect API key provided: {key[:6]}***"
            return (
                key,
                body,
                openai_error(401, message, "invalid_request_error", "invalid_api_key"),
            )
        status = state.next_scripted(key)
        if status:
            return key, body, openai_error(status, *_OPENAI_ERRORS[status])
        return key, body, None

    async def models(request: Request):
        _, _, error = await authorised(request)
        return error or {
            "object": "list",
            "data": [
                {
                    "id": "gpt-4o-mini",
                    "object": "model",
                    "created": 1,
                    "owned_by": "openai",
                }
            ],
        }

    async def chat_completions(request: Request):
        key, body, error = await authorised(request)
        if error:
            return error
        payload = json.loads(body)
        if "messages" not in payload:
            return openai_error(
                400,
                "Missing required parameter: 'messages'.",
                "invalid_request_error",
                "missing_required_parameter",
            )

        words = ["Hello", " from", " the", " mock", "."]
        base = {"id": "chatcmpl-mock", "created": 1, "model": payload.get("model")}
        headers = {
            "x-request-id": "req_mock",
            "openai-processing-ms": "12",
            "x-ratelimit-remaining-requests": "99",
        }
        if not payload.get("stream"):
            return JSONResponse(
                headers=headers,
                content={
                    **base,
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "".join(words)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 9,
                        "completion_tokens": 5,
                        "total_tokens": 14,
                    },
                    "served_by": key,
                },
            )

        def chunk(delta: dict, finish_reason: str | None = None) -> bytes:
            event = {
                **base,
                "object": "chat.completion.chunk",
                "choices": [
                    {"index": 0, "delta": delta, "finish_reason": finish_reason}
                ],
            }
            return f"data: {json.dumps(event)}\n\n".encode()

        async def events():
            yield chunk({"role": "assistant", "content": ""})
            for word in words:
                await asyncio.sleep(0.1)
                yield chunk({"content": word})
            yield chunk({}, "stop")
            yield b"data: [DONE]\n\n"

        return StreamingResponse(
            events(), media_type="text/event-stream", headers=headers
        )

    async def embeddings(request: Request):
        _, body, error = await authorised(request)
        return error or {
            "object": "list",
            "model": json.loads(body).get("model"),
            "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2, 0.3]}],
            "usage": {"prompt_tokens": 3, "total_tokens": 3},
        }

    for prefix in ("/v1", "/v1beta/openai"):
        app.add_api_route(f"{prefix}/models", models, methods=["GET"])
        app.add_api_route(
            f"{prefix}/chat/completions", chat_completions, methods=["POST"]
        )
        app.add_api_route(f"{prefix}/embeddings", embeddings, methods=["POST"])
    return app


# ----------------------------------------------------------------- NovelAI


def novelai_error(status: int, message: str) -> Response:
    return JSONResponse(
        status_code=status, content={"statusCode": status, "message": message}
    )


def _image_archive() -> bytes:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("image_0.png", b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 64)
    return archive.getvalue()


IMAGE_ARCHIVE = _image_archive()
STREAM_FRAMES = [bytes([index]) * 4096 for index in range(1, 5)] + [IMAGE_ARCHIVE]


def novelai_app(state: ProviderState) -> FastAPI:
    """
    NovelAI's image API as a proxy meets it: generation is slow, the body is
    binary, and a key that is already generating is refused with 429
    "Concurrent generation is locked".
    """
    app = FastAPI()

    async def generate(request: Request, streamed: bool):
        key, body = bearer(request), await request.body()
        state.record(request, key, body)
        if key not in state.valid_keys:
            return novelai_error(401, "Invalid accessToken.")
        status = state.next_scripted(key)
        if status:
            return novelai_error(status, "Concurrent generation is locked")

        with state._lock:
            if key in state._busy:
                state.concurrent_violations += 1
                return novelai_error(429, "Concurrent generation is locked")
            state._busy.add(key)

        async def frames():
            try:
                for frame in STREAM_FRAMES:
                    await asyncio.sleep(state.generation_seconds / len(STREAM_FRAMES))
                    yield frame
            finally:
                state._busy.discard(key)

        if streamed:
            return StreamingResponse(frames(), media_type="application/octet-stream")

        try:
            await asyncio.sleep(state.generation_seconds)
        finally:
            state._busy.discard(key)
        return Response(
            IMAGE_ARCHIVE,
            media_type="binary/octet-stream",
            headers={"content-disposition": "attachment; filename=image.zip"},
        )

    @app.post("/ai/generate-image-stream")
    async def generate_image_stream(request: Request):
        return await generate(request, streamed=True)

    @app.post("/ai/generate-image")
    async def generate_image(request: Request):
        return await generate(request, streamed=False)

    @app.get("/user/subscription")
    async def subscription(request: Request):
        state.record(request, bearer(request), b"")
        return {"tier": 3, "active": True}

    return app
