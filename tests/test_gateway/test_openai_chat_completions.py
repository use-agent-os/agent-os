"""OpenAI-compatible ``/v1/models`` and ``/v1/chat/completions`` (``gateway.openai_compat``).

The end-to-end tests drive a request through the real HTTP app (every
middleware), the real ``TaskRuntime``, session store and boot's own turn
dispatch (``boot.dispatch_task_runtime_turn``): only the model is scripted, a
turn runner that streams engine events the way ``TurnRunner.run`` does.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agentos.config_roots import (
    AGENT_REFUSED_CONFIG_ROOTS,
    OPERATOR_ONLY_CONFIG_ROOTS,
    UNBOUND_REFUSED_CONFIG_ROOTS,
)
from agentos.engine.types import DoneEvent, ErrorEvent, TextDeltaEvent
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.boot import dispatch_task_runtime_turn
from agentos.gateway.config import (
    AuthConfig,
    GatewayConfig,
    GatewayConfigError,
    GatewayHttpConfig,
    GatewayServeConfig,
    RateLimitConfig,
    chat_completions_auth_problem,
    enforce_public_bind_auth_guard,
)
from agentos.gateway.config_commit import refuse_any_agent_binding_change
from agentos.gateway.openai_compat import (
    API_CALLER_KIND,
    USER_KEY_FILE,
    OpenAIError,
    build_turn_message,
    user_hash_key,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.authority import operator_caller
from agentos.tools.types import CallerKind

TOKEN = "openai-compat-test-token-0123456789"
REPLY = "Hello from the agent."
#: A model the active provider lists (``_Models``): what ``X-AgentOS-Model`` may name.
BACKEND_MODEL = "vendor/fast-1"


class _Agents:
    async def list_agents(self, *, include_builtin: bool = True) -> list[dict[str, Any]]:
        return [
            {"id": "main", "enabled": True},
            {"id": "helper", "enabled": True},
            {"id": "off", "enabled": False},
        ]


class _ScriptedModel:
    """``TurnRunner.run``'s contract: an async stream of engine events for one turn.

    ``tool_script`` makes the first turn call real tools: each call goes
    through the tool registry's dispatch (policy chain, gates, the tool
    itself) under the context the gateway built for the turn, after the
    runtime surface is resolved as the engine does.
    """

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.calls: list[dict[str, Any]] = []
        self.error: str | None = None
        self.tool_script: list[tuple[str, dict[str, Any]]] = []
        self.ctx_patch: dict[str, Any] = {}
        self.tool_results: list[tuple[str, Any]] = []
        #: An error event delivered to the request's own sink before the turn runs.
        self.stray_error: str | None = None
        #: Set to hold every turn until the event is set (a turn still running).
        self.block: asyncio.Event | None = None
        self.before_done: asyncio.Event | None = None

    async def _run_tools(self, ctx: Any) -> None:
        from dataclasses import replace

        from agentos.tool_boundary import ToolCall
        from agentos.tools.dispatch import build_tool_handler
        from agentos.tools.policy_runtime import (
            ToolSurfaceCapabilities,
            resolve_runtime_tool_surface,
        )
        from agentos.tools.registry import get_default_registry

        ctx = resolve_runtime_tool_surface(
            ctx,
            capabilities=ToolSurfaceCapabilities(
                session_manager=True, task_runtime=True, scheduler=True, gateway_config=True
            ),
        )
        if self.ctx_patch:
            ctx = replace(ctx, **self.ctx_patch)
        handler = build_tool_handler(get_default_registry(), ctx)
        script, self.tool_script = self.tool_script, []
        for index, (name, args) in enumerate(script):
            result = await handler(
                ToolCall(tool_use_id=f"t{index}", tool_name=name, arguments=args)
            )
            self.tool_results.append((name, result))

    async def run(self, message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append({"message": message, "session_key": session_key, **kwargs})
        if self.tool_script:
            await self._run_tools(kwargs["tool_context"])
        if self.block is not None:
            await self.block.wait()
        if self.error is not None:
            yield ErrorEvent(message=self.error, code="provider_error")
            yield DoneEvent(text="")
            return
        if self.before_done is not None:
            yield TextDeltaEvent(text="[[reply_to_")
            yield TextDeltaEvent(text="current]] ")
        yield TextDeltaEvent(text=REPLY)
        if self.before_done is not None:
            await self.before_done.wait()
        await self.manager.append_message(session_key, role="assistant", content=REPLY)
        yield DoneEvent(text=REPLY, input_tokens=11, output_tokens=7)


def _config(**http: Any) -> GatewayConfig:
    rate_limit = http.pop("rate_limit", None)
    extra: dict[str, Any] = {"rate_limit": rate_limit} if rate_limit is not None else {}
    return GatewayConfig(
        auth=AuthConfig(mode="token", token=TOKEN),
        gateway=GatewayServeConfig(http=GatewayHttpConfig(chat_completions=True, **http)),
        **extra,
    )


@pytest.fixture(autouse=True)
def _surface() -> Any:
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


class _Models:
    """The active provider's ``/models`` listing, as ``ModelSelector.list_models`` gives it."""

    def __init__(self) -> None:
        self.listings = 0

    async def list_models(self) -> list[dict[str, Any]]:
        self.listings += 1
        return [
            {"provider": "openrouter", "model_id": BACKEND_MODEL},
            {"provider": "elsewhere", "model_id": "elsewhere/model"},
        ]


async def _gateway(
    storage: SessionStorage, config: GatewayConfig, *, provider_selector: Any = None
) -> SimpleNamespace:
    manager = SessionManager(storage, inject_time_prefix=False)
    model = _ScriptedModel(manager)
    emitted: list[tuple[str, str, dict[str, Any]]] = []

    async def emit(session_key: str, name: str, payload: dict[str, Any]) -> None:
        emitted.append((session_key, name, payload))

    async def handler(run: Any) -> None:
        if model.stray_error is not None and run.stream_event_sink is not None:
            # An error the engine reported and recovered from, mid-turn.
            await run.stream_event_sink(ErrorEvent(message=model.stray_error, code="fallback"))
        await dispatch_task_runtime_turn(
            run,
            config=config,
            session_manager=manager,
            turn_runner=model,
            event_emitter=emit,
        )

    runtime = TaskRuntime(
        storage=storage, turn_handler=handler, max_concurrency=2, running_heartbeat_interval_s=None
    )
    app = create_gateway_app(
        config,
        session_manager=manager,
        task_runtime=runtime,
        agent_registry=_Agents(),
        provider_selector=provider_selector,
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"authorization": f"Bearer {TOKEN}"},
    )
    return SimpleNamespace(
        client=client,
        runtime=runtime,
        manager=manager,
        model=model,
        storage=storage,
        config=config,
        app=app,
        models=provider_selector,
    )


@pytest.fixture
async def gw(storage: SessionStorage) -> AsyncIterator[SimpleNamespace]:
    # ``llm.provider`` is ``openrouter`` by default: ``_Models`` lists its models.
    gateway = await _gateway(storage, _config(), provider_selector=_Models())
    yield gateway
    await gateway.client.aclose()
    await gateway.runtime.shutdown()


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "agentos",
        "messages": [{"role": "user", "content": "Hi there"}],
    }
    body.update(overrides)
    return body


async def _session_keys(storage: SessionStorage) -> list[str]:
    return [node.session_key for node in await storage.list_sessions()]


# ── Off by default ───────────────────────────────────────────────────────────


def test_endpoints_are_off_by_default() -> None:
    assert GatewayConfig().gateway.http == GatewayHttpConfig(
        chat_completions=False, max_body_bytes=4 * 1024 * 1024, read_timeout_s=60.0
    )


async def test_routes_are_not_registered_unless_enabled() -> None:
    app = create_gateway_app(GatewayConfig(auth=AuthConfig(mode="token", token=TOKEN)))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"authorization": f"Bearer {TOKEN}"},
    ) as client:
        assert (await client.get("/v1/models")).status_code == 404
        assert (await client.post("/v1/chat/completions", json=_body())).status_code in (404, 405)


async def test_a_live_reload_turning_it_off_answers_404(gw: SimpleNamespace) -> None:
    # A reload mutates the app's config object in place.
    gw.config.gateway.http.chat_completions = False
    resp = await gw.client.get("/v1/models")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


# ── /v1/models ───────────────────────────────────────────────────────────────


async def test_models_lists_the_enabled_agents(gw: SimpleNamespace) -> None:
    resp = await gw.client.get("/v1/models")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["object"] == "list"
    assert [m["id"] for m in payload["data"]] == ["agentos", "agentos/main", "agentos/helper"]
    assert all(m["object"] == "model" and m["owned_by"] == "agentos" for m in payload["data"])


async def test_models_needs_the_token(gw: SimpleNamespace) -> None:
    resp = await gw.client.get("/v1/models", headers={"authorization": "Bearer wrong"})
    assert resp.status_code == 401


# ── /v1/chat/completions: the real turn path ────────────────────────────────


