"""Tests for sessions domain RPC handlers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.attachment_refs import transcript_material_path
from agentos.engine.types import ArtifactEvent, DoneEvent, ErrorEvent
from agentos.gateway import rpc_chat, rpc_sessions
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_tasks import get_agent_task_registry
from agentos.gateway.attachment_ingest import (
    MAX_STAGED_PDF_BYTES,
    MAX_TOTAL_ATTACHMENT_BYTES,
)
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AgentEntryConfig, GatewayConfig
from agentos.gateway.input_normalization import LARGE_PASTE_CHARS, estimate_text_tokens
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc_sessions import _normalize_terminal_event_payload
from agentos.gateway.session_streams import get_session_streams
from agentos.gateway.uploads import set_upload_store
from agentos.gateway.websocket import SubscriptionManager, get_registry
from agentos.session.compaction import CompactionConfig


@dataclass
class FakeSession:
    session_key: str = "agent:main:abc123"
    session_id: str = "abc123"
    status: str = "running"
    agent_id: str = "main"
    created_at: int = 1000
    updated_at: int = 2000
    display_name: str | None = None
    derived_title: str | None = None
    channel: str | None = None
    chat_type: str = "unknown"
    group_id: str | None = None
    subject: str | None = None
    last_channel: str | None = None
    last_to: str | None = None
    last_account_id: str | None = None
    last_thread_id: str | None = None
    delivery_context: dict | None = None
    parent_session_key: str | None = None
    spawned_by: str | None = None
    origin: dict | None = None
    model: str | None = None
    model_override: str | None = None


class FakeStorage:
    def __init__(self, sessions: list[FakeSession] | None = None):
        self._sessions = {s.session_key: s for s in (sessions or [])}
        self._transcripts: dict[str, list] = {}
        self._agent_tasks: dict[str, list[SimpleNamespace]] = {}
        self.memory_durable_receipts: list[Any] = []
        self.list_agent_tasks_calls: list[str | None] = []
        self.list_agent_tasks_for_sessions_calls: list[tuple[str, ...]] = []

    async def list_sessions(self, limit: int | None = None) -> list[FakeSession]:
        result = list(self._sessions.values())
        if limit:
            result = result[:limit]
        return result

    async def get_session(self, key: str) -> FakeSession | None:
        return self._sessions.get(key)

    async def delete_session(self, key: str) -> None:
        if key not in self._sessions:
            raise KeyError(f"Session not found: {key}")
        del self._sessions[key]

    async def delete_transcript(self, session_id: str) -> None:
        self._transcripts.pop(session_id, None)

    async def list_agent_tasks(
        self,
        session_key: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[SimpleNamespace]:
        self.list_agent_tasks_calls.append(session_key)
        if session_key is None:
            rows = [row for values in self._agent_tasks.values() for row in values]
        else:
            rows = list(self._agent_tasks.get(session_key, []))
        if status is not None:
            rows = [row for row in rows if getattr(row, "status", None) == status]
        return rows[offset : offset + limit]

    async def list_agent_tasks_for_sessions(
        self,
        session_keys: list[str],
        limit_per_session: int = 100,
    ) -> dict[str, list[SimpleNamespace]]:
        self.list_agent_tasks_for_sessions_calls.append(tuple(session_keys))
        return {
            key: list(self._agent_tasks.get(key, []))[:limit_per_session] for key in session_keys
        }

    async def list_memory_durable_receipts(
        self,
        session_key: str | None = None,
        session_id: str | None = None,
        scope: str | None = None,
        status: str | None = None,
        coverage_turn_id: str | None = None,
        coverage_hash: str | None = None,
        coverage_entry_count: int | None = None,
        idempotency_key: str | None = None,
        limit: int = 100,
    ) -> list[Any]:
        rows = list(self.memory_durable_receipts)
        if session_key is not None:
            rows = [row for row in rows if getattr(row, "session_key", None) == session_key]
        if session_id is not None:
            rows = [row for row in rows if getattr(row, "session_id", None) == session_id]
        if scope is not None:
            rows = [row for row in rows if getattr(row, "scope", None) == scope]
        if status is not None:
            rows = [row for row in rows if getattr(row, "status", None) == status]
        if coverage_turn_id is not None:
            rows = [
                row for row in rows if getattr(row, "coverage_turn_id", None) == coverage_turn_id
            ]
        if coverage_hash is not None:
            rows = [row for row in rows if getattr(row, "coverage_hash", None) == coverage_hash]
        if coverage_entry_count is not None:
            rows = [
                row
                for row in rows
                if getattr(row, "coverage_entry_count", None) == coverage_entry_count
            ]
        if idempotency_key is not None:
            rows = [row for row in rows if getattr(row, "idempotency_key", None) == idempotency_key]
        return rows[:limit]


class FakeSessionManager:
    def __init__(self, sessions: list[FakeSession] | None = None):
        self._storage = FakeStorage(sessions)
        self._epoch_cache: dict[str, int] = {}
        self.created_messages: list[tuple[str, str, str]] = []
        self.removed_messages: list[tuple[str, str]] = []
        self.applied_intents: list[tuple[str, str]] = []
        self.truncate_calls: list[tuple[str, int]] = []
        self.compact_calls: list[tuple[str, int, object | None]] = []
        self.compact_kwargs: list[dict[str, Any]] = []
        self.compact_instructions: list[str | None] = []
        self.compact_summary = "summary for compacted context"
        self.compact_summary_source = "fallback"
        self.transcript: list[Any] = []
        self.archive_only_rotations: list[str] = []

    async def append_message(self, key: str, role: str = "user", content: str = "") -> Any:
        self.created_messages.append((key, role, content))
        return SimpleNamespace(
            message_id=f"msg-{len(self.created_messages)}",
            role=role,
            content=content,
        )

    async def remove_message(self, key: str, message_id: str) -> bool:
        self.removed_messages.append((key, message_id))
        return True

    async def create(
        self,
        session_key: str,
        agent_id: str = "main",
        display_name: str | None = None,
        model: str | None = None,
    ):
        session = FakeSession(
            session_key=session_key,
            session_id=session_key.rsplit(":", 1)[-1],
            agent_id=agent_id,
            display_name=display_name,
            model=model,
        )
        self._storage._sessions[session_key] = session
        return session

    async def get_or_create(
        self,
        session_key: str,
        agent_id: str = "main",
        display_name: str | None = None,
    ):
        session = await self._storage.get_session(session_key)
        if session is not None:
            return session
        return await self.create(
            session_key=session_key,
            agent_id=agent_id,
            display_name=display_name,
        )

    async def get_transcript(self, key: str) -> list:
        return list(self.transcript)

    async def truncate(self, session_key: str, max_messages: int = 20) -> dict:
        session = await self._storage.get_session(session_key)
        if session is None:
            raise KeyError(f"Session not found: {session_key}")
        self.truncate_calls.append((session_key, max_messages))
        return {"truncated": False, "before_count": 0, "after_count": 0}

    async def compact(self, session_key: str, context_window_tokens: int, config=None) -> str:
        session = await self._storage.get_session(session_key)
        if session is None:
            raise KeyError(f"Session not found: {session_key}")
        self.compact_calls.append((session_key, context_window_tokens, config))
        return self.compact_summary

    async def compact_with_result(
        self,
        session_key: str,
        context_window_tokens: int,
        config=None,
        custom_instructions: str | None = None,
        **kwargs: Any,
    ):
        self.compact_kwargs.append(dict(kwargs))
        self.compact_instructions.append(custom_instructions)
        summary = await self.compact(session_key, context_window_tokens, config)
        return SimpleNamespace(
            summary=summary,
            removed_count=1 if summary else 0,
            kept_entries=[],
            summary_source=self.compact_summary_source if summary else "skipped",
            tokens_before=1200,
            tokens_after=400,
            remaining_budget_tokens=max(context_window_tokens - 400, 0),
        )

    async def apply_intent(self, session_key: str, intent: str, **kwargs):
        self.applied_intents.append((session_key, str(intent)))
        session = await self._storage.get_session(session_key)
        if session is None:
            session = await self.create(session_key, agent_id=kwargs.get("agent_id", "main"))
            return session, True
        if str(intent) == "new_chat":
            raise ValueError("session_key conflict")
        if str(intent) == "continue":
            return session, False
        if str(intent) != "reset_same_key":
            raise KeyError(f"Session not found: {session_key}")
        old_id = session.session_id
        await self._storage.delete_transcript(old_id)
        session.session_id = f"{old_id}-rotated"
        return session, True

    async def rotate_session_id_archive_only(self, session_key: str):
        session = await self._storage.get_session(session_key)
        if session is None:
            raise KeyError(f"Session not found: {session_key}")
        self.archive_only_rotations.append(session_key)
        old_id = session.session_id
        session.session_id = f"{old_id}-archived"
        return session


class SlowCompactionSessionManager(FakeSessionManager):
    def __init__(self, sessions: list[FakeSession] | None = None):
        super().__init__(sessions)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def compact(self, session_key: str, context_window_tokens: int, config=None) -> str:
        self.started.set()
        await self.release.wait()
        return await super().compact(session_key, context_window_tokens, config)


def make_ctx(session_manager=None, **kwargs) -> RpcContext:
    defaults = {
        "conn_id": "test-conn",
        "config": GatewayConfig(),
    }
    defaults.update(kwargs)
    ctx = RpcContext(**defaults)
    ctx.session_manager = session_manager
    return ctx


def _capture_compaction_emits(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, str, dict[str, Any]]]:
    emitted: list[tuple[str, str, dict[str, Any]]] = []

    async def _record_emit(
        _ctx: RpcContext,
        session_key: str,
        event_name: str,
        payload: dict[str, Any],
    ) -> None:
        emitted.append((session_key, event_name, payload))

    monkeypatch.setattr(rpc_sessions, "_emit_to_subscribers", _record_emit)
    return emitted


def _checkpoint_receipt(
    session: FakeSession,
    *,
    turn_id: str,
    entries: list[Any],
    status: str = "checkpoint_saved",
) -> SimpleNamespace:
    from agentos.memory.checkpoint import checkpoint_coverage_hash, checkpoint_turn_id

    return SimpleNamespace(
        session_key=session.session_key,
        session_id=session.session_id,
        turn_id=turn_id,
        scope="checkpoint",
        status=status,
        source_path="memory/.checkpoints/agent-main-webchat-abc/turn-1.jsonl",
        content_hash="h1",
        coverage_turn_id=checkpoint_turn_id(entries),
        coverage_hash=checkpoint_coverage_hash(entries),
        coverage_entry_count=len(entries),
    )


class _FakeCompactionProvider:
    provider_name = "openai"

    def __init__(
        self,
        *,
        api_key: str = "provider-key",
        model: str = "provider/model",
        base_url: str = "https://openrouter.ai/api/v1",
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url

    @property
    def model(self) -> str:
        return self._model


class _FakeSelectorClone:
    def __init__(self, provider: _FakeCompactionProvider) -> None:
        self.provider = provider
        self.override_calls: list[str] = []

    def override_model(self, model: str) -> None:
        self.override_calls.append(model)
        self.provider._model = model

    def resolve(self) -> _FakeCompactionProvider:
        return self.provider


class _FakeProviderSelector:
    def __init__(self, provider: _FakeCompactionProvider | None = None) -> None:
        self.provider = provider or _FakeCompactionProvider()
        self.clone_instance = _FakeSelectorClone(self.provider)
        self.override_calls: list[str] = []

    def clone(self) -> _FakeSelectorClone:
        return self.clone_instance

    def override_model(self, model: str) -> None:
        self.override_calls.append(model)

    def resolve(self) -> _FakeCompactionProvider:
        return self.provider


class _LegacyCompactManager:
    def __init__(self, session: FakeSession) -> None:
        self._storage = FakeStorage([session])
        self.compact_calls: list[tuple[str, int]] = []

    async def compact(self, session_key: str, context_window_tokens: int) -> str:
        self.compact_calls.append((session_key, context_window_tokens))
        return "legacy summary"


class _ReplayConn:
    def __init__(self, conn_id: str) -> None:
        self.conn_id = conn_id
        self.events: list[tuple[str, dict, dict | None]] = []

    async def send_event(
        self,
        event: str,
        payload: dict | None = None,
        meta: dict | None = None,
    ) -> None:
        self.events.append((event, payload or {}, meta))


class _RecordingTurnRunner:
    def __init__(self) -> None:
        self.run_calls: list[dict[str, Any]] = []
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_session_lock(self, session_key: str) -> asyncio.Lock:
        return self._locks.setdefault(session_key, asyncio.Lock())

    async def run(self, message: str, session_key: str, **kwargs):
        self.run_calls.append({"message": message, "session_key": session_key, **kwargs})
        yield DoneEvent()


class _FakeUploadStore:
    def __init__(self, entries: dict[str, tuple[bytes, dict[str, Any]]]) -> None:
        self.entries = entries
        self.evicted: list[str] = []

    async def get(self, file_uuid: str) -> tuple[bytes, dict[str, Any]]:
        return self.entries[file_uuid]

    async def evict(self, file_uuid: str) -> bool:
        self.evicted.append(file_uuid)
        return self.entries.pop(file_uuid, None) is not None


def _exact_pdf(size: int) -> bytes:
    header = b"%PDF-1.4\n"
    return header + b"a" * (size - len(header))


def _ctx_config_with_media_root(tmp_path) -> GatewayConfig:
    cfg = GatewayConfig()
    cfg.attachments.media_root = str(tmp_path)
    return cfg


@pytest.fixture
def dispatcher():
    return get_dispatcher()


@pytest.fixture
def session():
    return FakeSession()


@pytest.fixture
def ctx_with_sessions(session):
    return make_ctx(session_manager=FakeSessionManager([session]))


@pytest.fixture
def ctx_no_manager():
    return make_ctx(session_manager=None)


class TestSessionsCreate:
    @pytest.mark.asyncio
    async def test_create_stub(self, dispatcher, ctx_no_manager):
        res = await dispatcher.dispatch(
            "r1", "sessions.create", {"agentId": "myagent"}, ctx_no_manager
        )
        assert res.ok is True
        assert res.payload["key"].startswith("agent:myagent:")
        assert "sessionId" in res.payload

    @pytest.mark.asyncio
    async def test_create_defaults(self, dispatcher, ctx_no_manager):
        res = await dispatcher.dispatch("r1", "sessions.create", None, ctx_no_manager)
        assert res.ok is True
        assert res.payload["key"].startswith("agent:main:")

    @pytest.mark.asyncio
    async def test_create_cli_kind_uses_cli_session_namespace(self, dispatcher, ctx_no_manager):
        res = await dispatcher.dispatch(
            "r1", "sessions.create", {"agentId": "myagent", "kind": "cli"}, ctx_no_manager
        )
        assert res.ok is True
        assert res.payload["key"].startswith("agent:myagent:cli:")

    @pytest.mark.asyncio
    async def test_create_webchat_kind_uses_webchat_session_namespace(
        self, dispatcher, ctx_no_manager
    ):
        res = await dispatcher.dispatch(
            "r1", "sessions.create", {"agentId": "myagent", "kind": "webchat"}, ctx_no_manager
        )
        assert res.ok is True
        assert res.payload["key"].startswith("agent:myagent:webchat:")

    @pytest.mark.asyncio
    async def test_create_with_message_requires_manager(self, dispatcher, ctx_no_manager):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "myagent", "message": "hello"},
            ctx_no_manager,
        )
        assert res.ok is False
        assert res.error.code == "UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_create_with_message_seeds_transcript(self, dispatcher):
        session_manager = FakeSessionManager()
        ctx = make_ctx(session_manager=session_manager)
        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "myagent", "message": "hello"},
            ctx,
        )
        assert res.ok is True
        assert res.payload["seededMessage"] is True
        assert session_manager.created_messages == [(res.payload["key"], "user", "hello")]

    @pytest.mark.asyncio
    async def test_create_uses_agent_registry_model_when_model_not_explicit(self, dispatcher):
        cfg = GatewayConfig(agents=[AgentEntryConfig(id="ops", model="agent/default")])
        registry = AgentRegistry(cfg, persist_changes=False)
        session_manager = FakeSessionManager()
        ctx = make_ctx(session_manager=session_manager, config=cfg, agent_registry=registry)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "ops"},
            ctx,
        )

        assert res.ok is True
        session = session_manager._storage._sessions[res.payload["key"]]
        assert session.model == "agent/default"

    @pytest.mark.asyncio
    async def test_create_explicit_model_overrides_agent_registry_model(self, dispatcher):
        cfg = GatewayConfig(agents=[AgentEntryConfig(id="ops", model="agent/default")])
        registry = AgentRegistry(cfg, persist_changes=False)
        session_manager = FakeSessionManager()
        ctx = make_ctx(session_manager=session_manager, config=cfg, agent_registry=registry)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "ops", "model": "explicit/model"},
            ctx,
        )

        assert res.ok is True
        session = session_manager._storage._sessions[res.payload["key"]]
        assert session.model == "explicit/model"

    @pytest.mark.asyncio
    async def test_create_rejects_missing_agent_when_registry_present(self, dispatcher):
        cfg = GatewayConfig(agents=[AgentEntryConfig(id="ops", model="agent/default")])
        registry = AgentRegistry(cfg, persist_changes=False)
        session_manager = FakeSessionManager()
        ctx = make_ctx(session_manager=session_manager, config=cfg, agent_registry=registry)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "ghost"},
            ctx,
        )

        assert res.ok is False
        assert res.error.code == "agent.not_found"
        assert res.error.details == {"agentId": "ghost"}

    @pytest.mark.asyncio
    async def test_create_with_create_if_missing_does_not_create_agent(self, dispatcher):
        cfg = GatewayConfig()
        registry = AgentRegistry(cfg, persist_changes=False)
        session_manager = FakeSessionManager()
        ctx = make_ctx(
            session_manager=session_manager,
            config=cfg,
            agent_registry=registry,
        )

        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {
                "agentId": "dragons",
                "agentName": "Dragons",
                "createAgentIfMissing": True,
                "model": "openai/test",
            },
            ctx,
        )

        assert res.ok is False
        assert res.error.code == "agent.not_found"
        assert res.error.details == {"agentId": "dragons"}
        assert cfg.agents == []
        assert session_manager._storage._sessions == {}

    @pytest.mark.asyncio
    async def test_create_with_create_if_missing_existing_agent_no_duplicate(self, dispatcher):
        cfg = GatewayConfig(agents=[AgentEntryConfig(id="ops", model="agent/default")])
        registry = AgentRegistry(cfg, persist_changes=False)
        session_manager = FakeSessionManager()
        ctx = make_ctx(session_manager=session_manager, config=cfg, agent_registry=registry)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "ops", "createAgentIfMissing": True},
            ctx,
        )

        assert res.ok is True
        assert sum(1 for a in cfg.agents if a.id == "ops") == 1

    @pytest.mark.asyncio
    async def test_create_main_agent_passes_without_registry(self, dispatcher):
        # No agent_registry on ctx; agentId="main" must always pass through.
        session_manager = FakeSessionManager()
        ctx = make_ctx(session_manager=session_manager)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.create",
            {"agentId": "main"},
            ctx,
        )

        assert res.ok is True


class TestSessionsList:
    @pytest.mark.asyncio
    async def test_list_includes_source_and_delivery_metadata(self, dispatcher):
        session = FakeSession(
            session_key="agent:main:webchat:abc12345",
            display_name="WebChat",
            last_channel="slack",
            last_to="C123",
            last_account_id="acct-1",
            last_thread_id="1700.1",
            delivery_context={"channel_id": "C123"},
        )
        ctx = make_ctx(session_manager=FakeSessionManager([session]))

        res = await dispatcher.dispatch("r1", "sessions.list", None, ctx)

        assert res.ok is True
        row = res.payload["sessions"][0]
        assert row["agent_id"] == "main"
        assert row["display_name"] == "WebChat"
        assert row["source_kind"] == "webui"
        assert row["channel_kind"] == "slack"
        assert row["last_channel"] == "slack"
        assert row["last_to"] == "C123"
        assert row["delivery_context"] == {"channel_id": "C123"}

    @pytest.mark.asyncio
    async def test_list_exposes_persisted_active_task_without_runtime(self, dispatcher):
        session = FakeSession(session_key="agent:main:webchat:task-ledger")
        manager = FakeSessionManager([session])
        manager._storage._agent_tasks[session.session_key] = [
            SimpleNamespace(
                task_id="task-1",
                status="running",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=100,
                started_at=110,
                finished_at=None,
                terminal_reason=None,
            )
        ]
        ctx = make_ctx(session_manager=manager, task_runtime=None)

        res = await dispatcher.dispatch("r1", "sessions.list", None, ctx)

        assert res.ok is True
        row = res.payload["sessions"][0]
        assert row["tasks"][0]["task_id"] == "task-1"
        assert row["active_task"]["task_id"] == "task-1"
        assert row["last_task"]["task_id"] == "task-1"
        assert row["run_status"] == "running"

    @pytest.mark.asyncio
    async def test_list_prefers_running_active_task_over_newer_queued_task(self, dispatcher):
        session = FakeSession(session_key="agent:main:webchat:running-priority")
        manager = FakeSessionManager([session])
        manager._storage._agent_tasks[session.session_key] = [
            SimpleNamespace(
                task_id="task-running",
                status="running",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=100,
                started_at=110,
                finished_at=None,
                terminal_reason=None,
            ),
            SimpleNamespace(
                task_id="task-queued",
                status="queued",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=200,
                started_at=None,
                finished_at=None,
                terminal_reason=None,
            ),
        ]
        ctx = make_ctx(session_manager=manager, task_runtime=None)

        res = await dispatcher.dispatch("r1", "sessions.list", None, ctx)

        assert res.ok is True
        row = res.payload["sessions"][0]
        assert row["active_task"]["task_id"] == "task-running"
        assert row["run_status"] == "running"

    @pytest.mark.asyncio
    async def test_list_batches_persisted_task_state_for_visible_sessions(self, dispatcher):
        one = FakeSession(session_key="agent:main:webchat:one")
        two = FakeSession(session_key="agent:main:webchat:two")
        manager = FakeSessionManager([one, two])
        manager._storage._agent_tasks[one.session_key] = [
            SimpleNamespace(
                task_id="task-one",
                status="running",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=100,
                started_at=110,
                finished_at=None,
                terminal_reason=None,
            )
        ]
        manager._storage._agent_tasks[two.session_key] = [
            SimpleNamespace(
                task_id="task-two",
                status="succeeded",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=90,
                started_at=95,
                finished_at=120,
                terminal_reason="completed",
            )
        ]
        ctx = make_ctx(session_manager=manager, task_runtime=None)

        res = await dispatcher.dispatch("r1", "sessions.list", None, ctx)

        assert res.ok is True
        by_key = {row["key"]: row for row in res.payload["sessions"]}
        assert by_key[one.session_key]["active_task"]["task_id"] == "task-one"
        assert by_key[two.session_key]["last_task"]["task_id"] == "task-two"
        assert manager._storage.list_agent_tasks_for_sessions_calls == [
            (one.session_key, two.session_key)
        ]
        assert manager._storage.list_agent_tasks_calls == []


class _LimitAwareSessionManager(FakeSessionManager):
    """A session manager whose ``get_transcript`` declares the ``limit`` bound.

    The plain :class:`FakeSessionManager` accepts the key alone, which is the
    older duck-typed shape; this one records how the send path asked so the
    bound itself can be asserted.
    """

    def __init__(self, sessions: list[FakeSession] | None = None) -> None:
        super().__init__(sessions)
        self.transcript_limits: list[int | None] = []

    async def get_transcript(self, key: str, limit: int | None = None) -> list:
        self.transcript_limits.append(limit)
        entries = list(self.transcript)
        return entries if limit is None else entries[:limit]


class TestSessionsSend:
    @pytest.mark.asyncio
    async def test_send_clears_once_grants_of_its_own_session_only(
        self, dispatcher, ctx_with_sessions, session
    ):
        """A turn starting here must not disarm a concurrent session's approval.

        The "once" scope means "until this session's next user message", so a
        sibling session sending a message is not the event that ends it.
        """
        from agentos.sandbox.intent_cache import get_intent_cache, reset_intent_cache

        reset_intent_cache()
        cache = get_intent_cache()
        cache.record("rm /tmp/agentos-sender", session_key=session.session_key)
        cache.record("rm /tmp/agentos-bystander", session_key="agent:other:main")
        try:
            res = await dispatcher.dispatch(
                "r1",
                "sessions.send",
                {"key": session.session_key, "message": "hello"},
                ctx_with_sessions,
            )

            assert res.ok is True
            # The turn runs in a background task; yield until it has started.
            for _ in range(100):
                if not cache.check("rm /tmp/agentos-sender", session_key=session.session_key):
                    break
                await asyncio.sleep(0)

            assert cache.check("rm /tmp/agentos-sender", session_key=session.session_key) is False
            assert cache.check("rm /tmp/agentos-bystander", session_key="agent:other:main") is True
        finally:
            reset_intent_cache()

    @pytest.mark.asyncio
    async def test_send_valid(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx_with_sessions,
        )
        assert res.ok is True
        assert ctx_with_sessions.session_manager.applied_intents == [
            (session.session_key, "continue")
        ]

    @pytest.mark.asyncio
    async def test_send_preserves_persisted_message_on_context_budget_terminal_error(
        self, dispatcher, session
    ):
        class _BudgetErrorTurnRunner(_RecordingTurnRunner):
            async def run(self, message: str, session_key: str, **kwargs):
                self.run_calls.append({"message": message, "session_key": session_key, **kwargs})
                yield ErrorEvent(
                    message='{"fallback_reason":"provider_request_budget_exhausted"}',
                    code="provider_request_budget_exhausted",
                )

        manager = FakeSessionManager([session])
        runner = _BudgetErrorTurnRunner()
        ctx = make_ctx(session_manager=manager, turn_runner=runner)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "keep this overlong input"},
            ctx,
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        assert manager.created_messages == [
            (session.session_key, "user", "keep this overlong input")
        ]
        assert manager.removed_messages == []

    @pytest.mark.asyncio
    async def test_send_streams_a_published_artifact_as_session_event_artifact(
        self, dispatcher, session, monkeypatch
    ):
        # The engine's event carries the artifact ref's own kind.
        artifact = {
            "id": "art-live",
            "kind": "artifact_ref",
            "name": "cards.json",
            "mime": "application/vnd.agentos.cards+json",
            "size": 2,
            "sha256": "a" * 64,
            "session_id": "session-1",
            "session_key": session.session_key,
            "source": "publish_artifact",
            "download_url": "/api/v1/artifacts/art-live",
        }

        class _PublishingTurnRunner(_RecordingTurnRunner):
            async def run(self, message: str, session_key: str, **kwargs):
                yield ArtifactEvent(**artifact)
                yield DoneEvent()

        emitted = _capture_compaction_emits(monkeypatch)
        ctx = make_ctx(
            session_manager=FakeSessionManager([session]), turn_runner=_PublishingTurnRunner()
        )

        res = await dispatcher.dispatch(
            "r1", "sessions.send", {"key": session.session_key, "message": "chart it"}, ctx
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        frames = [(name, payload) for _, name, payload in emitted if "artifact" in name]
        assert [name for name, _ in frames] == ["session.event.artifact"]
        assert frames[0][1]["id"] == "art-live"

    @pytest.mark.asyncio
    async def test_send_passes_persisted_user_message_id_to_task_runtime(self, dispatcher, session):
        class RecordingTaskRuntime:
            def __init__(self) -> None:
                self.enqueue_calls: list[dict[str, Any]] = []

            async def enqueue(self, envelope, message: str, **kwargs: Any):
                self.enqueue_calls.append({"envelope": envelope, "message": message, **kwargs})
                return SimpleNamespace(
                    task_id="task-1",
                    session_key=envelope.session_key,
                    status="queued",
                )

        runtime = RecordingTaskRuntime()
        manager = FakeSessionManager([session])
        ctx = make_ctx(session_manager=manager, task_runtime=runtime)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )

        assert res.ok is True
        assert runtime.enqueue_calls[0]["persisted_user_message_id"] == "msg-1"
        assert (
            runtime.enqueue_calls[0]["envelope"].metadata.get("persisted_user_message_id") is None
        )

    @pytest.mark.asyncio
    async def test_send_probes_freshness_with_a_bounded_transcript_read(self, dispatcher):
        """The freshness probe reads one row, not the whole history.

        Only emptiness is being decided, but the unbounded read deserialised
        every entry of the session on every user message -- on the send path,
        so the cost grew with the conversation the user was still having.
        """
        session = FakeSession(session_key="agent:main:webchat:bounded-probe")
        manager = _LimitAwareSessionManager([session])
        manager.transcript = [SimpleNamespace(role="user", content=f"turn {i}") for i in range(500)]
        runner = _RecordingTurnRunner()
        ctx = make_ctx(session_manager=manager, task_runtime=None, turn_runner=runner)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        assert manager.transcript_limits == [1]
        assert runner.run_calls[0]["fresh_user_session"] is False

    @pytest.mark.asyncio
    async def test_send_bounded_probe_still_reports_a_fresh_session(self, dispatcher):
        """Bounding the read must not change the answer for an empty session."""
        session = FakeSession(session_key="agent:main:webchat:bounded-fresh")
        manager = _LimitAwareSessionManager([session])
        manager.transcript = []
        runner = _RecordingTurnRunner()
        ctx = make_ctx(session_manager=manager, task_runtime=None, turn_runner=runner)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        assert manager.transcript_limits == [1]
        assert runner.run_calls[0]["fresh_user_session"] is True

    @pytest.mark.asyncio
    async def test_send_omits_the_bound_for_a_manager_without_a_limit_parameter(self, dispatcher):
        """A manager that predates ``limit`` is still called with the key alone.

        The call is duck-typed, so passing the bound unconditionally would
        raise ``TypeError`` against every such implementation rather than
        merely reading more rows than needed.
        """
        session = FakeSession(session_key="agent:main:webchat:no-limit-param")
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(role="user", content="previous")]
        runner = _RecordingTurnRunner()
        ctx = make_ctx(session_manager=manager, task_runtime=None, turn_runner=runner)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        assert runner.run_calls[0]["fresh_user_session"] is False

    @pytest.mark.asyncio
    async def test_send_marks_empty_transcript_as_fresh_user_session(self, dispatcher, session):
        class RecordingTaskRuntime:
            def __init__(self) -> None:
                self.enqueue_calls: list[dict[str, Any]] = []

            async def enqueue(self, envelope, message: str, **kwargs: Any):
                self.enqueue_calls.append({"envelope": envelope, "message": message, **kwargs})
                return SimpleNamespace(
                    task_id="task-1",
                    session_key=envelope.session_key,
                    status="queued",
                )

        runtime = RecordingTaskRuntime()
        manager = FakeSessionManager([session])
        manager.transcript = []
        ctx = make_ctx(session_manager=manager, task_runtime=runtime)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )

        assert res.ok is True
        assert runtime.enqueue_calls[0]["fresh_user_session"] is True

    @pytest.mark.asyncio
    async def test_send_marks_non_empty_transcript_as_not_fresh_user_session(
        self, dispatcher, session
    ):
        class RecordingTaskRuntime:
            def __init__(self) -> None:
                self.enqueue_calls: list[dict[str, Any]] = []

            async def enqueue(self, envelope, message: str, **kwargs: Any):
                self.enqueue_calls.append({"envelope": envelope, "message": message, **kwargs})
                return SimpleNamespace(
                    task_id="task-1",
                    session_key=envelope.session_key,
                    status="queued",
                )

        runtime = RecordingTaskRuntime()
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(role="user", content="previous")]
        ctx = make_ctx(session_manager=manager, task_runtime=runtime)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )

        assert res.ok is True
        assert runtime.enqueue_calls[0]["fresh_user_session"] is False

    @pytest.mark.asyncio
    async def test_send_marks_direct_runner_empty_transcript_as_fresh_user_session(
        self, dispatcher
    ):
        session = FakeSession(session_key="agent:main:webchat:fresh-direct")
        manager = FakeSessionManager([session])
        manager.transcript = []
        runner = _RecordingTurnRunner()
        ctx = make_ctx(
            session_manager=manager,
            task_runtime=None,
            turn_runner=runner,
        )

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        assert runner.run_calls[0]["fresh_user_session"] is True

    def test_send_prefers_agent_encoded_in_session_key_for_routing(self, dispatcher):
        class RecordingTaskRuntime:
            def __init__(self) -> None:
                self.enqueue_calls: list[dict[str, Any]] = []

            async def enqueue(self, envelope, message: str, **kwargs: Any):
                self.enqueue_calls.append({"envelope": envelope, "message": message, **kwargs})
                return SimpleNamespace(
                    task_id="task-1",
                    session_key=envelope.session_key,
                    status="queued",
                )

        session = FakeSession(
            session_key="agent:kid-project:webchat:test",
            session_id="test",
            agent_id="main",
        )
        runtime = RecordingTaskRuntime()
        manager = FakeSessionManager([session])
        ctx = make_ctx(session_manager=manager, task_runtime=runtime)

        async def _run():
            return await dispatcher.dispatch(
                "r1",
                "sessions.send",
                {"key": session.session_key, "message": "hello"},
                ctx,
            )

        res = asyncio.run(_run())

        assert res.ok is True
        assert runtime.enqueue_calls[0]["envelope"].agent_id == "kid-project"

    def test_legacy_session_error_payload_is_terminal_message_normalized(self):
        payload = _normalize_terminal_event_payload(
            "session.event.error",
            {
                "message": "Session event stream idle before terminal event",
                "code": "stream_idle_timeout",
            },
        )

        assert payload["message"] == "The task timed out before it could finish."
        assert payload["terminal_message"] == "The task timed out before it could finish."
        assert payload["terminal_reason"] == "timeout"
        assert payload["error_message"] == "The task timed out before it could finish."

    @pytest.mark.asyncio
    async def test_send_reset_same_key_intent_applies_before_append(
        self, dispatcher, ctx_with_sessions, session
    ):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {
                "key": session.session_key,
                "message": "fresh start",
                "intent": "reset_same_key",
            },
            ctx_with_sessions,
        )

        assert res.ok is True
        assert ctx_with_sessions.session_manager.applied_intents == [
            (session.session_key, "reset_same_key")
        ]
        assert ctx_with_sessions.session_manager.created_messages[0] == (
            session.session_key,
            "user",
            "fresh start",
        )

    @pytest.mark.asyncio
    async def test_a_send_posing_as_another_session_is_refused_before_it_changes_anything(
        self, dispatcher, ctx_with_sessions, session
    ):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {
                "key": session.session_key,
                "message": "fresh start",
                "intent": "reset_same_key",
                "input_provenance": {"kind": "inter_session", "source_session_key": "agent:x:y"},
            },
            ctx_with_sessions,
        )

        assert res.ok is False
        assert "inter_session" in str(res.error)
        assert ctx_with_sessions.session_manager.applied_intents == []
        assert ctx_with_sessions.session_manager.created_messages == []

    @pytest.mark.asyncio
    async def test_send_new_chat_intent_creates_missing_key(self, dispatcher):
        manager = FakeSessionManager()
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {
                "key": "agent:default:fresh",
                "message": "fresh",
                "intent": "new_chat",
            },
            ctx,
        )

        assert res.ok is True
        assert manager.applied_intents == [("agent:main:fresh", "new_chat")]
        assert manager.created_messages[0] == ("agent:main:fresh", "user", "fresh")

    @pytest.mark.asyncio
    async def test_send_missing_message(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1", "sessions.send", {"key": session.session_key}, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"

    @pytest.mark.asyncio
    async def test_send_missing_key(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch("r1", "sessions.send", {"message": "hi"}, ctx_with_sessions)
        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"

    @pytest.mark.asyncio
    async def test_send_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": "nonexistent", "message": "hi"},
            ctx_with_sessions,
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"

    @pytest.mark.asyncio
    async def test_send_rejects_too_many_attachments(self, dispatcher, ctx_with_sessions, session):
        # The per-turn cap is 10; 11 must be rejected.
        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {
                "key": session.session_key,
                "message": "hi",
                "attachments": [{"type": "image/png", "data": "QQ=="}] * 11,
            },
            ctx_with_sessions,
        )
        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"

    @pytest.mark.asyncio
    async def test_send_persists_web_attachment_display_text_without_changing_cli(
        self,
        dispatcher,
    ):
        attachment = {"type": "image/png", "data": "aW1hZ2U=", "name": "image.png"}

        web_session = FakeSession(
            session_key="agent:main:webchat:web-display",
            session_id="web-display",
        )
        web_manager = FakeSessionManager([web_session])
        web_runner = _RecordingTurnRunner()
        web_ctx = make_ctx(session_manager=web_manager, turn_runner=web_runner)
        web_res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {
                "key": web_session.session_key,
                "message": "Describe these attachments",
                "displayText": "",
                "attachments": [attachment],
                "_source": {"caller_kind": "web", "channel_kind": "webchat"},
            },
            web_ctx,
        )
        web_task = get_agent_task_registry().get(web_session.session_key)
        if web_task is not None:
            await web_task

        assert web_res.ok is True
        web_persisted = json.loads(web_manager.created_messages[0][2])
        assert web_persisted["text"] == "Describe these attachments"
        assert web_persisted["display_text"] == ""
        assert web_runner.run_calls[0]["message"] == "Describe these attachments"

        cli_session = FakeSession(
            session_key="agent:main:cli:cli-display",
            session_id="cli-display",
        )
        cli_manager = FakeSessionManager([cli_session])
        cli_runner = _RecordingTurnRunner()
        cli_ctx = make_ctx(session_manager=cli_manager, turn_runner=cli_runner)
        cli_res = await dispatcher.dispatch(
            "r2",
            "sessions.send",
            {
                "key": cli_session.session_key,
                "message": "Describe these attachments",
                "displayText": "",
                "attachments": [attachment],
                "_source": {"caller_kind": "cli", "channel_kind": "cli"},
            },
            cli_ctx,
        )
        cli_task = get_agent_task_registry().get(cli_session.session_key)
        if cli_task is not None:
            await cli_task

        assert cli_res.ok is True
        cli_persisted = json.loads(cli_manager.created_messages[0][2])
        assert cli_persisted["text"] == "Describe these attachments"
        assert "display_text" not in cli_persisted
        assert cli_runner.run_calls[0]["message"] == "Describe these attachments"

    @pytest.mark.asyncio
    async def test_web_large_paste_is_normalized_before_turn_runner(
        self,
        dispatcher,
        tmp_path,
    ):
        raw = "a" * LARGE_PASTE_CHARS
        placeholder = "Please process the attached pasted text."
        web_session = FakeSession(
            session_key="agent:main:webchat:web-large-paste",
            session_id="web-large-paste",
        )
        web_manager = FakeSessionManager([web_session])
        web_runner = _RecordingTurnRunner()
        web_ctx = make_ctx(
            session_manager=web_manager,
            turn_runner=web_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-web-large-paste",
            "sessions.send",
            {
                "key": web_session.session_key,
                "message": raw,
                "inputProvenance": {"kind": "webchat_clip", "surface": "test"},
                "_source": {"caller_kind": "web", "channel_kind": "webchat"},
            },
            web_ctx,
        )
        web_task = get_agent_task_registry().get(web_session.session_key)
        if web_task is not None:
            await web_task

        assert res.ok is True
        assert web_runner.run_calls[0]["message"] == placeholder
        assert web_runner.run_calls[0]["semantic_message"] == placeholder
        runner_attachments = web_runner.run_calls[0]["attachments"]
        assert len(runner_attachments) == 1
        assert runner_attachments[0]["kind"] == "attachment_ref"
        assert runner_attachments[0]["source"] == "input_normalization"
        assert runner_attachments[0]["type"] == "text/plain"
        assert runner_attachments[0]["name"].startswith("webchat-paste-")
        assert "data" not in runner_attachments[0]
        assert runner_attachments[0]["_provider_inline_policy"] == "preview_only"
        material_path = transcript_material_path(
            tmp_path,
            web_session.session_id,
            runner_attachments[0]["sha256"],
        )
        assert material_path.read_text(encoding="utf-8") == raw

        persisted = json.loads(web_manager.created_messages[0][2])
        assert persisted["text"] == placeholder
        assert len(persisted["attachments"]) == 1
        assert persisted["attachments"][0]["sha256_ref"] == runner_attachments[0]["sha256"]
        assert persisted["attachments"][0]["name"].startswith("webchat-paste-")

        provenance = web_runner.run_calls[0]["input_provenance"]
        assert provenance["kind"] == "webchat_clip"
        assert provenance["surface"] == "test"
        assert provenance["input_normalization"]["guard_action"] == ("generated_text_attachment")
        assert provenance["input_normalization"]["original_chars"] == len(raw)
        assert provenance["input_normalization"]["generated_attachment_count"] == 1
        assert provenance["input_normalization"]["material_estimated_tokens"] == (
            estimate_text_tokens(raw)
        )

    @pytest.mark.asyncio
    async def test_web_large_paste_material_uses_canonical_session_id(
        self,
        dispatcher,
        tmp_path,
    ):
        raw = "a" * LARGE_PASTE_CHARS
        web_session = FakeSession(
            session_key="agent:main:webchat:web-large-paste",
            session_id="canonical-transcript-id",
        )
        web_manager = FakeSessionManager([web_session])
        web_runner = _RecordingTurnRunner()
        web_ctx = make_ctx(
            session_manager=web_manager,
            turn_runner=web_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-web-large-paste-canonical-id",
            "sessions.send",
            {
                "key": web_session.session_key,
                "message": raw,
                "_source": {"caller_kind": "web", "channel_kind": "webchat"},
            },
            web_ctx,
        )
        web_task = get_agent_task_registry().get(web_session.session_key)
        if web_task is not None:
            await web_task

        assert res.ok is True
        runtime_attachment = web_runner.run_calls[0]["attachments"][0]
        assert runtime_attachment["scope"] == web_session.session_id
        canonical_path = transcript_material_path(
            tmp_path,
            web_session.session_id,
            runtime_attachment["sha256"],
        )
        suffix_path = transcript_material_path(
            tmp_path,
            web_session.session_key.rsplit(":", 1)[-1],
            runtime_attachment["sha256"],
        )
        assert canonical_path.read_text(encoding="utf-8") == raw
        assert not suffix_path.exists()

    @pytest.mark.asyncio
    async def test_sessions_send_large_paste_defaults_to_web_guard(
        self,
        dispatcher,
        tmp_path,
    ):
        raw = "a" * LARGE_PASTE_CHARS
        placeholder = "Please process the attached pasted text."
        web_session = FakeSession(
            session_key="agent:main:webchat:untagged-large-paste",
            session_id="untagged-large-paste",
        )
        web_manager = FakeSessionManager([web_session])
        web_runner = _RecordingTurnRunner()
        web_ctx = make_ctx(
            session_manager=web_manager,
            turn_runner=web_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-untagged-large-paste",
            "sessions.send",
            {
                "key": web_session.session_key,
                "message": raw,
            },
            web_ctx,
        )
        web_task = get_agent_task_registry().get(web_session.session_key)
        if web_task is not None:
            await web_task

        assert res.ok is True
        assert web_runner.run_calls[0]["message"] == placeholder
        assert web_runner.run_calls[0]["semantic_message"] == placeholder
        runner_attachments = web_runner.run_calls[0]["attachments"]
        assert len(runner_attachments) == 1
        assert runner_attachments[0]["kind"] == "attachment_ref"
        assert runner_attachments[0]["source"] == "input_normalization"
        assert runner_attachments[0]["type"] == "text/plain"
        assert runner_attachments[0]["name"].startswith("webchat-paste-")
        assert "data" not in runner_attachments[0]

        persisted = json.loads(web_manager.created_messages[0][2])
        assert persisted["text"] == placeholder
        assert len(persisted["attachments"]) == 1
        assert persisted["attachments"][0]["sha256_ref"] == runner_attachments[0]["sha256"]
        assert persisted["attachments"][0]["name"].startswith("webchat-paste-")

        provenance = web_runner.run_calls[0]["input_provenance"]
        assert provenance["input_normalization"]["guard_action"] == ("generated_text_attachment")
        assert provenance["input_normalization"]["original_chars"] == len(raw)
        assert provenance["input_normalization"]["generated_attachment_count"] == 1
        assert provenance["input_normalization"]["material_estimated_tokens"] == (
            estimate_text_tokens(raw)
        )

    @pytest.mark.asyncio
    async def test_cli_large_message_is_not_auto_attachmentized(
        self,
        dispatcher,
    ):
        raw = "a" * LARGE_PASTE_CHARS
        cli_session = FakeSession(
            session_key="agent:main:cli:cli-large-paste",
            session_id="cli-large-paste",
        )
        cli_manager = FakeSessionManager([cli_session])
        cli_runner = _RecordingTurnRunner()
        cli_ctx = make_ctx(session_manager=cli_manager, turn_runner=cli_runner)

        res = await dispatcher.dispatch(
            "r-cli-large-paste",
            "sessions.send",
            {
                "key": cli_session.session_key,
                "message": raw,
                "_source": {"caller_kind": "cli", "channel_kind": "cli"},
            },
            cli_ctx,
        )
        cli_task = get_agent_task_registry().get(cli_session.session_key)
        if cli_task is not None:
            await cli_task

        assert res.ok is True
        assert cli_manager.created_messages[0][2] == raw
        assert cli_runner.run_calls[0]["message"] == raw
        assert cli_runner.run_calls[0]["semantic_message"] == raw
        assert cli_runner.run_calls[0]["attachments"] == []
        assert "input_normalization" not in cli_runner.run_calls[0]["input_provenance"]

    @pytest.mark.asyncio
    async def test_chat_send_large_web_paste_uses_sessions_guard(
        self,
        dispatcher,
        tmp_path,
    ):
        assert rpc_chat._handle_chat_send is not None
        raw = "a" * LARGE_PASTE_CHARS
        placeholder = "Please process the attached pasted text."
        attachment = {"type": "text/plain", "data": "bm90ZQ==", "name": "note.txt"}
        chat_session = FakeSession(
            session_key="agent:main:webchat:chat-large-paste",
            session_id="chat-large-paste",
        )
        chat_manager = FakeSessionManager([chat_session])
        chat_runner = _RecordingTurnRunner()
        chat_ctx = make_ctx(
            session_manager=chat_manager,
            turn_runner=chat_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-chat-large-paste",
            "chat.send",
            {
                "sessionKey": chat_session.session_key,
                "message": raw,
                "displayText": "",
                "attachments": [attachment],
            },
            chat_ctx,
        )
        chat_task = get_agent_task_registry().get(chat_session.session_key)
        if chat_task is not None:
            await chat_task

        assert res.ok is True
        assert chat_runner.run_calls[0]["message"] == placeholder
        assert chat_runner.run_calls[0]["semantic_message"] == placeholder
        assert len(chat_runner.run_calls[0]["attachments"]) == 2
        assert chat_runner.run_calls[0]["attachments"][0]["kind"] == "attachment_ref"
        assert "data" not in chat_runner.run_calls[0]["attachments"][0]
        assert chat_runner.run_calls[0]["attachments"][0]["name"].startswith("webchat-paste-")
        assert chat_runner.run_calls[0]["attachments"][1]["name"] == "note.txt"
        persisted = json.loads(chat_manager.created_messages[0][2])
        assert persisted["text"] == placeholder
        assert persisted["display_text"] == ""

    @pytest.mark.asyncio
    async def test_chat_send_client_normalized_paste_preserves_provenance(
        self,
        dispatcher,
        tmp_path,
    ):
        assert rpc_chat._handle_chat_send is not None
        raw = "a" * LARGE_PASTE_CHARS
        placeholder = "Please process the attached pasted text."
        attachment = {
            "type": "text/plain",
            "mime": "text/plain",
            "data": base64.b64encode(raw.encode("utf-8")).decode("ascii"),
            "name": "webchat-paste-20260531-000000.txt",
        }
        client_provenance = {
            "kind": "web_message",
            "source": "WebChat",
            "input_normalization": {
                "source": "input_normalization",
                "original_chars": len(raw),
                "material_estimated_tokens": estimate_text_tokens(raw),
                "marker_score": 0,
                "generated_attachment_count": 1,
                "guard_action": "generated_text_attachment",
            },
        }
        chat_session = FakeSession(
            session_key="agent:main:webchat:client-normalized-paste",
            session_id="client-normalized-paste",
        )
        chat_manager = FakeSessionManager([chat_session])
        chat_runner = _RecordingTurnRunner()
        chat_ctx = make_ctx(
            session_manager=chat_manager,
            turn_runner=chat_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-chat-client-normalized-paste",
            "chat.send",
            {
                "sessionKey": chat_session.session_key,
                "message": placeholder,
                "displayText": placeholder,
                "attachments": [attachment],
                "inputProvenance": client_provenance,
            },
            chat_ctx,
        )
        chat_task = get_agent_task_registry().get(chat_session.session_key)
        if chat_task is not None:
            await chat_task

        assert res.ok is True
        assert chat_runner.run_calls[0]["message"] == placeholder
        assert chat_runner.run_calls[0]["semantic_message"] == placeholder
        attachments = chat_runner.run_calls[0]["attachments"]
        assert len(attachments) == 1
        assert attachments[0]["kind"] == "attachment_ref"
        assert attachments[0]["source"] == "input_normalization"
        assert "data" not in attachments[0]
        assert attachments[0]["_provider_inline_policy"] == "preview_only"
        provenance = chat_runner.run_calls[0]["input_provenance"]
        assert provenance["kind"] == "web_message"
        assert provenance["source"] == "WebChat"
        assert provenance["input_normalization"]["guard_action"] == ("generated_text_attachment")
        assert provenance["input_normalization"]["original_chars"] == len(raw)
        assert provenance["input_normalization"]["material_estimated_tokens"] == (
            estimate_text_tokens(raw)
        )

    @pytest.mark.asyncio
    async def test_chat_send_client_normalized_paste_without_provenance_is_inferred(
        self,
        dispatcher,
        tmp_path,
    ):
        assert rpc_chat._handle_chat_send is not None
        raw = "界" * LARGE_PASTE_CHARS
        placeholder = "Please process the attached pasted text."
        attachment = {
            "type": "text/plain",
            "mime": "text/plain",
            "data": base64.b64encode(raw.encode("utf-8")).decode("ascii"),
            "name": "webchat-paste-20260531-000000.txt",
        }
        chat_session = FakeSession(
            session_key="agent:main:webchat:client-normalized-no-provenance",
            session_id="client-normalized-no-provenance",
        )
        chat_manager = FakeSessionManager([chat_session])
        chat_runner = _RecordingTurnRunner()
        chat_ctx = make_ctx(
            session_manager=chat_manager,
            turn_runner=chat_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-chat-client-normalized-no-provenance",
            "chat.send",
            {
                "sessionKey": chat_session.session_key,
                "message": placeholder,
                "displayText": placeholder,
                "attachments": [attachment],
            },
            chat_ctx,
        )
        chat_task = get_agent_task_registry().get(chat_session.session_key)
        if chat_task is not None:
            await chat_task

        assert res.ok is True
        assert chat_runner.run_calls[0]["message"] == placeholder
        assert chat_runner.run_calls[0]["semantic_message"] == placeholder
        attachments = chat_runner.run_calls[0]["attachments"]
        assert len(attachments) == 1
        assert attachments[0]["kind"] == "attachment_ref"
        assert attachments[0]["source"] == "input_normalization"
        assert "data" not in attachments[0]
        material_path = transcript_material_path(
            tmp_path,
            chat_session.session_id,
            attachments[0]["sha256"],
        )
        assert material_path.read_text(encoding="utf-8") == raw
        provenance = chat_runner.run_calls[0]["input_provenance"]
        assert provenance["input_normalization"]["guard_action"] == ("generated_text_attachment")
        assert provenance["input_normalization"]["original_chars"] == len(raw)
        assert provenance["input_normalization"]["material_estimated_tokens"] == (
            estimate_text_tokens(raw)
        )

    @pytest.mark.asyncio
    async def test_chat_send_client_normalized_paste_server_metadata_wins(
        self,
        dispatcher,
        tmp_path,
    ):
        assert rpc_chat._handle_chat_send is not None
        raw = "界" * LARGE_PASTE_CHARS
        placeholder = "Please process the attached pasted text."
        attachment = {
            "type": "text/plain",
            "mime": "text/plain",
            "data": base64.b64encode(raw.encode("utf-8")).decode("ascii"),
            "name": "webchat-paste-20260531-000000.txt",
        }
        client_provenance = {
            "kind": "web_message",
            "input_normalization": {
                "source": "input_normalization",
                "original_chars": 1,
                "material_estimated_tokens": 1,
                "marker_score": 0,
                "generated_attachment_count": 1,
                "guard_action": "generated_text_attachment",
            },
        }
        chat_session = FakeSession(
            session_key="agent:main:webchat:client-normalized-server-wins",
            session_id="client-normalized-server-wins",
        )
        chat_manager = FakeSessionManager([chat_session])
        chat_runner = _RecordingTurnRunner()
        chat_ctx = make_ctx(
            session_manager=chat_manager,
            turn_runner=chat_runner,
            config=_ctx_config_with_media_root(tmp_path),
        )

        res = await dispatcher.dispatch(
            "r-chat-client-normalized-server-wins",
            "chat.send",
            {
                "sessionKey": chat_session.session_key,
                "message": placeholder,
                "displayText": placeholder,
                "attachments": [attachment],
                "inputProvenance": client_provenance,
            },
            chat_ctx,
        )
        chat_task = get_agent_task_registry().get(chat_session.session_key)
        if chat_task is not None:
            await chat_task

        assert res.ok is True
        provenance = chat_runner.run_calls[0]["input_provenance"]
        assert provenance["kind"] == "web_message"
        assert provenance["input_normalization"]["original_chars"] == len(raw)
        assert provenance["input_normalization"]["material_estimated_tokens"] == (
            estimate_text_tokens(raw)
        )

    @pytest.mark.asyncio
    async def test_send_rejects_aggregate_attachment_cap_before_start_and_evict(
        self, dispatcher, ctx_with_sessions, session
    ):
        one_pdf = _exact_pdf(MAX_TOTAL_ATTACHMENT_BYTES // 3 + 1)
        assert len(one_pdf) < MAX_STAGED_PDF_BYTES
        entries = {
            f"u-pdf-{index}": (
                one_pdf,
                {
                    "mime": "application/pdf",
                    "name": f"{index}.pdf",
                    "sha256": "x",
                    "size": len(one_pdf),
                },
            )
            for index in range(3)
        }
        store = _FakeUploadStore(entries)
        set_upload_store(store)  # type: ignore[arg-type]
        try:
            res = await dispatcher.dispatch(
                "r1",
                "sessions.send",
                {
                    "key": session.session_key,
                    "message": "hi",
                    "attachments": [
                        {
                            "file_uuid": file_uuid,
                            "mime": "application/pdf",
                            "name": meta["name"],
                        }
                        for file_uuid, (_payload, meta) in entries.items()
                    ],
                },
                ctx_with_sessions,
            )
        finally:
            set_upload_store(None)

        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"
        assert ctx_with_sessions.session_manager.created_messages == []
        assert store.evicted == []
        assert set(store.entries) == set(entries)

    @pytest.mark.asyncio
    async def test_send_staged_upload_persists_and_runs_with_material_ref(
        self,
        dispatcher,
        tmp_path,
        session,
    ):
        payload = b"%PDF-1.4\nbody\n"
        sha = hashlib.sha256(payload).hexdigest()
        store = _FakeUploadStore(
            {
                "u-pdf": (
                    payload,
                    {
                        "mime": "application/pdf",
                        "name": "r.pdf",
                        "sha256": sha,
                        "size": len(payload),
                    },
                )
            }
        )
        manager = FakeSessionManager([session])
        runner = _RecordingTurnRunner()
        cfg = GatewayConfig()
        cfg.attachments.media_root = str(tmp_path)
        ctx = make_ctx(session_manager=manager, config=cfg, turn_runner=runner)
        set_upload_store(store)  # type: ignore[arg-type]
        try:
            res = await dispatcher.dispatch(
                "r1",
                "sessions.send",
                {
                    "key": session.session_key,
                    "message": "summarise",
                    "attachments": [
                        {"file_uuid": "u-pdf", "mime": "application/pdf", "name": "r.pdf"}
                    ],
                },
                ctx,
            )
            task = get_agent_task_registry().get(session.session_key)
            if task is not None:
                await task
        finally:
            set_upload_store(None)

        assert res.ok is True
        assert store.evicted == ["u-pdf"]
        persisted = json.loads(manager.created_messages[0][2])
        persisted_att = persisted["attachments"][0]
        assert persisted_att == {
            "sha256_ref": sha,
            "name": "r.pdf",
            "mime": "application/pdf",
            "size": len(payload),
        }
        runtime_att = runner.run_calls[0]["attachments"][0]
        assert runtime_att["kind"] == "attachment_ref"
        assert runtime_att["sha256"] == sha
        assert runtime_att["scope"] == session.session_id
        assert "data" not in runtime_att
        assert "file_uuid" not in runtime_att
        assert (tmp_path / "transcripts" / session.session_id / sha).read_bytes() == payload

    @pytest.mark.asyncio
    async def test_send_rejects_invalid_attachment_media_type(
        self, dispatcher, ctx_with_sessions, session
    ):
        # text/plain is in the allow-list. Use a MIME that is genuinely
        # outside the allow-list to keep this regression honest.
        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {
                "key": session.session_key,
                "message": "hi",
                "attachments": [{"type": "application/x-shellscript", "data": "QQ=="}],
            },
            ctx_with_sessions,
        )
        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"

    @pytest.mark.asyncio
    async def test_send_uses_agent_registry_model_when_session_model_missing(
        self, dispatcher, tmp_path
    ):
        session = FakeSession(session_key="agent:ops:abc123", agent_id="ops", model=None)
        manager = FakeSessionManager([session])
        agent_workspace = tmp_path / "ops-workspace"
        cfg = GatewayConfig(
            agents=[
                AgentEntryConfig(
                    id="ops",
                    model="agent/default",
                    workspace=str(agent_workspace),
                )
            ]
        )
        registry = AgentRegistry(cfg, persist_changes=False)
        runner = _RecordingTurnRunner()
        ctx = make_ctx(
            session_manager=manager,
            config=cfg,
            agent_registry=registry,
            turn_runner=runner,
        )

        res = await dispatcher.dispatch(
            "r1",
            "sessions.send",
            {"key": session.session_key, "message": "hello"},
            ctx,
        )
        task = get_agent_task_registry().get(session.session_key)
        if task is not None:
            await task

        assert res.ok is True
        assert runner.run_calls[0]["model"] == "agent/default"
        assert runner.run_calls[0]["tool_context"].workspace_dir == str(agent_workspace)


class TestSessionsAbort:
    @pytest.mark.asyncio
    async def test_abort_valid(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1", "sessions.abort", {"key": session.session_key}, ctx_with_sessions
        )
        assert res.ok is True

    @pytest.mark.asyncio
    async def test_abort_passes_cancel_source_to_runtime(self, dispatcher, session):
        class Runtime:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            async def cancel(
                self,
                session_key: str | None = None,
                source: str | None = None,
                reason: str | None = None,
            ) -> int:
                self.calls.append({"session_key": session_key, "source": source, "reason": reason})
                return 1

        runtime = Runtime()
        ctx = make_ctx(session_manager=FakeSessionManager([session]), task_runtime=runtime)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.abort",
            {"key": session.session_key, "source": "webui_escape"},
            ctx,
        )

        assert res.ok is True
        assert runtime.calls == [
            {
                "session_key": session.session_key,
                "source": "webui_escape",
                "reason": "user_abort",
            }
        ]

    @pytest.mark.asyncio
    async def test_abort_from_channel_records_channel_source(self, dispatcher, session):
        """``/abort`` typed in the chat records ``channel_abort``.

        ``channel_dispatch`` reads that source to skip the cancelled turn's
        own line, since "Turn aborted." already answered the chat. A stop
        from another surface keeps its own source (see
        ``test_abort_passes_cancel_source_to_runtime``), and cannot claim
        ``channel_abort`` through the ``source`` param.
        """

        class Runtime:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            async def cancel(
                self,
                session_key: str | None = None,
                source: str | None = None,
                reason: str | None = None,
            ) -> int:
                self.calls.append({"session_key": session_key, "source": source, "reason": reason})
                return 1

        runtime = Runtime()
        ctx = make_ctx(
            access=AccessContext(
                surface=ConnectionSurface.CHANNEL,
                admitted=True,
                credential_verified=True,
            ),
            session_manager=FakeSessionManager([session]),
            task_runtime=runtime,
        )
        res = await dispatcher.dispatch("r1", "sessions.abort", {"key": session.session_key}, ctx)
        assert res.ok is True
        assert runtime.calls[0]["source"] == "channel_abort"

        runtime.calls.clear()
        ctx = make_ctx(session_manager=FakeSessionManager([session]), task_runtime=runtime)
        res = await dispatcher.dispatch(
            "r1",
            "sessions.abort",
            {"key": session.session_key, "source": "channel_abort"},
            ctx,
        )
        assert res.ok is True
        assert runtime.calls[0]["source"] == "sessions_abort"

    def test_reset_cancel_source_follows_surface(self):
        channel_ctx = make_ctx(
            access=AccessContext(
                surface=ConnectionSurface.CHANNEL,
                admitted=True,
                credential_verified=True,
            )
        )
        assert rpc_sessions._reset_cancel_source(channel_ctx) == "channel_reset"
        assert rpc_sessions._reset_cancel_source(make_ctx()) == "sessions_reset"

    @pytest.mark.asyncio
    async def test_abort_no_manager(self, dispatcher, ctx_no_manager):
        res = await dispatcher.dispatch("r1", "sessions.abort", {"key": "any"}, ctx_no_manager)
        assert res.ok is True  # no-op

    @pytest.mark.asyncio
    async def test_abort_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.abort", {"key": "nonexistent"}, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"


class TestSessionsPatch:
    @pytest.mark.asyncio
    async def test_patch_valid(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.patch",
            {"key": session.session_key, "displayName": "New Name"},
            ctx_with_sessions,
        )
        assert res.ok is True
        assert res.payload["key"] == session.session_key
        assert "displayName" in res.payload["updated"]

    @pytest.mark.asyncio
    async def test_patch_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.patch",
            {"key": "nonexistent", "displayName": "x"},
            ctx_with_sessions,
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"


class TestSessionsReset:
    @pytest.mark.asyncio
    async def test_reset_valid(self, dispatcher, ctx_with_sessions, session):
        before = session.session_id
        res = await dispatcher.dispatch(
            "r1", "sessions.reset", {"key": session.session_key}, ctx_with_sessions
        )
        assert res.ok is True
        assert res.payload["session_id"] != before
        assert res.payload["previous_session_id"] == before

    @pytest.mark.asyncio
    async def test_reset_allowed_for_control_connection(self, dispatcher, session):
        ctx = make_ctx(
            session_manager=FakeSessionManager([session]),
        )

        res = await dispatcher.dispatch("r1", "sessions.reset", {"key": session.session_key}, ctx)

        assert res.ok is True
        assert ctx.session_manager.applied_intents == [(session.session_key, "reset_same_key")]

    @pytest.mark.asyncio
    async def test_reset_lets_recently_completed_runtime_task_settle(self, dispatcher, session):
        class RuntimeSettlesAfterDoneRace:
            def __init__(self) -> None:
                self.status = "running"
                self.wait_calls: list[str] = []
                self.cancel_calls = 0
                self.cancelled = False

            async def list(self, session_key: str | None = None):
                assert session_key == session.session_key
                return [SimpleNamespace(task_id="task-race", status=self.status)]

            async def wait(self, task_id: str):
                self.wait_calls.append(task_id)
                self.status = "succeeded"
                return SimpleNamespace(task_id=task_id, status=self.status)

            async def cancel(self, session_key: str | None = None):
                self.cancel_calls += 1
                assert session_key == session.session_key
                if self.status in {"queued", "running"}:
                    self.cancelled = True
                    self.status = "cancelled"
                    return 1
                return 0

        runtime = RuntimeSettlesAfterDoneRace()
        ctx = make_ctx(session_manager=FakeSessionManager([session]), task_runtime=runtime)

        res = await dispatcher.dispatch("r1", "sessions.reset", {"key": session.session_key}, ctx)

        assert res.ok is True
        assert runtime.wait_calls == ["task-race"]
        assert runtime.cancel_calls == 1
        assert runtime.cancelled is False

    @pytest.mark.asyncio
    async def test_reset_allows_covering_checkpoint_receipt(self, dispatcher, session):
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(id=1, content="message to preserve")]
        manager._storage.memory_durable_receipts.append(
            _checkpoint_receipt(session, turn_id="cmp-reset", entries=manager.transcript)
        )
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch("r1", "sessions.reset", {"key": session.session_key}, ctx)

        assert res.ok is True
        assert manager.applied_intents == [(session.session_key, "reset_same_key")]

    @pytest.mark.asyncio
    async def test_reset_checkpoint_gate_uses_session_lock(self, dispatcher, session):
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(id=1, content="message to preserve")]
        manager._storage.memory_durable_receipts.append(
            _checkpoint_receipt(session, turn_id="cmp-reset", entries=manager.transcript)
        )
        turn_runner = _RecordingTurnRunner()
        lock = turn_runner._get_session_lock(session.session_key)
        await lock.acquire()
        ctx = make_ctx(
            session_manager=manager,
            turn_runner=turn_runner,
        )
        reset_task = asyncio.create_task(
            dispatcher.dispatch(
                "r1",
                "sessions.reset",
                {"key": session.session_key},
                ctx,
            )
        )
        await asyncio.sleep(0)

        assert manager.applied_intents == []
        assert reset_task.done() is False

        lock.release()
        res = await reset_task

        assert res.ok is True
        assert manager.applied_intents == [(session.session_key, "reset_same_key")]

    @pytest.mark.asyncio
    async def test_reset_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.reset", {"key": "nonexistent"}, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"

    @pytest.mark.asyncio
    async def test_reset_archives_instead_of_failing(self, dispatcher, session):
        # Regression: previously a non-empty transcript with no covering
        # checkpoint raised flush_unavailable. Now it must succeed via the
        # non-destructive archive-then-rotate path (no transcript deleted).
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(id=1, content="message to preserve")]
        ctx = make_ctx(session_manager=manager)
        before = session.session_id

        res = await dispatcher.dispatch("r1", "sessions.reset", {"key": session.session_key}, ctx)

        assert res.ok is True
        assert res.payload["reset"] is True
        assert res.payload["reset_mode"] == "archive_only"
        assert res.payload["message_count"] == 1
        # Non-destructive: the destructive apply_intent rotation was NOT used.
        assert manager.applied_intents == []
        assert manager.archive_only_rotations == [session.session_key]
        # session_id rotated so the session reads empty going forward.
        assert res.payload["previous_session_id"] == before
        assert res.payload["session_id"] != before

    @pytest.mark.asyncio
    async def test_reset_forced_with_covering_checkpoint_does_the_plain_reset(
        self, dispatcher, session
    ):
        """Regression for #2509: a non-empty, checkpoint-covered transcript
        reset with force=True falls through past both the not-force and the
        not-checkpoint-safe branches to the plain apply_intent reset -- the
        exact spot a dead, unreachable duplicate of this same logic used to
        sit right after (a merge-conflict leftover). Pins that this path is
        still reachable and still returns the plain shape (no reset_mode)
        now that the duplicate is gone."""
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(id=1, content="message to preserve")]
        manager._storage.memory_durable_receipts.append(
            _checkpoint_receipt(session, turn_id="cmp-reset-forced", entries=manager.transcript)
        )
        ctx = make_ctx(session_manager=manager)
        before = session.session_id

        res = await dispatcher.dispatch(
            "r1", "sessions.reset", {"key": session.session_key, "force": True}, ctx
        )

        assert res.ok is True
        assert res.payload["reset"] is True
        assert res.payload["previous_session_id"] == before
        assert res.payload["session_id"] != before
        assert "reset_mode" not in res.payload
        assert manager.applied_intents == [(session.session_key, "reset_same_key")]


class TestSessionsDelete:
    @pytest.mark.asyncio
    async def test_delete_valid(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1", "sessions.delete", {"key": session.session_key}, ctx_with_sessions
        )
        assert res.ok is True

    @pytest.mark.asyncio
    async def test_delete_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.delete", {"key": "nonexistent"}, ctx_with_sessions
        )
        # Bulk-delete returns ok=True but populates errors list for missing keys
        assert res.ok is True
        assert res.payload["deleted"] == []
        assert len(res.payload["errors"]) == 1

    @pytest.mark.asyncio
    async def test_delete_cancels_tasks_and_evicts_runtime_state(
        self, dispatcher, session, monkeypatch
    ):
        """Deleting a session must not leave process-global state behind (#750)."""
        from agentos.engine.steps.agentos_router import _history_store
        from agentos.gateway.subagent_announce import _tracker
        from agentos.tools.builtin.sessions import _get_spawn_lock, _spawn_locks

        key = session.session_key
        _tracker.mark_closed(key, "task-1")
        _history_store.set(key, [{"turn_index": 0}])
        _get_spawn_lock(key)

        cancelled: list[str] = []

        class _Runtime:
            async def cancel(self, *, session_key: str, source: str = "", reason: str = "") -> int:
                cancelled.append(session_key)
                return 1

        ctx = make_ctx(session_manager=FakeSessionManager([session]), task_runtime=_Runtime())
        try:
            res = await dispatcher.dispatch("r1", "sessions.delete", {"key": key}, ctx)

            assert res.ok is True
            assert res.payload["deleted"] == [key]
            assert cancelled == [key]
            assert not _tracker.is_closed(key, "task-1")
            assert _history_store.get(key) is None
            assert key not in _spawn_locks
        finally:
            _tracker._closed.discard((key, "task-1"))
            _history_store.clear()
            _spawn_locks.pop(key, None)

    @pytest.mark.asyncio
    async def test_delete_drops_the_cached_epoch(self, dispatcher, session):
        """The sessions.delete RPC path (WebUI "Delete Chat") bypasses
        SessionManager.delete() and used to leave the epoch cache entry
        behind, so a session recreated under the same key inherited the
        dead session's epoch (#2447 addressed SessionManager.delete()
        itself; this is the sibling path that calls storage directly)."""
        key = session.session_key
        manager = FakeSessionManager([session])
        manager._epoch_cache[key] = 7
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch("r1", "sessions.delete", {"key": key}, ctx)

        assert res.ok is True
        assert res.payload["deleted"] == [key]
        assert manager._epoch_cache == {}

    @pytest.mark.asyncio
    async def test_delete_survives_a_task_runtime_that_cannot_cancel(self, dispatcher, session):
        """A failing cancel must not turn "Delete Chat" into an error (#750)."""

        class _BrokenRuntime:
            async def cancel(self, **_kwargs) -> int:
                raise RuntimeError("runtime is down")

        ctx = make_ctx(session_manager=FakeSessionManager([session]), task_runtime=_BrokenRuntime())

        res = await dispatcher.dispatch("r1", "sessions.delete", {"key": session.session_key}, ctx)

        assert res.ok is True
        assert res.payload["deleted"] == [session.session_key]
        assert res.payload["errors"] == []


class TestSessionsCompact:
    @pytest.mark.asyncio
    async def test_compact_valid_uses_summary_compaction(
        self, dispatcher, ctx_with_sessions, session
    ):
        res = await dispatcher.dispatch(
            "r1", "sessions.compact", {"key": session.session_key}, ctx_with_sessions
        )
        assert res.ok is True
        assert res.payload["mode"] == "summary"
        assert res.payload["compacted"] is True
        assert ctx_with_sessions.session_manager.compact_calls[0][:2] == (
            session.session_key,
            ctx_with_sessions.config.context_budget_tokens,
        )
        assert ctx_with_sessions.session_manager.truncate_calls == []

    @pytest.mark.asyncio
    async def test_compact_allowed_for_control_connection(self, dispatcher, session):
        ctx = make_ctx(
            session_manager=FakeSessionManager([session]),
        )

        res = await dispatcher.dispatch("r1", "sessions.compact", {"key": session.session_key}, ctx)

        assert res.ok is True
        assert ctx.session_manager.compact_calls

    @pytest.mark.asyncio
    async def test_compact_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.compact", {"key": "nonexistent"}, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"


class TestSessionsTruncate:
    @pytest.mark.asyncio
    async def test_truncate_valid_preserves_hard_truncate_semantics(
        self, dispatcher, ctx_with_sessions, session
    ):
        res = await dispatcher.dispatch(
            "r1", "sessions.truncate", {"key": session.session_key}, ctx_with_sessions
        )

        assert res.ok is True
        assert res.payload["mode"] == "truncate"
        assert ctx_with_sessions.session_manager.truncate_calls == [(session.session_key, 20)]
        assert ctx_with_sessions.session_manager.compact_calls == []

    @pytest.mark.asyncio
    async def test_truncate_refuses_without_covering_checkpoint(self, dispatcher, session):
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(content="message to preserve")]
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch(
            "r1", "sessions.truncate", {"key": session.session_key}, ctx
        )

        assert res.ok is False
        assert res.error.code == "flush_unavailable"
        assert manager.truncate_calls == []

    @pytest.mark.asyncio
    async def test_truncate_refuses_stale_checkpoint_for_later_removed_messages(
        self, dispatcher, session
    ):
        manager = FakeSessionManager([session])
        manager.transcript = [
            SimpleNamespace(id=1, content="checkpointed"),
            SimpleNamespace(id=2, content="not checkpointed"),
        ]
        manager._storage.memory_durable_receipts.append(
            _checkpoint_receipt(
                session,
                turn_id="cmp-truncate-old",
                entries=manager.transcript[:1],
            )
        )
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.truncate",
            {"key": session.session_key, "maxMessages": 0},
            ctx,
        )

        assert res.ok is False
        assert res.error.code == "flush_unavailable"
        assert manager.truncate_calls == []

    @pytest.mark.asyncio
    async def test_truncate_allows_covering_checkpoint_receipt(self, dispatcher, session):
        manager = FakeSessionManager([session])
        manager.transcript = [
            SimpleNamespace(id=1, content="message to remove"),
            SimpleNamespace(id=2, content="message to keep"),
        ]
        manager._storage.memory_durable_receipts.append(
            _checkpoint_receipt(
                session,
                turn_id="cmp-truncate",
                entries=manager.transcript[:1],
            )
        )
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.truncate",
            {"key": session.session_key, "maxMessages": 1},
            ctx,
        )

        assert res.ok is True
        assert manager.truncate_calls == [(session.session_key, 1)]

    @pytest.mark.asyncio
    async def test_truncate_refuses_orphaned_checkpoint_receipt(self, dispatcher, session):
        manager = FakeSessionManager([session])
        manager.transcript = [SimpleNamespace(content="message to preserve")]
        manager._storage.memory_durable_receipts.append(
            _checkpoint_receipt(
                session,
                turn_id="cmp-orphaned",
                entries=manager.transcript,
                status="receipt_orphaned",
            )
        )
        ctx = make_ctx(session_manager=manager)

        res = await dispatcher.dispatch(
            "r1", "sessions.truncate", {"key": session.session_key}, ctx
        )

        assert res.ok is False
        assert res.error.code == "flush_unavailable"
        assert manager.truncate_calls == []


