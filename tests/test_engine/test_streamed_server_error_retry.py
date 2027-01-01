"""A provider's server error sent inside a 200 stream is retried like an HTTP 500.

OpenAI answers 200 and then streams ``server_error`` ("You can retry your
request"); Anthropic streams ``api_error``. Neither carries a status code, so
both used to be unclassified and ended the turn on the first failure.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from agentos.engine import Agent, AgentConfig
from agentos.provider.anthropic import AnthropicProvider
from agentos.provider.failures import ProviderFailureKind, classify_provider_error
from agentos.provider.openai import OpenAIProvider
from agentos.provider.openai_responses import _response_failed_event


def _sse(*events: dict[str, Any]) -> bytes:
    return b"".join(f"data: {json.dumps(event)}\n\n".encode() for event in events)


_OPENAI_FAILED = _sse(
    {"error": {"message": "The server had an error.", "type": "server_error", "code": None}}
)
_OPENAI_OK = _sse({"choices": [{"delta": {"content": "hello"}, "finish_reason": "stop"}]})
_ANTHROPIC_FAILED = _sse(
    {"type": "error", "error": {"type": "api_error", "message": "Internal server error"}}
)
_ANTHROPIC_OK = _sse(
    {"type": "message_start", "message": {"usage": {"input_tokens": 1}}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hello"}},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn"},
        "usage": {"output_tokens": 1},
    },
    {"type": "message_stop"},
)


def _serve(monkeypatch: pytest.MonkeyPatch, bodies: list[bytes]) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = bodies[min(len(requests), len(bodies)) - 1]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    real_async_client = httpx.AsyncClient

    def client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "failed", "ok"),
    [
        (OpenAIProvider(api_key="test", model="gpt-4o"), _OPENAI_FAILED, _OPENAI_OK),
        (
            AnthropicProvider(api_key="test", model="claude-sonnet-4-6"),
            _ANTHROPIC_FAILED,
            _ANTHROPIC_OK,
        ),
    ],
    ids=["openai", "anthropic"],
)
async def test_the_turn_survives_one_streamed_server_error(
    monkeypatch: pytest.MonkeyPatch, provider: Any, failed: bytes, ok: bytes
) -> None:
    requests = _serve(monkeypatch, [failed, ok])
    agent = Agent(
        provider=provider,
        config=AgentConfig(max_provider_retries=1, retry_base_backoff_ms=0, retry_max_backoff_ms=0),
    )

    events = [event async for event in agent.run_turn("hi")]

    assert len(requests) == 2
    assert not [event for event in events if event.kind == "error"]
    assert any(event.kind == "done" and event.text == "hello" for event in events)


def test_a_failed_responses_stream_is_a_server_error() -> None:
    event = _response_failed_event(
        {
            "type": "response.failed",
            "response": {"error": {"code": "server_error", "message": "Please retry."}},
        }
    )

    kind = classify_provider_error("openai", None, event.code, event.message)
    assert kind is ProviderFailureKind.PROVIDER_OVERLOADED


@pytest.mark.parametrize(
    ("provider", "code", "message", "kind"),
    [
        ("openai", "server_error", "maximum context length", ProviderFailureKind.CONTEXT_OVERFLOW),
        ("openai", "invalid_request_error", "bad field", ProviderFailureKind.BAD_REQUEST),
        ("anthropic", "authentication_error", "bad key", ProviderFailureKind.AUTH_INVALID),
        ("openai", "something_else", "odd", ProviderFailureKind.UNKNOWN),
    ],
)
def test_other_errors_keep_their_kind(
    provider: str, code: str, message: str, kind: ProviderFailureKind
) -> None:
    assert classify_provider_error(provider, None, code, f"{code}: {message}") is kind
