"""Agent provider pins are private to a turn, including when the gateway uses a CLI."""

import asyncio

import pytest

from agentos.engine.runtime import TurnRunner
from agentos.engine.types import ErrorEvent, TextDeltaEvent
from agentos.gateway.config import GatewayConfig
from agentos.gateway.llm_runtime import agent_llm_runtime
from agentos.provider.selector import ModelSelector, ProviderConfig, SelectorConfig
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import ToolContext
from tests.fakes import ScriptedProvider, done, text


def _gateway():
    config = GatewayConfig(
        llm={"provider": "claude_cli", "model": "sonnet", "api_key": "gateway-only"},
        agentos_router={"enabled": False},
        agents=[
            {"id": "writer", "model": "opus"},
            {"id": "local", "provider": "ollama", "model": "qwen3:8b"},
            {"id": "default"},
        ],
    )
    selector = ModelSelector(SelectorConfig(ProviderConfig("claude_cli", "sonnet")))
    return config, selector


async def _turn(runner, agent_id, model=None):
    return [
        event
        async for event in runner.run(
            "Hello",
            f"agent:{agent_id}:webchat:turn",
            agent_id=agent_id,
            tool_context=ToolContext(agent_id=agent_id),
            history_has_persisted_user=False,
            model=model,
        )
    ]


async def test_concurrent_agents_route_by_provider_then_model(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path))
    config, selector = _gateway()

    def build(cfg):
        return ScriptedProvider([[text(f"{cfg.provider}:{cfg.model}"), done()]])

    monkeypatch.setattr("agentos.provider.selector._build_provider", build)
    runner = TurnRunner(selector, tool_registry=ToolRegistry(), config=config)
    turns = await asyncio.gather(
        *(_turn(runner, a) for a in ("local", "writer", "default", "main"))
    )
    turns.append(await _turn(runner, "local", "other:4b"))
    assert [[e.text for e in events if isinstance(e, TextDeltaEvent)] for events in turns] == [
        ["ollama:qwen3:8b"],
        ["claude_cli:opus"],
        ["claude_cli:sonnet"],
        ["claude_cli:sonnet"],
        ["ollama:other:4b"],
    ]
    assert selector.current_config.model == "sonnet"
    assert config.llm.provider == "claude_cli"


def test_agent_profile_uses_own_endpoint_and_credentials(monkeypatch):
    config, selector = _gateway()
    config.agentos_router.enabled = True
    config.llm.base_url = "https://gateway.invalid"
    config.llm.proxy = "http://gateway.invalid"
    monkeypatch.delenv("AGENTOS_LLM_PROXY", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    scoped, local = agent_llm_runtime(config, selector, "local")
    assert local is not None and local.current_config.provider == "ollama"
    assert not local.current_config.api_key and not local.current_config.proxy
    assert local.current_config.base_url.endswith(":11434")
    assert local.resolve().provider_name == "ollama"
    assert not scoped.agentos_router.enabled and config.agentos_router.enabled
    assert not local.has_fallback()
    assert local.circuit_breaker is selector.circuit_breaker
    assert config.llm.api_key == "gateway-only"
    assert config.llm.base_url == "https://gateway.invalid"


def test_saved_provider_profile_and_missing_key(monkeypatch):
    config = GatewayConfig(
        llm={"provider": "claude_cli", "model": "sonnet", "api_key": "gateway-only"},
        provider_profiles={
            "openai": {
                "api_key_env": "AGENT_TEST_KEY",
                "base_url": "https://example.invalid/v1",
                "model": "saved-model",
            }
        },
        agents=[{"id": "worker", "provider": "openai", "model": "chosen-model"}],
    )
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("AGENT_TEST_KEY", raising=False)
    assert agent_llm_runtime(config, None, "worker")[1] is None
    monkeypatch.setenv("AGENT_TEST_KEY", "profile-only")
    scoped, selector = agent_llm_runtime(config, None, "worker")
    assert selector is not None
    assert selector.current_config.api_key == "profile-only"
    assert selector.current_config.base_url == "https://example.invalid"
    assert selector.current_config.model == "chosen-model"
    assert scoped.llm.api_key == "profile-only"
    assert "llm.api_key" not in config._runtime_secret_paths


async def test_missing_credentials_never_use_gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    _, selector = _gateway()
    config = GatewayConfig(
        llm={"provider": "claude_cli", "model": "sonnet"},
        agents=[{"id": "worker", "provider": "openai", "model": "gpt-5"}],
    )
    monkeypatch.setattr(
        "agentos.provider.selector._build_provider", lambda _: pytest.fail("wrong route")
    )
    events = await _turn(TurnRunner(selector, config=config), "worker")
    assert any(isinstance(e, ErrorEvent) and e.code == "no_provider" for e in events)


async def test_agent_pin_applies_to_manual_overflow_and_inline_compaction():
    from types import SimpleNamespace

    from agentos.engine.compaction_coordinator import CompactionCoordinator
    from agentos.engine.types import AgentConfig
    from agentos.gateway.rpc import RpcContext
    from agentos.gateway.rpc_chat import _build_context_overflow_compaction_config
    from agentos.gateway.rpc_sessions import _session_compaction_config

    config, selector = _gateway()
    key = "agent:local:webchat:turn"
    ctx = RpcContext(conn_id="test", config=config, provider_selector=selector)
    compact = _session_compaction_config(ctx, key, SimpleNamespace(agent_id="main"))
    assert compact.provider.provider_name == "ollama"
    assert compact.model == "qwen3:8b"
    overflow = await _build_context_overflow_compaction_config(ctx, key)
    assert overflow.provider.provider_name == "ollama"
    assert overflow.model == "qwen3:8b"
    runner = TurnRunner(selector, config=config)._for_agent("local")
    agent = SimpleNamespace(config=AgentConfig())
    runner._apply_compaction_summary_settings(agent)
    service = CompactionCoordinator(agent.config, compact.provider, key).service()
    assert service._chunk_summarizer is None
    assert service._provider is compact.provider


def test_explicit_active_provider_uses_live_settings_over_saved_profile():
    config = GatewayConfig(
        llm={"provider": "openai", "model": "gpt-5", "api_key": "active-only"},
        provider_profiles={"openai": {"base_url": "https://stale.invalid"}},
        agents=[{"id": "ops", "provider": "openai", "model": "gpt-5-mini"}],
    )
    _, selector = agent_llm_runtime(config, None, "ops")
    assert selector.current_config.api_key == "active-only"
    assert selector.current_config.base_url != "https://stale.invalid"
    assert selector.current_config.model == "gpt-5-mini"
    assert config.llm.model == "gpt-5"


async def test_ollama_turn_uses_native_endpoint_with_gateway_router_on(monkeypatch, tmp_path):
    import json

    import httpx

    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11500")
    config, selector = _gateway()
    config.agentos_router.enabled = True
    requests = []

    async def respond(_transport, request):
        requests.append(request)
        return httpx.Response(
            200,
            text='{"model":"qwen3:8b","message":{"role":"assistant",'
            '"content":"Local reply"},"done":false}\n'
            '{"model":"qwen3:8b","message":{"role":"assistant","content":""},"done":true}\n',
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    runner = TurnRunner(selector, tool_registry=ToolRegistry(), config=config)
    events = await _turn(runner, "local")
    assert [e.text for e in events if isinstance(e, TextDeltaEvent)] == ["Local reply"]
    (request,) = requests
    assert str(request.url) == "http://127.0.0.1:11500/api/chat"
    assert json.loads(request.content)["model"] == "qwen3:8b"
    assert "authorization" not in request.headers