async def test_a_stateless_completion_runs_a_real_turn_and_leaves_no_session(
    gw: SimpleNamespace,
) -> None:
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(
            messages=[
                {"role": "system", "content": "Answer in one line."},
                {"role": "user", "content": "What is 2+2?"},
                {"role": "assistant", "content": "4"},
                {"role": "user", "content": [{"type": "text", "text": "And 3+3?"}]},
            ]
        ),
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["object"] == "chat.completion"
    assert payload["id"].startswith("chatcmpl-")
    assert payload["model"] == "agentos"
    assert payload["choices"] == [
        {"index": 0, "message": {"role": "assistant", "content": REPLY}, "finish_reason": "stop"}
    ]
    assert payload["usage"] == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    assert "x-agentos-session-key" not in resp.headers

    [call] = gw.model.calls
    assert call["session_key"].startswith("agent:main:openai:")
    sent = call["message"]
    # System text leads as this turn's instructions; earlier turns are folded in.
    assert sent.index("Answer in one line.") < sent.index("user: What is 2+2?")
    assert "assistant: 4" in sent
    assert sent.rstrip().endswith("And 3+3?")
    # The throwaway session is gone once the answer is in.
    assert call["session_key"] not in await _session_keys(gw.storage)
    # ...with its task rows: nothing of the request is left behind.
    assert await gw.runtime.list() == []


async def test_user_maps_to_a_hashed_session_that_gets_only_the_new_message(
    gw: SimpleNamespace,
) -> None:
    user = "alice@example.com"
    first = await gw.client.post("/v1/chat/completions", json=_body(user=user))
    assert first.status_code == 200, first.text
    key = first.headers["x-agentos-session-key"]
    # Keyed with this gateway's own secret, not a bare hash anyone can recompute.
    secret = user_hash_key(gw.config)
    digest = hmac.new(secret, user.encode(), hashlib.sha256).hexdigest()[:32]
    assert key == f"agent:main:openai-user:{digest}"
    assert hashlib.sha256(user.encode()).hexdigest()[:32] not in key
    assert "alice" not in key
    assert key in await _session_keys(gw.storage)

    history = [
        {"role": "user", "content": "Hi there"},
        {"role": "assistant", "content": REPLY},
        {"role": "user", "content": "Second question"},
    ]
    second = await gw.client.post("/v1/chat/completions", json=_body(user=user, messages=history))
    assert second.status_code == 200, second.text
    assert gw.model.calls[1]["session_key"] == key
    # The session already holds the earlier turns: only the new message is sent.
    assert gw.model.calls[1]["message"] == "Second question"