class TestSessionsContextCompact:
    @pytest.mark.asyncio
    async def test_context_compact_summarizes_instead_of_truncating(
        self, dispatcher, ctx_with_sessions, session
    ):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.contextCompact",
            {"key": session.session_key, "contextWindowTokens": 1234},
            ctx_with_sessions,
        )

        assert res.ok is True
        assert res.payload["key"] == session.session_key
        assert res.payload["compacted"] is True
        assert res.payload["applied"] is True
        assert res.payload["durability"] == "durable"
        assert res.payload["user_visible"] is True
        assert res.payload["mode"] == "summary"
        assert res.payload["summary_len"] == len(ctx_with_sessions.session_manager.compact_summary)
        assert res.payload["context_window_tokens"] == 1234
        compact_call = ctx_with_sessions.session_manager.compact_calls[0]
        assert compact_call[:2] == (session.session_key, 1234)
        assert ctx_with_sessions.session_manager.truncate_calls == []
        assert res.payload["tokens_before"] == 1200
        assert res.payload["tokens_after"] == 400
        assert res.payload["remaining_budget_tokens"] == 834
        assert res.payload["removed_count"] == 1
        assert res.payload["kept_count"] == 0

    @pytest.mark.asyncio
    async def test_context_compact_emits_started_and_completed_events(
        self,
        dispatcher,
        ctx_with_sessions,
        session,
        monkeypatch: pytest.MonkeyPatch,
    ):
        events: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(
            rpc_sessions,
            "notify_compaction",
            lambda session_key, **payload: events.append((session_key, payload)),
        )

        res = await dispatcher.dispatch(
            "r1",
            "sessions.contextCompact",
            {"key": session.session_key, "contextWindowTokens": 1234},
            ctx_with_sessions,
        )

        assert res.ok is True
        assert [(key, payload["status"]) for key, payload in events] == [
            (session.session_key, "started"),
            (session.session_key, "observed"),
            (session.session_key, "observed"),
            (session.session_key, "completed"),
        ]
        assert all(payload["source"] == "manual" for _, payload in events)
        assert all(payload["phase"] == "manual" for _, payload in events)
        compaction_ids = {payload.get("compaction_id") for _, payload in events}
        assert len(compaction_ids) == 1
        assert None not in compaction_ids
        assert [payload["event"] for _, payload in events] == [
            "compaction.triggered",
            "compaction.chunk_summarized",
            "compaction.summary_verified",
            "compaction.persisted",
        ]

    @pytest.mark.asyncio
    async def test_context_compact_emits_started_while_slow_compaction_is_running(
        self,
        dispatcher,
        session,
        monkeypatch: pytest.MonkeyPatch,
    ):
        manager = SlowCompactionSessionManager([session])
        ctx = make_ctx(session_manager=manager)
        events: list[tuple[str, dict[str, Any]]] = []
        emitted = _capture_compaction_emits(monkeypatch)
        monkeypatch.setattr(
            rpc_sessions,
            "notify_compaction",
            lambda session_key, **payload: events.append((session_key, payload)),
        )

        task = asyncio.create_task(
            dispatcher.dispatch(
                "r1",
                "sessions.contextCompact",
                {"key": session.session_key, "contextWindowTokens": 1234},
                ctx,
            )
        )

        await asyncio.wait_for(manager.started.wait(), timeout=1.0)
        assert [payload["status"] for _, payload in events] == ["started"]
        assert [(key, event, payload["status"]) for key, event, payload in emitted] == [
            (session.session_key, "session.event.compaction", "started")
        ]
        assert task.done() is False

        manager.release.set()
        res = await asyncio.wait_for(task, timeout=1.0)

        assert res.ok is True
        assert [payload["status"] for _, payload in events] == [
            "started",
            "observed",
            "observed",
            "completed",
        ]
        assert [payload["status"] for _, _, payload in emitted] == [
            "started",
            "observed",
            "observed",
            "completed",
        ]

    @pytest.mark.asyncio
    async def test_context_compact_emits_cancelled_when_slow_compaction_is_cancelled(
        self,
        dispatcher,
        session,
        monkeypatch: pytest.MonkeyPatch,
    ):
        manager = SlowCompactionSessionManager([session])
        ctx = make_ctx(session_manager=manager)
        events: list[tuple[str, dict[str, Any]]] = []
        emitted = _capture_compaction_emits(monkeypatch)
        monkeypatch.setattr(
            rpc_sessions,
            "notify_compaction",
            lambda session_key, **payload: events.append((session_key, payload)),
        )

        task = asyncio.create_task(
            dispatcher.dispatch(
                "r1",
                "sessions.contextCompact",
                {"key": session.session_key, "contextWindowTokens": 1234},
                ctx,
            )
        )
        await asyncio.wait_for(manager.started.wait(), timeout=1.0)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert [payload["status"] for _, payload in events] == [
            "started",
            "cancelled",
        ]
        assert [payload["status"] for _, _, payload in emitted] == [
            "started",
            "cancelled",
        ]
        assert manager.compact_calls == []

    @pytest.mark.asyncio
    async def test_context_compact_emits_skipped_when_nothing_removed(
        self,
        dispatcher,
        session,
        monkeypatch: pytest.MonkeyPatch,
    ):
        manager = FakeSessionManager([session])
        manager.compact_summary = ""
        ctx = make_ctx(session_manager=manager)
        events: list[tuple[str, dict[str, Any]]] = []
        emitted = _capture_compaction_emits(monkeypatch)
        monkeypatch.setattr(
            rpc_sessions,
            "notify_compaction",
            lambda session_key, **payload: events.append((session_key, payload)),
        )

        res = await dispatcher.dispatch(
            "r1", "sessions.contextCompact", {"key": session.session_key}, ctx
        )

        assert res.ok is True
        assert res.payload["compacted"] is False
        assert res.payload["applied"] is False
        assert res.payload["durability"] == "none"
        assert res.payload["skip_reason"] == "empty_summary"
        assert res.payload["user_visible"] is True
        assert [payload["status"] for _, payload in events] == ["started", "skipped"]
        assert events[-1][1]["applied"] is False
        assert events[-1][1]["durability"] == "none"
        assert events[-1][1]["skip_reason"] == "empty_summary"
        assert [payload["status"] for _, _, payload in emitted] == [
            "started",
            "skipped",
        ]

    @pytest.mark.asyncio
    async def test_context_compact_emits_failed_when_compaction_raises(
        self,
        dispatcher,
        session,
        monkeypatch: pytest.MonkeyPatch,
    ):
        manager = FakeSessionManager([session])

        async def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("compact boom")

        manager.compact_with_result = _boom  # type: ignore[method-assign]
        ctx = make_ctx(session_manager=manager)
        events: list[tuple[str, dict[str, Any]]] = []
        emitted = _capture_compaction_emits(monkeypatch)
        monkeypatch.setattr(
            rpc_sessions,
            "notify_compaction",
            lambda session_key, **payload: events.append((session_key, payload)),
        )

        res = await dispatcher.dispatch(
            "r1", "sessions.contextCompact", {"key": session.session_key}, ctx
        )

        assert res.ok is False
        assert [payload["status"] for _, payload in events] == ["started", "failed"]
        assert [payload["status"] for _, _, payload in emitted] == [
            "started",
            "failed",
        ]
        assert "compact boom" in events[-1][1]["message"]

    @pytest.mark.asyncio
    async def test_context_compact_passes_custom_instructions(
        self, dispatcher, ctx_with_sessions, session
    ):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.contextCompact",
            {
                "key": session.session_key,
                "contextWindowTokens": 1234,
                "instructions": "Preserve architecture decisions.",
            },
            ctx_with_sessions,
        )

        assert res.ok is True
        assert ctx_with_sessions.session_manager.compact_instructions == [
            "Preserve architecture decisions."
        ]

    @pytest.mark.asyncio
    async def test_context_compact_allowed_for_control_connection(self, dispatcher, session):
        ctx = make_ctx(
            session_manager=FakeSessionManager([session]),
        )

        res = await dispatcher.dispatch(
            "r1", "sessions.contextCompact", {"key": session.session_key}, ctx
        )

        assert res.ok is True
        assert ctx.session_manager.compact_calls[0][:2] == (
            session.session_key,
            ctx.config.context_budget_tokens,
        )

    @pytest.mark.asyncio
    async def test_context_compact_passes_provider_config(self, dispatcher):
        session = FakeSession(session_key="agent:main:abc123", model="session/model")
        manager = FakeSessionManager([session])
        selector = _FakeProviderSelector()
        ctx = make_ctx(
            session_manager=manager,
            provider_selector=selector,
        )

        res = await dispatcher.dispatch(
            "r1",
            "sessions.contextCompact",
            {"key": session.session_key, "contextWindowTokens": 1234},
            ctx,
        )

        assert res.ok is True
        assert "flush_receipt" not in res.payload
        assert res.payload["summary_source"] == "fallback"
        config = manager.compact_calls[0][2]
        assert isinstance(config, CompactionConfig)
        assert config.api_key == "provider-key"
        assert config.model == "session/model"
        assert config.base_url == "https://openrouter.ai/api/v1"

    @pytest.mark.asyncio
    async def test_context_compact_uses_model_override_on_clone_only(self, dispatcher):
        session = FakeSession(
            session_key="agent:main:abc123",
            model="session/model",
            model_override="routed/model",
        )
        manager = FakeSessionManager([session])
        selector = _FakeProviderSelector()
        ctx = make_ctx(session_manager=manager, provider_selector=selector)

        res = await dispatcher.dispatch(
            "r1",
            "sessions.contextCompact",
            {"key": session.session_key, "contextWindowTokens": 1234},
            ctx,
        )

        assert res.ok is True
        config = manager.compact_calls[0][2]
        assert isinstance(config, CompactionConfig)
        assert config.model == "routed/model"
        assert selector.override_calls == []
        assert selector.clone_instance.override_calls == ["routed/model"]

    @pytest.mark.asyncio
    async def test_context_compact_legacy_manager_reports_unknown_source(self, dispatcher):
        session = FakeSession(session_key="agent:main:abc123")
        manager = _LegacyCompactManager(session)
        ctx = make_ctx(session_manager=manager, provider_selector=_FakeProviderSelector())

        res = await dispatcher.dispatch(
            "r1",
            "sessions.contextCompact",
            {"key": session.session_key, "contextWindowTokens": 1234},
            ctx,
        )

        assert res.ok is True
        assert res.payload["summary_source"] == "unknown"
        assert manager.compact_calls == [(session.session_key, 1234)]

    @pytest.mark.asyncio
    async def test_context_compact_missing_ephemeral_webchat_session_skips(
        self,
        dispatcher,
        ctx_with_sessions,
        monkeypatch: pytest.MonkeyPatch,
    ):
        events: list[tuple[str, dict[str, Any]]] = []
        emitted = _capture_compaction_emits(monkeypatch)
        monkeypatch.setattr(
            rpc_sessions,
            "notify_compaction",
            lambda session_key, **payload: events.append((session_key, payload)),
        )

        key = "agent:main:webchat:58x01oc0"
        res = await dispatcher.dispatch(
            "r1", "sessions.contextCompact", {"key": key}, ctx_with_sessions
        )

        assert res.ok is True
        assert res.payload["key"] == key
        assert res.payload["compacted"] is False
        assert res.payload["status"] == "skipped"
        assert res.payload["reason"] == "empty_ephemeral_webchat_session"
        assert ctx_with_sessions.session_manager.compact_calls == []
        assert [(event_key, payload["status"]) for event_key, payload in events] == [
            (key, "started"),
            (key, "skipped"),
        ]
        assert [(event_key, payload["status"]) for event_key, _, payload in emitted] == [
            (key, "started"),
            (key, "skipped"),
        ]

    @pytest.mark.asyncio
    async def test_context_compact_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.contextCompact", {"key": "nonexistent"}, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"


