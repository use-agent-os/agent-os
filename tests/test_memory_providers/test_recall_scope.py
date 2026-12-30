"""Whose external memory a turn is given, and in which conversations.

``MEMORY.md``, ``USER.md``, the provider's own prompt block and proactive recall
stay out of group chats, scheduled runs and child sessions. The provider's
recall went into every turn, and an agent without a store of its own was given
``main``'s. Whole turns with a recording model: what counts is what it is sent.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from agentos.engine.runtime import TurnRunner
from agentos.gateway.config import AgentOSRouterConfig, AttachmentsConfig, GatewayConfig
from agentos.memory.providers.base import MemoryProvider
from agentos.memory.providers.manager import MemoryProviderManager
from agentos.provider import DoneEvent, Message, TextDeltaEvent
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.builtin.memory_tools import create_memory_tools
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import CallerKind, ToolContext, current_tool_context

RECALLED = "RECALLED-FROM-THE-STORE"
STATIC = "PROVIDER-PROMPT-BLOCK"


class _Store(MemoryProvider):
    """One agent's external store: what it is asked, told and shown."""

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.turns: list[str] = []
        self.writes: list[str] = []

    @property
    def name(self) -> str:
        return "fake"

    def is_available(self) -> bool:
        return True

    def system_prompt_block(self) -> str:
        return STATIC

    async def initialize(self, session_id: str, **kwargs: Any) -> None:
        return None

    async def prefetch(self, query: str, *, session_id: str = "") -> str:
        self.queries.append(query)
        return RECALLED

    async def sync_turn(self, user_content: str, *args: Any, **kwargs: Any) -> None:
        self.turns.append(user_content)

    async def on_memory_write(
        self, action: str, target: str, content: str, metadata: dict[str, Any] | None = None
    ) -> None:
        self.writes.append(content)

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return []

    async def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kw: Any) -> str:
        return "{}"

    async def shutdown(self) -> None:
        return None


def _manager(store: _Store) -> MemoryProviderManager:
    manager = MemoryProviderManager()
    assert manager.add_provider(store)
    return manager


class _Model:
    """A model that records what it is sent; also its own selector."""

    provider_name = "test"
    model = "test/model"
    current_config = SimpleNamespace(model="test/model")

    def __init__(self) -> None:
        self.sent = ""

    def chat(self, messages: list[Message], tools=None, config=None) -> AsyncIterator[Any]:
        self.sent = json.dumps(
            [getattr(config, "system", None), [m.model_dump(mode="json") for m in messages]]
        )
        return self._answer()

    async def _answer(self) -> AsyncIterator[Any]:
        yield TextDeltaEvent(text="answer")
        yield DoneEvent(stop_reason="end_turn", input_tokens=1, output_tokens=1)

    async def list_models(self) -> list[Any]:
        return []

    def clone(self) -> _Model:
        return self

    def resolve(self) -> _Model:
        return self

    def override_model(self, model: str, **_kw: Any) -> None:
        return None


async def _turn(tmp_path: Path, stores: dict[str, _Store], key: str, agent: str, **run: Any) -> str:
    """What the model is sent for one turn of *agent* in the session *key*."""
    storage = SessionStorage(":memory:")
    await storage.connect()
    try:
        sessions = SessionManager(storage, inject_time_prefix=False)
        await sessions.create(key, agent_id=agent)
        await sessions.append_message(key, "user", "what do you know?")
        model = _Model()
        runner = TurnRunner(
            provider_selector=model,
            session_manager=sessions,
            memory_provider_managers={name: _manager(store) for name, store in stores.items()},
            config=GatewayConfig(
                workspace_dir=str(tmp_path),
                attachments=AttachmentsConfig(media_root=str(tmp_path / "media")),
                agentos_router=AgentOSRouterConfig(enabled=False),
            ),
        )
        async for _ in runner.run(
            "what do you know?",
            key,
            agent_id=agent,
            tool_context=ToolContext(caller_kind=CallerKind.WEB, workspace_dir=str(tmp_path)),
            history_has_persisted_user=True,
            no_memory_capture=True,
            **run,
        ):
            pass
        assert "what do you know?" in model.sent
        return model.sent
    finally:
        await storage.close()