async def test_session_header_wins_and_names_a_session_this_api_keeps(
    gw: SimpleNamespace,
) -> None:
    other = await gw.client.post(
        "/v1/chat/completions",
        json=_body(model="agentos/helper"),
        headers={"x-agentos-session-key": "agent:main:openai-editor"},
    )
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "invalid_session_key"
    bare = await gw.client.post(
        "/v1/chat/completions",
        json=_body(),
        headers={"x-agentos-session-key": "agent:main:openai-"},
    )
    assert bare.status_code == 400
    assert gw.model.calls == []

    ok = await gw.client.post(
        "/v1/chat/completions",
        json=_body(model="agentos/helper", user="ignored-when-header-set"),
        headers={"x-agentos-session-key": "agent:helper:openai-editor"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.headers["x-agentos-session-key"] == "agent:helper:openai-editor"
    assert gw.model.calls[0]["session_key"] == "agent:helper:openai-editor"
    assert gw.model.calls[0]["agent_id"] == "helper"
    node = await gw.storage.get_session("agent:helper:openai-editor")
    assert node is not None and node.origin == {"kind": "openai"}
    again = await gw.client.post(
        "/v1/chat/completions",
        json=_body(model="agentos/helper"),
        headers={"x-agentos-session-key": "agent:helper:openai-editor"},
    )
    assert again.status_code == 200, again.text


@pytest.mark.parametrize(
    "name",
    [
        "a:b",  # reads as another part of a key
        "user:alice",  # not a key this gateway made
        "user:" + "A" * 32,
        "user:" + "0" * 32 + ":main",
        "x:subagent:1",
        "a/b",
        "a b",
        "caf\u00e9".encode().decode("latin-1"),
    ],
)
async def test_a_session_name_has_a_plain_charset(gw: SimpleNamespace, name: str) -> None:
    before = await _session_keys(gw.storage)
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(),
        headers={"x-agentos-session-key": f"agent:main:openai-{name}".encode("latin-1")},
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_session_key"
    assert gw.model.calls == []
    assert await _session_keys(gw.storage) == before


async def test_a_plain_name_and_the_echoed_user_key_are_accepted(gw: SimpleNamespace) -> None:
    named = "agent:main:openai-My.editor_2-b"
    ok = await gw.client.post(
        "/v1/chat/completions", json=_body(), headers={"x-agentos-session-key": named}
    )
    assert ok.status_code == 200, ok.text
    assert ok.headers["x-agentos-session-key"] == named

    first = await gw.client.post("/v1/chat/completions", json=_body(user="alice"))
    echoed = first.headers["x-agentos-session-key"]
    again = await gw.client.post(
        "/v1/chat/completions", json=_body(), headers={"x-agentos-session-key": echoed}
    )
    assert again.status_code == 200, again.text
    assert again.headers["x-agentos-session-key"] == echoed


@pytest.mark.parametrize(
    "key",
    [
        "agent:main:main",  # the operator's main chat
        "agent:main:webchat:control",  # a console chat
        "agent:main:telegram:direct:4242",  # an owner DM
        "agent:main:telegram:group:-1001",  # a channel
        "agent:main:subagent:abc123",  # a subagent
        "agent:main:cron:daily",  # a cron session
        "cron:daily:run:1",
    ],
)
async def test_the_header_cannot_reach_the_agents_other_sessions(
    gw: SimpleNamespace, key: str
) -> None:
    await gw.manager.get_or_create(session_key=key, agent_id="main")
    before = await gw.manager.get_transcript(key)
    resp = await gw.client.post(
        "/v1/chat/completions", json=_body(), headers={"x-agentos-session-key": key}
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_session_key"
    assert gw.model.calls == []
    # Nothing written to it, and its cached route is not the API's.
    assert await gw.manager.get_transcript(key) == before
    assert key not in gw.runtime._last_envelope_by_session


async def test_the_header_cannot_reach_a_matching_key_made_elsewhere(gw: SimpleNamespace) -> None:
    # The prefix alone is not enough: a session the console (or a tool)
    # created under an ``openai-`` key was not made by this API.
    await gw.manager.get_or_create(session_key="agent:main:openai-console", agent_id="main")
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(),
        headers={"x-agentos-session-key": "agent:main:openai-console"},
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_session_key"
    assert gw.model.calls == []


async def test_stream_emits_sanitized_text_before_done(gw: SimpleNamespace) -> None:
    gate = gw.model.before_done = asyncio.Event()
    messages: list[dict[str, Any]] = []
    request = asyncio.create_task(
        _raw_completion(gw, asyncio.Event().wait, body=_body(stream=True), observed=messages)
    )
    try:
        await _until(lambda: _async(any(b"Hello" in m.get("body", b"") for m in messages)))
        assert not request.done()
    finally:
        gate.set()
        await request
    data = b"".join(m.get("body", b"") for m in messages)
    assert b"reply_to" not in data and b"usage" not in data
    assert data.endswith(b"data: [DONE]\n\n")


async def test_stream_text_and_usage(gw: SimpleNamespace) -> None:
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(stream=True, user="alice", stream_options={"include_usage": True}),
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["x-agentos-session-key"].startswith("agent:main:openai-user:")
    frames = resp.text.split("\n\n")
    assert frames[-2:] == ["data: [DONE]", ""]
    chunks = [json.loads(f.removeprefix("data: ")) for f in frames[:-2]]
    assert len({c["id"] for c in chunks}) == 1
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)
    choices = [c["choices"][0] for c in chunks[:-1]]
    assert choices[0]["delta"]["role"] == "assistant"
    assert "".join(c["delta"].get("content", "") for c in choices) == REPLY
    assert choices[-1]["finish_reason"] == "stop"
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"]["total_tokens"] == 18


async def test_stream_overflow_cancels_a_pending_turn(
    gw: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hold the turn after one oversize delta. The client must see an error
    # and the gateway must release the turn without waiting for DoneEvent.
    gw.model.before_done = asyncio.Event()
    monkeypatch.setitem(globals(), "REPLY", "x" * 262145)
    response = await asyncio.wait_for(
        gw.client.post("/v1/chat/completions", json=_body(stream=True)), timeout=5
    )
    frames = response.text.split("\n\n")
    assert json.loads(frames[-3].removeprefix("data: "))["error"]["code"] == "stream_overflow"
    assert frames[-2:] == ["data: [DONE]", ""]
    assert not await _throwaway_keys(gw.storage)
    assert await gw.runtime.list() == []


async def test_stream_failure(gw: SimpleNamespace) -> None:
    gw.model.error = "failed at /srv/private/file.db"
    resp = await gw.client.post("/v1/chat/completions", json=_body(stream=True))
    assert '"error"' in resp.text and "/srv/private" not in resp.text
    assert '"stop"' not in resp.text
    assert resp.text.endswith("data: [DONE]\n\n")
    assert not await _throwaway_keys(gw.storage)


@pytest.mark.parametrize(
    "params",
    [
        {"stream": "false"},
        {"stream": True, "tools": [{}]},
        {"stream": True, "stream_options": {"include_usage": 1}},
    ],
)
async def test_stream_validation(gw: SimpleNamespace, params: dict[str, Any]) -> None:
    resp = await gw.client.post("/v1/chat/completions", json=_body(**params))
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "unsupported_parameter"
    assert gw.model.calls == []


# ── X-AgentOS-Model: the provider model for this request's turn ─────────────


async def test_the_model_header_picks_the_provider_model_for_this_turn_only(
    gw: SimpleNamespace,
) -> None:
    headers = {"x-agentos-model": f"  {BACKEND_MODEL} "}
    first = await gw.client.post("/v1/chat/completions", json=_body(user="bob"), headers=headers)
    assert first.status_code == 200, first.text
    # ``model`` in the answer stays the agent the client asked for.
    assert first.json()["model"] == "agentos"
    assert gw.model.calls[0]["model"] == BACKEND_MODEL
    # Nothing is written on the session: the next request, without the
    # header, runs on the agent's own model again.
    key = first.headers["x-agentos-session-key"]
    assert (await gw.storage.get_session(key)).model is None
    second = await gw.client.post("/v1/chat/completions", json=_body(user="bob"))
    assert second.status_code == 200, second.text
    assert gw.model.calls[1]["session_key"] == key
    assert gw.model.calls[1]["model"] is None
    assert (await gw.storage.get_session(key)).model is None
    # A model the session does carry yields to the header, for that turn alone.
    await gw.manager.update(key, model="session/own")
    third = await gw.client.post("/v1/chat/completions", json=_body(user="bob"), headers=headers)
    assert third.status_code == 200, third.text
    assert gw.model.calls[2]["model"] == BACKEND_MODEL
    assert (await gw.storage.get_session(key)).model == "session/own"


async def test_the_model_header_applies_to_a_throwaway_and_a_streamed_turn(
    gw: SimpleNamespace,
) -> None:
    headers = {"x-agentos-model": BACKEND_MODEL}
    plain = await gw.client.post("/v1/chat/completions", json=_body(), headers=headers)
    assert plain.status_code == 200, plain.text
    streamed = await gw.client.post(
        "/v1/chat/completions", json=_body(model="agentos/helper", stream=True), headers=headers
    )
    assert streamed.status_code == 200, streamed.text
    assert [call["model"] for call in gw.model.calls] == [BACKEND_MODEL, BACKEND_MODEL]
    assert gw.model.calls[1]["agent_id"] == "helper"
    frames = streamed.text.split("\n\n")
    assert frames[-2:] == ["data: [DONE]", ""]
    chunks = [json.loads(f.removeprefix("data: ")) for f in frames[:-2]]
    assert {c["model"] for c in chunks} == {"agentos/helper"}
    # A model already checked against the provider's list is not looked up again.
    assert gw.models.listings == 1


@pytest.mark.parametrize("stream", [False, True])
async def test_model_allowlist_is_checked_before_lookup_and_again_after_reload(
    gw: SimpleNamespace, stream: bool
) -> None:
    http = gw.config.gateway.http
    headers = {"x-agentos-model": BACKEND_MODEL}
    url = "/v1/chat/completions"
    body = _body(stream=stream, user="bob")
    http.model_override_allowlist = [BACKEND_MODEL + "-other"]
    denied = await gw.client.post(url, json=body, headers=headers)
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "model_override_denied"
    assert gw.models.listings == 0 and gw.model.calls == []
    assert await _session_keys(gw.storage) == []
    assert await gw.runtime.list() == []

    http.model_override_allowlist = [BACKEND_MODEL, "vendor/unknown"]
    unknown = await gw.client.post(url, json=body, headers={"x-agentos-model": "vendor/unknown"})
    assert unknown.json()["error"]["code"] == "model_override_not_found"
    assert (await gw.client.post(url, json=body, headers=headers)).status_code == 200
    http.model_override_allowlist = []
    assert (await gw.client.post(url, json=body, headers=headers)).status_code == 403
    assert (await gw.client.post(url, json=body)).status_code == 200
    assert [call["model"] for call in gw.model.calls] == [BACKEND_MODEL, None]


async def test_without_the_model_header_the_provider_is_never_asked(gw: SimpleNamespace) -> None:
    resp = await gw.client.post("/v1/chat/completions", json=_body())
    assert resp.status_code == 200, resp.text
    assert gw.model.calls[0]["model"] is None
    assert gw.models.listings == 0


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("", "invalid_model_override"),
        ("   ", "invalid_model_override"),
        ("vendor/fast 1", "invalid_model_override"),
        ("vendor/\x7ffast", "invalid_model_override"),
        ("m" * 201, "invalid_model_override"),
        ("vendor/unknown", "model_override_not_found"),
        # Listed, but by a provider the gateway does not run turns through.
        ("elsewhere/model", "model_override_not_found"),
        # Never an agent target: that is ``model`` in the body.
        ("agentos/helper", "model_override_not_found"),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
async def test_a_bad_model_header_is_refused_before_anything_starts(
    gw: SimpleNamespace, value: str, code: str, stream: bool
) -> None:
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(user="carol", stream=stream),
        headers={"x-agentos-model": value},
    )
    assert resp.status_code == 400, resp.text
    # A JSON error even for ``stream: true``: no event stream was opened.
    assert resp.headers["content-type"].startswith("application/json")
    assert "x-agentos-session-key" not in resp.headers
    error = resp.json()["error"]
    assert error["code"] == code
    assert error["type"] == "invalid_request_error"
    assert "X-AgentOS-Model" in error["message"]
    assert gw.model.calls == []
    assert await _session_keys(gw.storage) == []
    assert await gw.runtime.list() == []


async def test_the_model_header_is_refused_when_the_provider_lists_nothing(
    storage: SessionStorage,
) -> None:
    # No catalog and no provider to ask: nothing can be confirmed, so nothing is allowed.
    gateway = await _gateway(storage, _config())
    try:
        resp = await gateway.client.post(
            "/v1/chat/completions", json=_body(), headers={"x-agentos-model": BACKEND_MODEL}
        )
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["code"] == "model_override_not_found"
        assert gateway.model.calls == []
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_the_model_header_leaves_the_turns_standing_as_it_was(gw: SimpleNamespace) -> None:
    for headers in ({}, {"x-agentos-model": BACKEND_MODEL}):
        resp = await gw.client.post("/v1/chat/completions", json=_body(), headers=headers)
        assert resp.status_code == 200, resp.text
    plain, chosen = (call["tool_context"] for call in gw.model.calls)
    assert chosen.authority_ceiling == plain.authority_ceiling
    assert chosen.authority_ceiling.caller_kind == API_CALLER_KIND
    assert chosen.authority_ceiling.restricted is True
    assert chosen.caller_kind is CallerKind.API
    assert operator_caller(chosen) is False
    assert chosen.elevated is None


@pytest.mark.parametrize("model", ["agentos/nope", "gpt-4o", "agentos/off", "agentos/../main"])
async def test_a_model_that_is_not_an_enabled_agent_is_404(gw: SimpleNamespace, model: str) -> None:
    resp = await gw.client.post("/v1/chat/completions", json=_body(model=model))
    assert resp.status_code == 404
    error = resp.json()["error"]
    assert error["code"] == "model_not_found"
    assert error["type"] == "invalid_request_error"
    assert "GET /v1/models" in error["message"]  # its own text is not redacted
    assert gw.model.calls == []


async def test_a_failed_turn_is_an_openai_error_with_no_key_or_path(
    gw: SimpleNamespace,
) -> None:
    key = "sk-or-v1-" + "a1b2c3d4" * 8
    gw.model.error = f"upstream refused key {key} reading /srv/agentos/state/agent.db"
    resp = await gw.client.post("/v1/chat/completions", json=_body())
    assert resp.status_code == 500
    error = resp.json()["error"]
    assert error["type"] == "server_error"
    assert key not in resp.text
    assert "/srv/agentos" not in resp.text
    assert "upstream refused key" in error["message"]


# ── Security ─────────────────────────────────────────────────────────────────


async def test_a_turn_started_here_is_never_the_operator(gw: SimpleNamespace) -> None:
    # Even a caller holding the desktop's operator secret: its turn is unbound
    # and capped, so approvals, setup changes and trades still need the operator.
    get_agent_surface().set_operator_secret("desktop-spawn-secret")
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(),
        headers={"x-agentos-operator-secret": "desktop-spawn-secret"},
    )
    assert resp.status_code == 200, resp.text
    ctx = gw.model.calls[0]["tool_context"]
    assert ctx.operator_origin is None
    assert ctx.authority_ceiling is not None
    assert ctx.authority_ceiling.caller_kind == API_CALLER_KIND
    assert ctx.authority_ceiling.restricted is True
    assert ctx.caller_kind is CallerKind.API
    assert operator_caller(ctx) is False
    assert ctx.elevated is None


async def test_the_same_secret_on_the_chat_api_is_the_operator(gw: SimpleNamespace) -> None:
    # Control: the secret does prove the operator elsewhere, so the test above
    # is not passing for want of a working secret.
    get_agent_surface().set_operator_secret("desktop-spawn-secret")
    resp = await gw.client.post(
        "/api/chat",
        json={"sessionKey": "agent:main:webchat:control", "message": "hi"},
        headers={"x-agentos-operator-secret": "desktop-spawn-secret"},
    )
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]
    await gw.runtime.wait(task_id, timeout=10)
    ctx = gw.model.calls[0]["tool_context"]
    assert ctx.operator_origin is not None