class TestSessionsSubscribe:
    @pytest.mark.asyncio
    async def test_subscribe(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch("r1", "sessions.subscribe", None, ctx_with_sessions)
        assert res.ok is True

    @pytest.mark.asyncio
    async def test_unsubscribe(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch("r1", "sessions.unsubscribe", None, ctx_with_sessions)
        assert res.ok is True


class TestSessionsMessagesSubscribe:
    @pytest.mark.asyncio
    async def test_messages_subscribe(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.messages.subscribe",
            {"key": session.session_key},
            ctx_with_sessions,
        )
        assert res.ok is True
        assert res.payload["subscribed"] is False
        assert res.payload["key"] == session.session_key
        assert isinstance(res.payload["current_stream_seq"], int)
        assert res.payload["replay_complete"] is True
        assert res.payload["replayed_count"] == 0

    @pytest.mark.asyncio
    async def test_messages_subscribe_replays_buffered_events_after_cursor(self, dispatcher):
        key = "agent:main:replay-test"
        stream_registry = get_session_streams()
        first = stream_registry.record(key, "session.event.text_delta", {"text": "old"})
        second = stream_registry.record(key, "session.event.done", {"reason": "stop"})

        conn_id = "replay-test-conn"
        conn = _ReplayConn(conn_id)
        registry = get_registry()
        registry.register(conn)
        try:
            ctx = make_ctx(
                session_manager=FakeSessionManager([FakeSession(session_key=key)]),
                conn_id=conn_id,
                subscription_manager=SubscriptionManager(),
            )

            res = await dispatcher.dispatch(
                "r1",
                "sessions.messages.subscribe",
                {"key": key, "since_stream_seq": first["stream_seq"]},
                ctx,
            )
        finally:
            registry.unregister(conn_id)

        assert res.ok is True
        assert res.payload["subscribed"] is True
        assert res.payload["current_stream_seq"] == second["stream_seq"]
        assert res.payload["replay_complete"] is True
        assert res.payload["replayed_count"] == 1
        assert conn.events == [("session.event.done", second, {"replayed": True})]

    @pytest.mark.asyncio
    async def test_messages_subscribe_replays_task_group_events(self, dispatcher):
        key = "agent:main:task-group-replay-test"
        stream_registry = get_session_streams()
        waiting = stream_registry.record(
            key,
            "session.event.task_group.waiting",
            {"group_id": "group-1", "parent_task_id": "task-parent", "status": "waiting"},
        )
        done = stream_registry.record(
            key,
            "session.event.task_group.done",
            {
                "group_id": "group-1",
                "parent_task_id": "task-parent",
                "status": "done",
                "delivery_status": "sent",
            },
        )

        conn_id = "task-group-replay-test-conn"
        conn = _ReplayConn(conn_id)
        registry = get_registry()
        registry.register(conn)
        try:
            ctx = make_ctx(
                session_manager=FakeSessionManager([FakeSession(session_key=key)]),
                conn_id=conn_id,
                subscription_manager=SubscriptionManager(),
            )

            res = await dispatcher.dispatch(
                "r1",
                "sessions.messages.subscribe",
                {"key": key, "since_stream_seq": waiting["stream_seq"]},
                ctx,
            )
        finally:
            registry.unregister(conn_id)

        assert res.ok is True
        assert res.payload["replayed_count"] == 1
        assert conn.events == [("session.event.task_group.done", done, {"replayed": True})]

    @pytest.mark.asyncio
    async def test_messages_subscribe_reports_persisted_task_state_and_replay_gap(self, dispatcher):
        key = "agent:main:webchat:restarted"
        session = FakeSession(session_key=key)
        manager = FakeSessionManager([session])
        manager._storage._agent_tasks[key] = [
            SimpleNamespace(
                task_id="task-abandoned",
                status="abandoned",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=100,
                started_at=110,
                finished_at=120,
                terminal_reason="process_restart",
            )
        ]
        ctx = make_ctx(session_manager=manager, subscription_manager=SubscriptionManager())

        res = await dispatcher.dispatch(
            "r1",
            "sessions.messages.subscribe",
            {"key": key, "since_stream_seq": 7},
            ctx,
        )

        assert res.ok is True
        assert res.payload["replay_complete"] is False
        assert res.payload["replay_gap_reason"] == "stream_buffer_reset"
        assert res.payload["last_task"]["task_id"] == "task-abandoned"
        assert res.payload["run_status"] == "interrupted"

    @pytest.mark.asyncio
    async def test_messages_subscribe_reports_a_blocked_task_with_the_hooks_reason(
        self, dispatcher
    ):
        key = "agent:main:webchat:vetoed"
        reason = "The daily spend limit is reached."
        manager = FakeSessionManager([FakeSession(session_key=key)])
        manager._storage._agent_tasks[key] = [
            SimpleNamespace(
                task_id="task-blocked",
                status="blocked",
                queue_mode="followup",
                run_kind="web_turn",
                source_kind="webui",
                created_at=100,
                started_at=110,
                finished_at=120,
                terminal_reason="request_vetoed",
                error_class="request_vetoed",
                error_message=reason,
            )
        ]
        ctx = make_ctx(session_manager=manager, subscription_manager=SubscriptionManager())

        res = await dispatcher.dispatch("r1", "sessions.messages.subscribe", {"key": key}, ctx)

        assert res.ok is True
        assert res.payload["run_status"] == "blocked"
        assert res.payload["active_task"] is None
        assert res.payload["last_task"]["status"] == "blocked"
        assert res.payload["last_task"]["terminal_message"] == reason

    @pytest.mark.asyncio
    async def test_messages_subscribe_missing_key(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.messages.subscribe", None, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"

    @pytest.mark.asyncio
    async def test_messages_unsubscribe(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.messages.unsubscribe",
            {"key": session.session_key},
            ctx_with_sessions,
        )
        assert res.ok is True


class TestSessionsPreview:
    @pytest.mark.asyncio
    async def test_preview_all(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch("r1", "sessions.preview", None, ctx_with_sessions)
        assert res.ok is True
        assert "ts" in res.payload
        assert "previews" in res.payload
        assert len(res.payload["previews"]) == 1

    @pytest.mark.asyncio
    async def test_preview_by_keys(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.preview",
            {"keys": [session.session_key]},
            ctx_with_sessions,
        )
        assert res.ok is True
        assert len(res.payload["previews"]) == 1

    @pytest.mark.asyncio
    async def test_preview_no_manager(self, dispatcher, ctx_no_manager):
        res = await dispatcher.dispatch("r1", "sessions.preview", None, ctx_no_manager)
        assert res.ok is True
        assert res.payload["previews"] == []


class TestSessionsResolve:
    @pytest.mark.asyncio
    async def test_resolve_valid(self, dispatcher, ctx_with_sessions, session):
        res = await dispatcher.dispatch(
            "r1",
            "sessions.resolve",
            {"key": session.session_key},
            ctx_with_sessions,
        )
        assert res.ok is True
        assert res.payload["session_key"] == session.session_key

    @pytest.mark.asyncio
    async def test_resolve_by_session_id(self, dispatcher):
        session = FakeSession(session_key="agent:default:abc123", session_id="abc123")
        ctx = make_ctx(session_manager=FakeSessionManager([session]))

        res = await dispatcher.dispatch(
            "r1",
            "sessions.resolve",
            {"key": "abc123"},
            ctx,
        )

        assert res.ok is True
        assert res.payload["session_key"] == "agent:default:abc123"

    @pytest.mark.asyncio
    async def test_resolve_by_unique_short_prefix(self, dispatcher):
        session = FakeSession(session_key="agent:default:abc123", session_id="abc123")
        other = FakeSession(session_key="agent:default:def456", session_id="def456")
        ctx = make_ctx(session_manager=FakeSessionManager([session, other]))

        res = await dispatcher.dispatch(
            "r1",
            "sessions.resolve",
            {"key": "abc"},
            ctx,
        )

        assert res.ok is True
        assert res.payload["session_key"] == "agent:default:abc123"

    @pytest.mark.asyncio
    async def test_resolve_rejects_ambiguous_prefix(self, dispatcher):
        one = FakeSession(session_key="agent:default:abc123", session_id="abc123")
        two = FakeSession(session_key="agent:bench:abc999", session_id="abc999")
        ctx = make_ctx(session_manager=FakeSessionManager([one, two]))

        res = await dispatcher.dispatch(
            "r1",
            "sessions.resolve",
            {"key": "abc"},
            ctx,
        )

        assert res.ok is False
        assert res.error.code == "INVALID_REQUEST"
        assert "Ambiguous session id" in res.error.message

    @pytest.mark.asyncio
    async def test_resolve_not_found(self, dispatcher, ctx_with_sessions):
        res = await dispatcher.dispatch(
            "r1", "sessions.resolve", {"key": "nonexistent"}, ctx_with_sessions
        )
        assert res.ok is False
        assert res.error.code == "NOT_FOUND"

    @pytest.mark.asyncio
    async def test_connection_enforcement(self, dispatcher, session):
        """sessions.create requires an admitted Control connection."""
        ctx = make_ctx(
            access=AccessContext(
                surface=ConnectionSurface.CONTROL,
                admitted=False,
                credential_verified=False,
            ),
            session_manager=FakeSessionManager([session]),
        )
        res = await dispatcher.dispatch("r1", "sessions.create", {"agentId": "test"}, ctx)
        assert res.ok is False
        assert res.error.code == "UNAUTHORIZED"