@pytest.mark.parametrize(
    "key", ["agent:main:main", "agent:main:webchat:1", "agent:main:telegram:direct:7"]
)
async def test_a_private_conversation_is_given_the_recall(tmp_path: Path, key: str) -> None:
    store = _Store()
    sent = await _turn(tmp_path, {"main": store}, key, "main")
    assert RECALLED in sent
    assert STATIC in sent
    assert store.queries == ["what do you know?"]


@pytest.mark.parametrize(
    "key",
    [
        "agent:main:telegram:group:-100",
        "agent:main:discord:channel:42",
        "agent:main:subagent:1",
        "cron:nightly:run:1",
    ],
)
async def test_a_shared_or_derived_conversation_is_not(tmp_path: Path, key: str) -> None:
    store = _Store()
    sent = await _turn(tmp_path, {"main": store}, key, "main")
    assert RECALLED not in sent
    assert STATIC not in sent
    # Not asked either: the question itself would leave for the provider.
    assert store.queries == []


async def test_a_stateless_prompt_is_not(tmp_path: Path) -> None:
    store = _Store()
    key = "agent:main:webchat:1"
    sent = await _turn(tmp_path, {"main": store}, key, "main", bootstrap_context_mode="stateless")
    assert RECALLED not in sent
    assert store.queries == []


async def test_an_agent_is_given_its_own_store_or_none(tmp_path: Path) -> None:
    main, helper = _Store(), _Store()
    key = "agent:helper:webchat:1"

    sent = await _turn(tmp_path, {"main": main}, key, "helper")
    assert RECALLED not in sent
    assert STATIC not in sent
    assert main.queries == []

    assert RECALLED in await _turn(tmp_path, {"main": main, "helper": helper}, key, "helper")
    assert main.queries == []
    assert helper.queries == ["what do you know?"]


async def test_a_turn_is_told_only_to_the_store_of_its_agent(tmp_path: Path) -> None:
    async def capture_turn(**_kw: Any) -> None:
        return None

    async def get_session(_key: str) -> Any:
        return SimpleNamespace(session_id="s1")

    main = _Store()
    manager = _manager(main)
    runner = TurnRunner(
        provider_selector=None,
        config=GatewayConfig(workspace_dir=str(tmp_path)),
        session_manager=SimpleNamespace(get_session=get_session),
        turn_capture_services={"main": SimpleNamespace(capture_turn=capture_turn)},
        memory_provider_managers={"main": manager},
    )
    with capture_logs() as logs:
        for agent in ("helper", "helper", "main"):
            await runner._capture_turn_memory(
                agent_id=agent,
                session_key=f"agent:{agent}:webchat:1",
                runtime_message=f"said to {agent}",
                final_text="answer",
                input_mode="user",
                tool_context=None,
                input_provenance=None,
            )
    await manager.flush_pending()
    assert main.turns == ["said to main"]
    # The owner can find out why the other one remembers nothing.
    said = [entry for entry in logs if entry["event"] == "memory.no_external_store"]
    assert [entry["agent_id"] for entry in said] == ["helper"]


async def test_a_memory_write_is_told_only_to_the_store_of_its_agent(tmp_path: Path) -> None:
    main = _Store()
    manager = _manager(main)
    registry = ToolRegistry()
    create_memory_tools(
        stores={"main": SimpleNamespace()},
        retrievers={"main": SimpleNamespace()},
        memory_dir=str(tmp_path),
        registry=registry,
        provider_managers={"main": manager},
    )
    memory = registry.get("memory").handler
    for agent in ("helper", "main"):
        token = current_tool_context.set(ToolContext(agent_id=agent))
        try:
            written = await memory(action="add", target="memory", content=f"fact of {agent}")
        finally:
            current_tool_context.reset(token)
        assert json.loads(written)["success"] is True
    await manager.flush_pending()
    assert main.writes == ["fact of main"]