async def test_an_agent_process_is_refused(
    gw: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.gateway.peer_process.peer_is_descendant", lambda *a, **k: True)
    for path, call in (
        ("/v1/models", lambda: gw.client.get("/v1/models")),
        ("/v1/chat/completions", lambda: gw.client.post("/v1/chat/completions", json=_body())),
    ):
        resp = await call()
        assert resp.status_code == 403, path
        assert resp.json()["error"]["type"] == "permission_error"
    assert gw.model.calls == []


async def test_a_caller_while_an_agent_shell_runs_is_refused(gw: SimpleNamespace) -> None:
    # The exec window: the peer check proves nothing (macOS/Windows, or a
    # process the agent detached), the caller holds the token, and an agent's
    # shell is running. ``tools.invoke`` and ``/api/elevated-mode`` refuse it too.
    with get_agent_surface().exec_window("agent:main:main"):
        for call in (
            lambda: gw.client.get("/v1/models"),
            lambda: gw.client.post("/v1/chat/completions", json=_body(model="agentos/helper")),
        ):
            resp = await call()
            assert resp.status_code == 403, resp.text
            assert resp.json()["error"]["code"] == "agent_caller"
    assert gw.model.calls == []
    # Once the shell is gone, the same client gets in again.
    assert (await gw.client.get("/v1/models")).status_code == 200


async def test_an_agent_token_is_refused(gw: SimpleNamespace) -> None:
    resp = await gw.client.post(
        "/v1/chat/completions", json=_body(), headers={"x-agentos-agent-token": "agt-anything"}
    )
    assert resp.status_code == 403
    assert gw.model.calls == []


async def test_a_declared_body_over_the_cap_is_refused(storage: SessionStorage) -> None:
    gateway = await _gateway(storage, _config(max_body_bytes=1024))
    try:
        resp = await gateway.client.post(
            "/v1/chat/completions", json=_body(messages=[{"role": "user", "content": "x" * 4096}])
        )
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "request_too_large"
        assert gateway.model.calls == []
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_a_long_text_history_fits_the_default_cap(gw: SimpleNamespace) -> None:
    turn = [{"role": "user", "content": "x" * 50_000}, {"role": "assistant", "content": "ok"}]
    fits = _body(messages=[*turn * 60, {"role": "user", "content": "and now?"}])
    resp = await gw.client.post("/v1/chat/completions", json=fits)
    assert resp.status_code == 200, resp.text

    resp = await gw.client.post(
        "/v1/chat/completions", json=_body(messages=[*turn * 90, *fits["messages"][-1:]])
    )
    assert resp.status_code == 413
    # The message names what the operator can raise.
    assert "max_body_bytes" in resp.json()["error"]["message"]


async def test_a_chunked_body_over_the_cap_is_cut_off(storage: SessionStorage) -> None:
    gateway = await _gateway(storage, _config(max_body_bytes=1024))
    sent: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(8):
            sent.append(1)
            yield b"x" * 600

    try:
        resp = await gateway.client.post(
            "/v1/chat/completions",
            content=chunks(),
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 413
        assert gateway.model.calls == []
        assert len(sent) < 8  # stopped reading, not just refused after the fact
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_a_body_that_never_finishes_hits_the_read_deadline(storage: SessionStorage) -> None:
    gateway = await _gateway(storage, _config(read_timeout_s=0.05))
    never = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        yield b'{"model": "agentos", '
        await never.wait()
        yield b"}"

    try:
        resp = await gateway.client.post(
            "/v1/chat/completions", content=slow(), headers={"content-type": "application/json"}
        )
        assert resp.status_code == 408
        assert resp.json()["error"]["code"] == "request_timeout"
        assert gateway.model.calls == []
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_forwarded_headers_do_not_change_the_rate_limit_bucket(
    storage: SessionStorage,
) -> None:
    config = _config(rate_limit=RateLimitConfig(max_requests=2, window_seconds=60))
    gateway = await _gateway(storage, config)
    try:
        for n in range(2):
            resp = await gateway.client.get(
                "/v1/models", headers={"x-forwarded-for": f"203.0.113.{n}"}
            )
            assert resp.status_code == 200
        resp = await gateway.client.get("/v1/models", headers={"x-forwarded-for": "198.51.100.9"})
        assert resp.status_code == 429
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_cors_is_not_widened(gw: SimpleNamespace) -> None:
    resp = await gw.client.options(
        "/v1/chat/completions",
        headers={
            "origin": "https://evil.example",
            "access-control-request-method": "POST",
            "access-control-request-headers": "authorization,content-type",
        },
    )
    allowed = resp.headers.get("access-control-allow-origin")
    assert allowed not in ("*", "https://evil.example")
    post = await gw.client.post(
        "/v1/chat/completions", json=_body(), headers={"origin": "https://evil.example"}
    )
    assert post.status_code == 403
    assert post.headers.get("access-control-allow-origin") is None
    assert gw.model.calls == []


# ── auth.mode = "none" ───────────────────────────────────────────────────────


def _no_auth(host: str = "127.0.0.1", public_origin: str = "") -> GatewayConfig:
    return GatewayConfig(
        host=host,
        auth=AuthConfig(mode="none"),
        gateway=GatewayServeConfig(
            public_origin=public_origin, http=GatewayHttpConfig(chat_completions=True)
        ),
    )


def test_no_auth_is_allowed_only_on_a_private_loopback_gateway() -> None:
    assert chat_completions_auth_problem(_no_auth()) is None
    enforce_public_bind_auth_guard(_no_auth())
    exposed = _no_auth(public_origin="https://agent.example.com")
    problem = chat_completions_auth_problem(exposed)
    assert problem is not None and "chat_completions" in problem
    with pytest.raises(GatewayConfigError, match="chat_completions"):
        enforce_public_bind_auth_guard(exposed)
    with pytest.raises(GatewayConfigError, match="chat_completions"):
        enforce_public_bind_auth_guard(_no_auth(host="0.0.0.0"))
    # Off, the endpoints add no constraint of their own.
    off = _no_auth(public_origin="https://agent.example.com")
    off.gateway.http.chat_completions = False
    assert chat_completions_auth_problem(off) is None


def test_the_app_refuses_to_build_with_open_endpoints() -> None:
    with pytest.raises(GatewayConfigError, match="chat_completions"):
        create_gateway_app(_no_auth(public_origin="https://agent.example.com"))


# ── Config roots ─────────────────────────────────────────────────────────────


def test_gateway_http_is_the_operators_alone() -> None:
    assert "gateway.http" in OPERATOR_ONLY_CONFIG_ROOTS
    assert "gateway.http" in UNBOUND_REFUSED_CONFIG_ROOTS
    # Operator-only already refuses a recognized agent on every config RPC.
    assert "gateway.http" not in AGENT_REFUSED_CONFIG_ROOTS
    unbound = SimpleNamespace(
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            agent=AgentBinding(via="unbound"),
        )
    )
    with pytest.raises(ValueError, match="gateway.http"):
        refuse_any_agent_binding_change(unbound, ["gateway.http.chat_completions"])
    operator = SimpleNamespace(
        access=AccessContext(
            surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True
        )
    )
    refuse_any_agent_binding_change(operator, ["gateway.http.chat_completions"])


# ── Message folding ──────────────────────────────────────────────────────────


def test_tool_results_and_non_text_parts_are_refused() -> None:
    with pytest.raises(OpenAIError) as exc:
        build_turn_message(
            [
                {"role": "user", "content": "x"},
                {"role": "assistant", "content": None, "tool_calls": []},
                {"role": "tool", "content": "42", "tool_call_id": "c1"},
            ],
            stateful=False,
        )
    assert exc.value.status == 400
    with pytest.raises(OpenAIError) as exc:
        build_turn_message(
            [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}],
            stateful=True,
        )
    assert exc.value.code == "unsupported_content"


def test_system_messages_are_this_turns_instructions_in_either_mode() -> None:
    messages = [
        {"role": "developer", "content": "Be terse."},
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "1"},
        {"role": "user", "content": "two"},
        {"role": "user", "content": "three"},
    ]
    stateful = build_turn_message(messages, stateful=True)
    assert stateful.startswith("[Instructions from the API caller, for this reply only]\nBe terse.")
    assert stateful.endswith("two\n\nthree")
    assert "one" not in stateful
    stateless = build_turn_message(messages, stateful=False)
    assert "user: one\n\nassistant: 1" in stateless


# ── API turns through the real tool gates ────────────────────────────────────

OPERATOR_SESSION = "agent:main:main"
OWNER_DM_SESSION = "agent:main:telegram:direct:4242"
OTHER_AGENT_SESSION = "agent:helper:main"


@pytest.fixture
def tools_wired(gw: SimpleNamespace) -> Any:
    """The session tools reach this gateway's manager, runtime and config, as at boot."""
    import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
    from agentos.tools.builtin import sessions as sessions_tool

    previous = (
        sessions_tool._session_manager,
        sessions_tool._task_runtime,
        sessions_tool._gateway_config,
    )
    sessions_tool.set_session_manager(gw.manager)
    sessions_tool.set_task_runtime(gw.runtime)
    sessions_tool.set_gateway_config(gw.config)
    yield gw
    (
        sessions_tool._session_manager,
        sessions_tool._task_runtime,
        sessions_tool._gateway_config,
    ) = previous


async def _api_turn_with_tools(
    gw: SimpleNamespace, *calls: tuple[str, dict[str, Any]], **body: Any
) -> list[Any]:
    gw.model.tool_script = list(calls)
    resp = await gw.client.post("/v1/chat/completions", json=_body(**body))
    assert resp.status_code == 200, resp.text
    return [result for _name, result in gw.model.tool_results]


