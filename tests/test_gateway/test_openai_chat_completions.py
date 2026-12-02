"""OpenAI-compatible ``/v1/models`` and ``/v1/chat/completions`` (``gateway.openai_compat``).

The end-to-end tests drive a request through the real HTTP app (every
middleware), the real ``TaskRuntime``, session store and boot's own turn
dispatch (``boot.dispatch_task_runtime_turn``): only the model is scripted, a
turn runner that streams engine events the way ``TurnRunner.run`` does.
"""

from __future__ import annotations

import asyncio
import hashlib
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
from agentos.gateway.openai_compat import API_CALLER_KIND, OpenAIError, build_turn_message
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.authority import operator_caller

TOKEN = "openai-compat-test-token-0123456789"
REPLY = "Hello from the agent."


class _Agents:
    async def list_agents(self, *, include_builtin: bool = True) -> list[dict[str, Any]]:
        return [
            {"id": "main", "enabled": True},
            {"id": "helper", "enabled": True},
            {"id": "off", "enabled": False},
        ]


class _ScriptedModel:
    """``TurnRunner.run``'s contract: an async stream of engine events for one turn."""

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.calls: list[dict[str, Any]] = []
        self.error: str | None = None

    async def run(self, message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append({"message": message, "session_key": session_key, **kwargs})
        if self.error is not None:
            yield ErrorEvent(message=self.error, code="provider_error")
            yield DoneEvent(text="")
            return
        yield TextDeltaEvent(text=REPLY)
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


async def _gateway(storage: SessionStorage, config: GatewayConfig) -> SimpleNamespace:
    manager = SessionManager(storage, inject_time_prefix=False)
    model = _ScriptedModel(manager)
    emitted: list[tuple[str, str, dict[str, Any]]] = []

    async def emit(session_key: str, name: str, payload: dict[str, Any]) -> None:
        emitted.append((session_key, name, payload))

    async def handler(run: Any) -> None:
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
        config, session_manager=manager, task_runtime=runtime, agent_registry=_Agents()
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"authorization": f"Bearer {TOKEN}"},
    )
    return SimpleNamespace(
        client=client, runtime=runtime, manager=manager, model=model, storage=storage, config=config
    )


@pytest.fixture
async def gw(storage: SessionStorage) -> AsyncIterator[SimpleNamespace]:
    gateway = await _gateway(storage, _config())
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
        chat_completions=False, max_body_bytes=20 * 1024 * 1024, read_timeout_s=60.0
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
    digest = hashlib.sha256(user.encode()).hexdigest()[:32]
    assert key == f"agent:main:openai-user:{digest}"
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


async def test_session_header_wins_and_must_be_the_agents_own(gw: SimpleNamespace) -> None:
    other = await gw.client.post(
        "/v1/chat/completions",
        json=_body(model="agentos/helper"),
        headers={"x-agentos-session-key": "agent:main:main"},
    )
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "invalid_session_key"
    bare = await gw.client.post(
        "/v1/chat/completions", json=_body(), headers={"x-agentos-session-key": "agent:main:"}
    )
    assert bare.status_code == 400
    assert gw.model.calls == []

    ok = await gw.client.post(
        "/v1/chat/completions",
        json=_body(model="agentos/helper", user="ignored-when-header-set"),
        headers={"x-agentos-session-key": "agent:helper:editor"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.headers["x-agentos-session-key"] == "agent:helper:editor"
    assert gw.model.calls[0]["session_key"] == "agent:helper:editor"
    assert gw.model.calls[0]["agent_id"] == "helper"


async def test_stream_true_is_refused_until_streaming_lands(gw: SimpleNamespace) -> None:
    resp = await gw.client.post("/v1/chat/completions", json=_body(stream=True))
    assert resp.status_code == 400
    error = resp.json()["error"]
    assert error["code"] == "stream_not_supported"
    assert error["param"] == "stream"
    assert "not available yet" in error["message"]
    assert gw.model.calls == []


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
    gw.model.error = f"upstream refused key {key} reading /home/alice/.agentos/state/agent.db"
    resp = await gw.client.post("/v1/chat/completions", json=_body())
    assert resp.status_code == 500
    error = resp.json()["error"]
    assert error["type"] == "server_error"
    assert key not in resp.text
    assert "/home/alice" not in resp.text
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