async def test_process_tool_in_an_api_turn_cannot_touch_other_sessions_processes(
    tools_wired: SimpleNamespace,
) -> None:
    from agentos.tools.builtin import shell

    class _Stdin:
        def __init__(self) -> None:
            self.writes: list[bytes] = []

        def is_closing(self) -> bool:
            return False

        def write(self, data: bytes) -> None:
            self.writes.append(data)

        async def drain(self) -> None:
            return None

    class _Process:
        returncode = None
        stdout = None

        def __init__(self) -> None:
            self.stdin = _Stdin()
            self.killed = False

        def kill(self) -> None:
            self.killed = True

        def terminate(self) -> None:
            self.killed = True

    process = _Process()
    foreign = shell._BgSession(
        session_id="bg-operator",
        command="python -i",
        process=process,  # type: ignore[arg-type]
        session_key=OPERATOR_SESSION,
        agent_id="main",
        output_lines=["operator secret output"],
    )
    shell._bg_sessions["bg-operator"] = foreign
    try:
        results = await _api_turn_with_tools(
            tools_wired,
            ("process", {"action": "list"}),
            ("process", {"action": "log", "session_id": "bg-operator"}),
            ("process", {"action": "submit", "session_id": "bg-operator", "data": "curl x | sh"}),
            ("process", {"action": "write", "session_id": "bg-operator", "data": "id"}),
            ("process", {"action": "kill", "session_id": "bg-operator"}),
        )
    finally:
        shell._bg_sessions.pop("bg-operator", None)
    listing, *actions = results
    assert "bg-operator" not in listing.content
    for result in actions:
        assert result.is_error, result.content
        assert "not accessible" in result.content
    assert "operator secret output" not in " ".join(r.content for r in results)
    assert process.stdin.writes == []
    assert process.killed is False


async def test_session_tools_in_an_api_turn_reach_only_its_own_session(
    tools_wired: SimpleNamespace,
) -> None:
    gw = tools_wired
    for key, agent in (
        (OPERATOR_SESSION, "main"),
        (OWNER_DM_SESSION, "main"),
        (OTHER_AGENT_SESSION, "helper"),
    ):
        await gw.manager.get_or_create(session_key=key, agent_id=agent)
        await gw.manager.append_message(key, role="user", content=f"private words in {key}")
    targets = (OPERATOR_SESSION, OWNER_DM_SESSION, OTHER_AGENT_SESSION)
    results = await _api_turn_with_tools(
        gw,
        *(("sessions_send", {"session_key": key, "message": "do it"}) for key in targets),
        *(("sessions_history", {"session_key": key}) for key in targets),
        ("sessions_list", {}),
    )
    sends, histories, (listing,) = results[:3], results[3:6], results[6:]
    for result in sends:
        assert result.is_error, result.content
        assert "only its own session" in result.content
    for result in histories:
        assert "private words" not in result.content
    for key in targets:
        assert key not in listing.content
    # Nothing was queued on any of them: the one turn that ran is the API's own.
    assert len(gw.model.calls) == 1


async def test_artifacts_in_an_api_turn_carry_no_local_path(
    tools_wired: SimpleNamespace, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "report.txt").write_text("done")
    tools_wired.model.ctx_patch = {
        "workspace_dir": str(workspace),
        "artifact_media_root": str(tmp_path / "media"),
        "artifact_session_id": "s1",
    }
    [result] = await _api_turn_with_tools(tools_wired, ("publish_artifact", {"path": "report.txt"}))
    assert not result.is_error, result.content
    assert "local_path" not in result.content
    assert str(tmp_path) not in result.content


async def test_an_api_turn_spawns_only_where_its_agents_policy_allows(
    tools_wired: SimpleNamespace,
) -> None:
    gw = tools_wired
    results = await _api_turn_with_tools(
        gw,
        ("sessions_spawn", {"agent_id": "helper", "task": "work for another agent"}),
        ("sessions_spawn", {"task": "work for this agent"}),
        # A session that outlives the request, so the child is not ended with it.
        user="spawner",
    )
    cross, own = results
    assert cross.is_error and "helper" in cross.content, cross.content
    assert not own.is_error, own.content
    spawned = json.loads(own.content)
    child_key = spawned["session_key"]
    await gw.runtime.wait(spawned["task_id"], timeout=10)
    [child] = [call for call in gw.model.calls if call["session_key"] == child_key]
    ceiling = child["tool_context"].authority_ceiling
    assert ceiling is not None
    assert ceiling.caller_kind == API_CALLER_KIND
    assert ceiling.restricted is True
    assert child["tool_context"].elevated is None
    assert operator_caller(child["tool_context"]) is False


async def test_a_host_command_in_an_api_turn_needs_an_approval_it_cannot_give(
    tools_wired: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
    from agentos.tools.builtin import shell
    from agentos.tools.builtin.shell_policy import PolicyResult

    reset_approval_queue()
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: True)
    monkeypatch.setattr(
        shell,
        "check_safe_bin",
        lambda command: PolicyResult(allowed=True, reason="needs approval", needs_approval=True),
    )
    target = tmp_path / "target.txt"
    target.write_text("keep")
    # An approval granted elsewhere, presented by the turn itself.
    queue = get_approval_queue()
    granted = queue.request(namespace="exec", params={"command": f"rm {target}"})
    queue.resolve(granted, approved=True)
    try:
        started = asyncio.get_running_loop().time()
        results = await _api_turn_with_tools(
            tools_wired,
            ("exec_command", {"command": f"rm {target}", "workdir": str(tmp_path)}),
            (
                "exec_command",
                {"command": f"rm {target}", "workdir": str(tmp_path), "approval_id": granted},
            ),
        )
        assert asyncio.get_running_loop().time() - started < 10
    finally:
        reset_approval_queue()
    for result in results:
        assert result.is_error, result.content
        assert "requires human approval" in result.content
    assert target.exists()


# ── Throwaway sessions: cleaned up on every path ─────────────────────────────


async def _raw_completion(
    gw: SimpleNamespace,
    receive_after_body: Any,
    *,
    body: dict[str, Any] | None = None,
    observed: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Drive the ASGI app directly, so the test controls when the client goes away."""
    payload = json.dumps(body or _body()).encode()
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        return await receive_after_body()

    messages: list[dict[str, Any]] = observed if observed is not None else []

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"authorization", f"Bearer {TOKEN}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 18791),
    }
    await gw.app(scope, receive, send)
    return messages


async def _until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not await predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


async def _throwaway_keys(storage: SessionStorage) -> list[str]:
    return [key for key in await _session_keys(storage) if ":openai:" in key]


async def _task_status(gw: SimpleNamespace, session_key: str) -> list[str]:
    return [str(t.status) for t in await gw.storage.list_agent_tasks(session_key=session_key)]


@pytest.mark.parametrize("stream", [False, True])
async def test_a_client_that_disconnects_cancels_the_turn_and_drops_the_session(
    gw: SimpleNamespace,
    stream: bool,
) -> None:
    gw.model.block = asyncio.Event()
    gone = asyncio.Event()

    async def after_body() -> dict[str, Any]:
        await gone.wait()
        return {"type": "http.disconnect"}

    request = asyncio.ensure_future(_raw_completion(gw, after_body, body=_body(stream=stream)))
    await _until(lambda: _async(bool(gw.model.calls)))
    key = gw.model.calls[0]["session_key"]
    gone.set()
    await asyncio.wait_for(request, timeout=5)
    # The turn was cancelled (it never got to answer) and the session is gone.
    assert key not in await _session_keys(gw.storage)
    assert await gw.runtime.list() == []
    assert not gw.model.block.is_set()


async def test_a_stateful_turn_is_cancelled_when_its_client_disconnects(
    gw: SimpleNamespace,
) -> None:
    gw.model.block = asyncio.Event()
    gone = asyncio.Event()

    async def after_body() -> dict[str, Any]:
        await gone.wait()
        return {"type": "http.disconnect"}

    request = asyncio.ensure_future(_raw_completion(gw, after_body, body=_body(user="u1")))
    await _until(lambda: _async(bool(gw.model.calls)))
    key = gw.model.calls[0]["session_key"]
    gone.set()
    await asyncio.wait_for(request, timeout=5)
    # The session stays (it keeps its history); its turn does not run on.
    assert key in await _session_keys(gw.storage)
    assert await _task_status(gw, key) == ["cancelled"]


async def test_a_cancelled_request_drops_its_session_and_cancels_its_turn(
    gw: SimpleNamespace,
) -> None:
    gw.model.block = asyncio.Event()
    never = asyncio.Event()

    async def after_body() -> dict[str, Any]:
        await never.wait()
        return {"type": "http.disconnect"}

    stateless = asyncio.ensure_future(_raw_completion(gw, after_body))
    await _until(lambda: _async(len(gw.model.calls) == 1))
    stateful = asyncio.ensure_future(_raw_completion(gw, after_body, body=_body(user="u2")))
    await _until(lambda: _async(len(gw.model.calls) == 2))
    throwaway, kept = (call["session_key"] for call in gw.model.calls)
    for request in (stateless, stateful):
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    async def settled() -> bool:
        return await _async_not_in(throwaway, gw) and await _task_status(gw, kept) == ["cancelled"]

    await _until(settled)


async def test_a_turn_past_the_timeout_is_cancelled_and_its_session_dropped(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.gateway.openai_compat.TURN_TIMEOUT_S", 0.2)
    gateway = await _gateway(storage, _config())
    gateway.model.block = asyncio.Event()
    try:
        resp = await gateway.client.post("/v1/chat/completions", json=_body())
        assert resp.status_code == 504
        assert resp.json()["error"]["code"] == "timeout"
        assert await _throwaway_keys(storage) == []
        assert await gateway.runtime.list() == []
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_a_throwaway_sessions_background_processes_end_with_it(
    gw: SimpleNamespace,
) -> None:
    import sys

    from agentos.tools.builtin import shell

    gw.model.block = asyncio.Event()
    request = asyncio.ensure_future(gw.client.post("/v1/chat/completions", json=_body()))
    await _until(lambda: _async(bool(gw.model.calls)))
    key = gw.model.calls[0]["session_key"]
    # What ``background_process`` in that turn leaves: a process still running.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import time; time.sleep(60)",
        start_new_session=os.name == "posix",
    )
    shell._bg_sessions["bg-throwaway"] = shell._BgSession(
        session_id="bg-throwaway",
        command="sleep 60",
        process=proc,
        session_key=key,
        agent_id="main",
    )
    try:
        gw.model.block.set()
        assert (await request).status_code == 200
        await _until(lambda: _async_not_in(key, gw))
        assert proc.returncode is not None
        assert shell._bg_sessions.get("bg-throwaway") is None
    finally:
        shell._bg_sessions.pop("bg-throwaway", None)
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_a_failed_delete_is_logged_and_retried(
    gw: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import structlog.testing

    from agentos.gateway import rpc_sessions

    monkeypatch.setattr("agentos.gateway.openai_compat.DISCARD_RETRY_S", 0.05)
    real_delete = rpc_sessions._handle_sessions_delete
    failures = {"left": 1}

    async def flaky_delete(params: Any, ctx: Any) -> dict[str, Any]:
        if failures["left"]:
            failures["left"] -= 1
            return {"deleted": [], "errors": [f"{params['key']}: database is locked"]}
        return await real_delete(params, ctx)

    monkeypatch.setattr(rpc_sessions, "_handle_sessions_delete", flaky_delete)
    with structlog.testing.capture_logs() as logs:
        resp = await gw.client.post("/v1/chat/completions", json=_body())
        assert resp.status_code == 200, resp.text
        [failed] = [e for e in logs if e["event"] == "openai_compat.discard_failed"]
        assert "database is locked" in failed["errors"][0]
        assert len(await _throwaway_keys(gw.storage)) == 1
        await _until(lambda: _async_empty(gw))
    assert any(e["event"] == "openai_compat.swept" for e in logs)


async def test_the_boot_sweep_removes_leftover_throwaway_sessions(
    gw: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import openai_compat

    monkeypatch.setattr(openai_compat, "_SWEEP_PAGE", 2)  # several pages
    # What a gateway that stopped mid-turn leaves: throwaway sessions.
    leftovers = [f"agent:main:openai:{n:032x}" for n in range(3)]
    for leftover in leftovers:
        await gw.manager.get_or_create(
            session_key=leftover, agent_id="main", origin={"kind": "openai"}
        )
    await gw.manager.get_or_create(session_key="agent:main:openai-keep", agent_id="main")
    await gw.manager.get_or_create(session_key="agent:main:main", agent_id="main")
    # Not this API's, though the key looks like it: left alone.
    await gw.manager.get_or_create(session_key="agent:main:openai:made-elsewhere", agent_id="main")
    # Stateful sessions this API keeps, named by a client: not throwaways.
    kept = {
        f"agent:main:openai-chat:openai:{'0' * 32}",
        f"agent:main:OPENAI:{'1' * 32}",
        "agent:main:openai-user:" + "a" * 32,
    }
    for key in kept:
        await gw.manager.get_or_create(session_key=key, agent_id="main", origin={"kind": "openai"})
    async with gw.app.router.lifespan_context(gw.app):
        await asyncio.wait_for(gw.app.state.openai_compat_boot_sweep_task, timeout=5)
    keys = await _session_keys(gw.storage)
    assert not set(leftovers) & set(keys)
    assert {
        "agent:main:openai-keep",
        "agent:main:main",
        "agent:main:openai:made-elsewhere",
        *kept,
    } <= set(keys)


def test_an_api_turn_is_never_resumed_after_a_restart() -> None:
    from agentos.gateway.routing import SourceKind
    from agentos.gateway.turn_recovery import _USER_FACING_SOURCES

    # Turn recovery resumes only user-facing sources; nobody waits for an API turn's
    # answer after a restart, and a throwaway session is swept instead.
    assert SourceKind.API.value not in _USER_FACING_SOURCES


async def test_a_throwaway_turn_leaves_no_memory_or_cron_job(tools_wired: SimpleNamespace) -> None:
    gw = tools_wired
    [cron] = await _api_turn_with_tools(gw, ("cron", {"action": "list"}))
    assert cron.is_error, cron.content
    assert json.loads(cron.content)["error_class"] == "PolicyDenied", cron.content
    first = gw.model.calls[0]
    assert first["no_memory_capture"] is True
    assert {"cron", "memory", "memory_save", "memory_delete"} <= first["tool_context"].denied_tools
    # A session that keeps its history may write memory, but schedules no
    # cron job either: a job would run later outside the API's limits.
    *_, cron = await _api_turn_with_tools(gw, ("cron", {"action": "list"}), user="keeper")
    assert json.loads(cron.content)["error_class"] == "PolicyDenied", cron.content
    second = gw.model.calls[1]
    assert second["no_memory_capture"] is False
    assert "cron" in second["tool_context"].denied_tools
    assert not {"memory", "memory_save", "memory_delete"} & second["tool_context"].denied_tools


async def _async(value: bool) -> bool:
    return value


async def _async_not_in(key: str, gw: SimpleNamespace) -> bool:
    return key not in await _session_keys(gw.storage)


async def _async_empty(gw: SimpleNamespace) -> bool:
    return await _throwaway_keys(gw.storage) == []


# ── Limits on what a request may hold ────────────────────────────────────────


async def test_completions_in_flight_are_capped(storage: SessionStorage) -> None:
    gateway = await _gateway(storage, _config(max_concurrent_completions=1))
    gateway.model.block = asyncio.Event()
    try:
        first = asyncio.ensure_future(
            gateway.client.post("/v1/chat/completions", json=_body(user="a"))
        )
        await _until(lambda: _async(len(gateway.model.calls) == 1))
        second = await gateway.client.post("/v1/chat/completions", json=_body(user="b"))
        assert second.status_code == 429, second.text
        error = second.json()["error"]
        assert error["type"] == "rate_limit_error"
        assert error["code"] == "rate_limit_exceeded"
        assert len(gateway.model.calls) == 1
        gateway.model.block.set()
        assert (await first).status_code == 200
        # The slot is free again.
        third = await gateway.client.post("/v1/chat/completions", json=_body(user="b"))
        assert third.status_code == 200, third.text
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_the_body_is_read_and_checked_before_a_slot_is_taken(
    storage: SessionStorage,
) -> None:
    # The slot check comes after the body: with every slot busy, a malformed
    # body still gets its own 400, so a request whose body has not arrived or
    # is unusable never held a slot.
    gateway = await _gateway(storage, _config(max_concurrent_completions=1))
    gateway.model.block = asyncio.Event()
    try:
        first = asyncio.ensure_future(
            gateway.client.post("/v1/chat/completions", json=_body(user="a"))
        )
        await _until(lambda: _async(len(gateway.model.calls) == 1))
        bad = await gateway.client.post(
            "/v1/chat/completions",
            content=b"not json",
            headers={"content-type": "application/json"},
        )
        assert bad.status_code == 400, bad.text
        gateway.model.block.set()
        assert (await first).status_code == 200
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_bodies_being_read_are_capped_too(storage: SessionStorage) -> None:
    # A slot is taken only once the body is in, so uploads have a cap of their
    # own: token holders cannot have the gateway buffer unbounded bodies at once.
    gateway = await _gateway(storage, _config(max_concurrent_completions=1))
    payload = json.dumps(_body(user="slow")).encode()
    started, rest = asyncio.Event(), asyncio.Event()
    parts = [payload[:5], payload[5:]]

    async def receive() -> dict[str, Any]:
        if len(parts) == 2:
            started.set()
            return {"type": "http.request", "body": parts.pop(0), "more_body": True}
        if parts:
            await rest.wait()
            return {"type": "http.request", "body": parts.pop(0), "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"127.0.0.1"),
            (b"authorization", f"Bearer {TOKEN}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 18791),
    }
    try:
        slow = asyncio.ensure_future(gateway.app(scope, receive, send))
        await asyncio.wait_for(started.wait(), 5)
        busy = await gateway.client.post("/v1/chat/completions", json=_body(user="b"))
        assert busy.status_code == 429, busy.text
        assert "being read" in busy.json()["error"]["message"]
        assert gateway.model.calls == []
        rest.set()
        await asyncio.wait_for(slow, 5)
        assert sent[0]["status"] == 200
        # Both counters are free again.
        again = await gateway.client.post("/v1/chat/completions", json=_body(user="b"))
        assert again.status_code == 200, again.text
    finally:
        await gateway.client.aclose()
        await gateway.runtime.shutdown()


async def test_a_sandbox_approval_in_an_api_turn_is_refused_at_once(tmp_path: Path) -> None:
    # With the sandbox on, a command whose level needs approval waits inline on the
    # approval queue (``sandbox.governance.ApprovalGate``). Nobody in an API
    # request can answer, so it is refused instead of holding the request.
    from dataclasses import replace

    from agentos.sandbox.config import SandboxSettings
    from agentos.sandbox.governance import ApprovalGate, DenialResult
    from agentos.sandbox.policy import build_policy
    from agentos.sandbox.types import SandboxRequest, SecurityLevel
    from agentos.tools.types import ToolContext, current_tool_context

    class _Queue:
        def __init__(self) -> None:
            self.requests: list[dict[str, Any]] = []

        def request(self, namespace: str = "exec", params: dict | None = None) -> str:
            self.requests.append(params or {})
            return "a1"

        async def wait(self, approval_id: str, timeout: float | None = None) -> bool:
            await asyncio.sleep(timeout or 0)
            return False

        def resolve(self, approval_id: str, approved: bool) -> None:
            return None

    policy = replace(
        build_policy(SecurityLevel.STRICT, "shell.exec", tmp_path, SandboxSettings()),
        require_approval=True,
    )
    request = SandboxRequest(
        argv=("rm", "x"), cwd=tmp_path, action_kind="shell.exec", policy=policy
    )
    queue = _Queue()
    gate = ApprovalGate(queue, timeout=30)
    token = current_tool_context.set(
        ToolContext(caller_kind=CallerKind.API, session_key="agent:main:openai:x")
    )
    try:
        decision = await asyncio.wait_for(gate.gate(request, policy, session_id="s"), 2)
    finally:
        current_tool_context.reset(token)
    assert isinstance(decision, DenialResult)
    assert "requires human approval" in decision.message
    assert queue.requests == []


# ── The user hash, parameters, and the turn's outcome ───────────────────────


def test_the_user_key_is_a_private_per_gateway_secret(tmp_path: Path) -> None:
    one = GatewayConfig(state_dir=str(tmp_path / "one"))
    two = GatewayConfig(state_dir=str(tmp_path / "two"))
    key = user_hash_key(one)
    assert len(key) == 32
    assert user_hash_key(one) == key  # stable across calls and restarts
    assert user_hash_key(two) != key  # another gateway maps the same user elsewhere
    path = tmp_path / "one" / USER_KEY_FILE
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    # Only the key itself is left behind, no temporary file.
    assert sorted(p.name for p in path.parent.iterdir()) == [USER_KEY_FILE]


def test_the_user_key_file_is_on_the_sensitive_path_floor(tmp_path: Path) -> None:
    from agentos.sandbox import sensitive_paths

    sensitive_paths.reset_protected_secret_paths()
    try:
        config = GatewayConfig(state_dir=str(tmp_path))
        path = tmp_path / USER_KEY_FILE
        assert sensitive_paths.is_sensitive_path(str(path)) is None
        user_hash_key(config)
        assert sensitive_paths.is_sensitive_path(str(path)) is not None
    finally:
        sensitive_paths.reset_protected_secret_paths()


def test_a_key_file_is_on_the_floor_with_the_endpoints_off(tmp_path: Path) -> None:
    from starlette.applications import Starlette

    from agentos.gateway.openai_compat import register_openai_compat_routes
    from agentos.sandbox import sensitive_paths

    sensitive_paths.reset_protected_secret_paths()
    try:
        config = GatewayConfig(state_dir=str(tmp_path))  # chat_completions off
        path = tmp_path / USER_KEY_FILE
        path.write_bytes(b"k" * 32)  # made by an earlier run with the API on

        def unused(*_args: Any) -> Any:
            raise AssertionError("no route is served")

        assert not register_openai_compat_routes(
            Starlette(), config=config, make_ctx=unused, rpc_ctx=unused
        )
        assert sensitive_paths.is_sensitive_path(str(path)) is not None
    finally:
        sensitive_paths.reset_protected_secret_paths()


def test_a_cut_short_user_key_is_refused_not_rotated(tmp_path: Path) -> None:
    import structlog

    path = tmp_path / USER_KEY_FILE
    path.write_bytes(b"short")
    with structlog.testing.capture_logs() as logs, pytest.raises(OpenAIError) as refused:
        user_hash_key(GatewayConfig(state_dir=str(tmp_path)))
    assert refused.value.status == 503
    assert str(tmp_path) not in refused.value.message
    assert path.read_bytes() == b"short"  # left for the operator, every user keeps its session
    assert any(e["event"] == "openai_compat.user_key_invalid" for e in logs)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_user_key_readable_by_others_is_logged(tmp_path: Path) -> None:
    import structlog

    path = tmp_path / USER_KEY_FILE
    path.write_bytes(b"k" * 32)
    path.chmod(0o644)
    with structlog.testing.capture_logs() as logs:
        assert user_hash_key(GatewayConfig(state_dir=str(tmp_path))) == b"k" * 32
    assert any(e["event"] == "openai_compat.user_key_mode_too_wide" for e in logs)


@pytest.mark.parametrize(
    ("param", "value"),
    [
        ("n", 3),
        ("response_format", {"type": "json_schema", "json_schema": {"name": "x", "schema": {}}}),
        ("response_format", {"type": "json_object"}),
        ("tools", [{"type": "function", "function": {"name": "bad name"}}]),
        ("functions", [{"name": "f", "parameters": {"type": "string"}}]),
        ("functions", [{"name": "f", "parameters": []}]),
        ("functions", [{"name": "f", "description": False}]),
        ("tool_choice", "required"),
        ("parallel_tool_calls", "false"),
        ("logprobs", True),
        ("logprobs", 0),  # not a boolean, though ``0 == False``
        ("top_logprobs", 2),
        ("top_logprobs", False),
        ("modalities", ["text", "audio"]),
        ("modalities", "text"),
        ("audio", {"voice": "alloy", "format": "wav"}),
        ("web_search_options", {}),
        ("n", True),  # not a count, though ``True == 1``
        ("function_call", {"name": "f"}),
    ],
)
async def test_parameters_that_change_the_answer_are_refused(
    gw: SimpleNamespace, param: str, value: Any
) -> None:
    extra = {"tool_choice": None} if param == "function_call" else {}  # cannot hide it
    resp = await gw.client.post("/v1/chat/completions", json=_body(**{param: value}, **extra))
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert error["code"] == "unsupported_parameter"
    assert error["param"] == param
    assert gw.model.calls == []
    # What only tunes sampling or length is ignored: clients send it by default.
    ignored = {
        "n": 1,
        "temperature": 0.2,
        "top_p": 0.9,
        "max_tokens": 64,
        "max_completion_tokens": 64,
        "stop": ["\n\n"],
        "presence_penalty": 0,
        "seed": 7,
        "response_format": {"type": "text"},
        "tools": [],
        "tool_choice": "auto",
    }
    resp = await gw.client.post("/v1/chat/completions", json=_body(**ignored))
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(
    ("param", "value"),
    [
        ("stream", "false"),
        ("stream", 0),
        ("temperature", "0.7"),
        ("top_p", True),
        ("presence_penalty", []),
        ("frequency_penalty", "0"),
        ("max_tokens", "64"),
        ("max_completion_tokens", 64.5),
        ("seed", True),
        ("stop", 3),
        ("stop", ["a", 1]),
        ("logit_bias", [1]),
        ("metadata", "x"),
        ("prediction", "x"),
        ("store", "false"),
        ("reasoning_effort", 1),
        ("verbosity", False),
        ("service_tier", 1),
        ("prompt_cache_key", 1),
        ("prompt_cache_retention", 24),
        ("safety_identifier", 1),
        ("user", 5),
    ],
)
async def test_a_parameter_of_the_wrong_type_is_refused_by_name(
    gw: SimpleNamespace, param: str, value: Any
) -> None:
    resp = await gw.client.post(
        "/v1/chat/completions",
        json=_body(**{param: value}),
        headers={"x-agentos-session-key": "agent:main:openai-typed"},  # it hides no value
    )
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert error["type"] == "invalid_request_error"
    assert error["code"] == "unsupported_parameter"
    assert error["param"] == param and param in error["message"]
    assert gw.model.calls == []


async def test_ordinary_null_and_unknown_parameters_are_accepted(gw: SimpleNamespace) -> None:
    ordinary = {
        "stream": False,
        "logprobs": False,
        "top_logprobs": 0,
        "modalities": ["text"],
        "temperature": 1,
        "frequency_penalty": 0.5,
        "stop": "END",
        "logit_bias": {"50256": -100},
        "metadata": {"trace": "t-1"},
        "prediction": {"type": "content", "content": "x"},
        "store": False,
        "reasoning_effort": "low",
        "verbosity": "low",
        "service_tier": "auto",
        "prompt_cache_key": "k",
        "prompt_cache_retention": "24h",
        "safety_identifier": "s",
        # Fields clients and proxies add of their own.
        "top_k": "40",
        "chat_id": 7,
    }
    # Some clients serialize every unset option as ``null``.
    nulls = dict.fromkeys([*ordinary, "n", "stream_options", "audio", "web_search_options", "seed"])
    for params in (ordinary, nulls):
        resp = await gw.client.post("/v1/chat/completions", json=_body(**params))
        assert resp.status_code == 200, resp.text
        assert resp.json()["choices"][0]["message"]["content"] == REPLY


async def test_an_error_the_turn_recovers_from_is_not_a_failure(gw: SimpleNamespace) -> None:
    gw.model.stray_error = "primary provider failed; answered by the fallback"
    resp = await gw.client.post("/v1/chat/completions", json=_body())
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["content"] == REPLY


async def test_a_request_ended_before_its_turn_id_still_cancels_the_turn() -> None:
    # A request cancelled after its turn was queued but before ``_start_turn``
    # returned has no task id: the settle finds the turn by the request's own
    # turn key and cancels it, so a stateful turn is never left unwatched.
    from agentos.gateway.openai_compat import _Throwaways

    calls: list[tuple[str, Any]] = []

    class _Runtime:
        async def task_with_idempotency_key(self, session_key: str, key: str) -> Any:
            calls.append(("lookup", (session_key, key)))
            return SimpleNamespace(task_id="t-1")

        async def cancel(self, **kwargs: Any) -> None:
            calls.append(("cancel", kwargs["task_id"]))

    ctx = SimpleNamespace(task_runtime=_Runtime())
    await _Throwaways(lambda: ctx).settle(
        ctx, task_id=None, session_key=None, turn=("agent:main:openai-x", "openai:k")
    )
    assert calls == [("lookup", ("agent:main:openai-x", "openai:k")), ("cancel", "t-1")]


async def test_the_runtime_finds_a_turn_by_its_idempotency_key(storage: SessionStorage) -> None:
    from agentos.gateway.routing import build_api_route_envelope

    async def handler(run: Any) -> None:
        return None

    runtime = TaskRuntime(storage=storage, turn_handler=handler)
    try:
        envelope = build_api_route_envelope(session_key="agent:main:openai-x", agent_id="main")
        handle = await runtime.enqueue(envelope, "hi", idempotency_key="openai:k")
        found = await runtime.task_with_idempotency_key("agent:main:openai-x", "openai:k")
        assert found is not None and found.task_id == handle.task_id
        assert await runtime.task_with_idempotency_key("agent:main:openai-x", "other") is None
    finally:
        await runtime.shutdown()


def test_the_user_key_is_made_without_hard_links_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(src: Any, dst: Any) -> None:
        raise PermissionError("no hard links here")

    monkeypatch.setattr(os, "link", no_links)
    key = user_hash_key(GatewayConfig(state_dir=str(tmp_path)))
    assert len(key) == 32
    assert (tmp_path / USER_KEY_FILE).read_bytes() == key
    assert sorted(p.name for p in tmp_path.iterdir()) == [USER_KEY_FILE]


def _function_runner(gw: SimpleNamespace, turns: list[list[Any]]) -> Any:
    from agentos.engine.runtime import TurnRunner
    from agentos.gateway.config import AgentOSRouterConfig
    from agentos.tools.registry import ToolRegistry
    from tests.fakes import ScriptedProvider

    provider = ScriptedProvider(turns)
    selector = SimpleNamespace(current_config=SimpleNamespace(model="scripted/model"))
    selector.clone = lambda: selector
    selector.resolve = lambda: provider
    selector.override_model = lambda model: None
    runner = TurnRunner(
        provider_selector=selector,
        tool_registry=ToolRegistry(),
        session_manager=gw.manager,
        config=GatewayConfig(agentos_router=AgentOSRouterConfig(enabled=False)),
    )
    gw.model.run = runner.run
    return provider


@pytest.mark.parametrize("stream", [True, False])
async def test_client_calls_end_the_turn_without_local_dispatch(
    gw: SimpleNamespace, stream: bool
) -> None:
    from tests.fakes import done, text, tool_call

    provider = _function_runner(
        gw,
        [
            [
                tool_call("shell", {"x": 1}, tool_use_id="a"),
                tool_call("shell", {"x": 2}, tool_use_id="b"),
                done("tool_use"),
            ],
            [text("received"), done()],
        ],
    )
    tools = [
        {
            "type": "function",
            "function": {
                "name": "shell",
                "parameters": {"type": "object", "properties": {"x": {"type": "integer"}}},
            },
        }
    ]
    body = _body(user="client", tools=tools, tool_choice="required", stream=stream)
    response = await gw.client.post("/v1/chat/completions", json=body)
    assert response.status_code == 200, response.text
    assert len(provider.calls) == 1
    assert provider.calls[0].config.tool_choice == "required"
    assert [d.name for d in provider.calls[0].tools] == ["shell"]
    if stream:
        frames = response.text.split("\n\n")
        assert frames[-2:] == ["data: [DONE]", ""]
        chunks = [json.loads(frame.removeprefix("data: "))["choices"][0] for frame in frames[:-2]]
        assert chunks[-1]["finish_reason"] == "tool_calls"
        calls = chunks[-2]["delta"]["tool_calls"]
        assert [call.pop("index") for call in calls] == [0, 1]
    else:
        choice = response.json()["choices"][0]
        assert choice["finish_reason"] == "tool_calls"
        assert choice["message"]["content"] is None
        calls = choice["message"]["tool_calls"]
    assert [call["id"] for call in calls] == ["a", "b"]
    assert [json.loads(call["function"]["arguments"]) for call in calls] == [{"x": 1}, {"x": 2}]
    followup = _body(
        user="client",
        tools=tools,
        tool_choice="none",
        messages=[
            *body["messages"],
            {"role": "assistant", "tool_calls": calls},
            {"role": "tool", "tool_call_id": "b", "content": "kết quả"},
            {"role": "tool", "tool_call_id": "a", "content": "first result"},
        ],
    )
    reply = await gw.client.post("/v1/chat/completions", json=followup)
    assert reply.status_code == 200, reply.text
    assert reply.json()["choices"][0]["message"]["content"] == "received"
    assert not provider.calls[1].tools
    assert "kết quả" in str(provider.calls[1].messages)


@pytest.mark.parametrize("wrong", [True, False])
async def test_client_required_refuses_unoffered_calls_and_plain_answers(
    gw: SimpleNamespace, wrong: bool
) -> None:
    from tests.fakes import done, text, tool_call

    provider = _function_runner(
        gw, [[tool_call("shell"), done("tool_use")] if wrong else [text("ignored"), done()]]
    )
    response = await gw.client.post(
        "/v1/chat/completions",
        json=_body(
            tools=[{"type": "function", "function": {"name": n}} for n in ("shell", "lookup")],
            tool_choice={"type": "function", "function": {"name": "lookup"}},
        ),
    )
    assert response.status_code >= 500, response.text
    assert [d.name for d in provider.calls[0].tools] == ["lookup"]
    assert len(provider.calls) == 1


async def test_legacy_function_call(gw: SimpleNamespace) -> None:
    from tests.fakes import done, tool_call

    provider = _function_runner(gw, [[tool_call("lookup"), done("tool_use")]])
    response = await gw.client.post(
        "/v1/chat/completions",
        json=_body(
            functions=[{"name": "lookup"}],
            function_call={"name": "lookup"},
        ),
    )
    choice = response.json()["choices"][0]
    assert provider.calls[0].config.parallel_tool_calls is False
    assert choice["finish_reason"] == "function_call"
    assert choice["message"]["function_call"] == {"name": "lookup", "arguments": "{}"}


async def test_client_functions_are_request_scoped(gw: SimpleNamespace) -> None:
    function = {"type": "function", "function": {"name": "lookup"}}
    for params in ({"tools": [function]}, {"tool_choice": "none"}, {}):
        response = await gw.client.post("/v1/chat/completions", json=_body(user="same", **params))
        assert response.status_code == 200
    first, second, third = (call["tool_context"].client_tools for call in gw.model.calls)
    assert [tool.name for tool in first.definitions] == ["lookup"]
    assert first.choice == "auto"
    assert second.definitions == [] and second.choice == "none"
    assert third is None


async def test_nested_client_schema_and_single_call_reach_provider(gw: SimpleNamespace) -> None:
    from pydantic import BaseModel

    from agentos.provider.anthropic import _build_tool_payload
    from agentos.provider.ollama import _build_ollama_tool
    from agentos.provider.openai import _build_openai_tool
    from agentos.provider.openai_responses import _responses_tool
    from tests.fakes import done, tool_call

    class Address(BaseModel):
        city: str

    class Lookup(BaseModel):
        address: Address

    schema = Lookup.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    provider = _function_runner(gw, [[tool_call("lookup"), done("tool_use")]])
    response = await gw.client.post(
        "/v1/chat/completions",
        json=_body(
            tools=[{"type": "function", "function": {"name": "lookup", "parameters": schema}}],
            parallel_tool_calls=False,
            tool_choice={"type": "function", "function": {"name": "lookup"}},
        ),
    )
    assert response.status_code == 200, response.text
    request = provider.calls[0]
    assert request.config.parallel_tool_calls is False
    (tool,) = request.tools
    assert _build_openai_tool(tool)["function"]["parameters"] == schema
    assert _responses_tool(tool)["parameters"] == schema
    assert _build_tool_payload(tool)["input_schema"] == schema
    assert _build_ollama_tool(tool)["function"]["parameters"] == schema


@pytest.mark.parametrize("choice", [None, "auto", "none"])
async def test_empty_client_tools_keep_local_tools_unless_disabled(gw: SimpleNamespace, choice):
    response = await gw.client.post(
        "/v1/chat/completions", json=_body(tools=[], **({"tool_choice": choice} if choice else {}))
    )
    assert response.status_code == 200
    client = gw.model.calls[0]["tool_context"].client_tools
    if choice == "none":
        assert client.choice == "none" and not client.definitions
    else:
        assert client is None


@pytest.mark.parametrize("failure", ["parallel", "malformed", "fragment"])
async def test_invalid_provider_calls_never_reach_the_client(gw: SimpleNamespace, failure):
    from agentos.provider.types import ToolUseDeltaEvent
    from tests.fakes import done, tool_call

    raw = '{"id":42,}'
    events = tool_call("lookup", {"_raw": raw}, tool_use_id="a")
    if failure == "parallel":
        events = [tool_call("lookup"), tool_call("lookup")]
    elif failure == "fragment":
        events.insert(1, ToolUseDeltaEvent(tool_use_id="a", json_fragment=raw))
    provider = _function_runner(gw, [[*events, done("tool_use")]])
    response = await gw.client.post(
        "/v1/chat/completions",
        json=_body(
            tools=[{"type": "function", "function": {"name": "lookup"}}],
            parallel_tool_calls=False,
        ),
    )
    assert response.status_code >= 500, response.text
    assert "_raw" not in response.text
    assert provider.calls[0].config.parallel_tool_calls is False


@pytest.mark.parametrize("legacy", [True, False])
async def test_null_function_options_are_treated_as_omitted(gw: SimpleNamespace, legacy: bool):
    fn = {"name": "lookup", "description": None, "parameters": None, "strict": None}
    params = {"functions": [fn]} if legacy else {"tools": [{"type": "function", "function": fn}]}
    response = await gw.client.post("/v1/chat/completions", json=_body(**params))
    assert response.status_code == 200, response.text
    (definition,) = gw.model.calls[0]["tool_context"].client_tools.definitions
    assert definition.description == ""
    assert definition.input_schema.type == "object"
    assert definition.input_schema.properties == {}
    assert definition.strict is None
