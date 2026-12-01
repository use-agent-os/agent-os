"""The owner's team flow, through the real task runtime: two known gaps.

Found by an end-to-end smoke of the owner flow (your own DM sets up a team, the
coordinator fans out, a warned command asks in the DM). Each test drives the real
``TaskRuntime`` and session store; only the model's part is scripted. Both are
``xfail(strict=True)`` until fixed: a fix turns them into passing tests.

* A nested coordinator (a subagent that starts subagents of its own and yields)
  is never woken when they finish: its own turn ending finishes its session, and
  ``SessionManager.finish`` evicts the in-memory "group closed" mark that the
  children's announce checks.
* In your own DM the approval prompt is only sent once the turn has ended, but
  the engine's tool batch waits for the approval inside the turn: no prompt is
  sent until the wait times out.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.channels.manager import ChannelManager
from agentos.channels.telegram import TelegramChannel, TelegramChannelConfig
from agentos.engine.approval_port import default_approval_waiter, wait_for_pending_approval
from agentos.engine.tool_batch import ToolBatchExecutor
from agentos.engine.tool_projection import _pending_approval_payload
from agentos.engine.types import ToolResultEvent
from agentos.gateway import subagent_announce
from agentos.gateway.approval_queue import reset_approval_queue
from agentos.gateway.channel_dispatch import run_channel_dispatch
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import RouteEnvelope, SourceKind, tool_context_from_envelope
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.gateway.subagent_announce import announce_subagent_completion
from agentos.gateway.subagent_wakes import SubagentWakeOutbox, set_wake_outbox
from agentos.gateway.task_runtime import TaskRuntime
from agentos.sandbox.integration import reset_runtime
from agentos.sandbox.intent_cache import reset_intent_cache
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tool_boundary import ToolCall
from agentos.tools import get_default_registry
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.builtin import shell, shell_policy
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.types import current_tool_context

OWNER = 42
DM_SESSION = "agent:main:webchat:owner-flow"


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


async def _until(predicate: Callable[[], bool], what: str, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.01)


# --------------------------------------------------- A: nested coordinator wake


class _Team:
    """Your session asks a coordinator; the coordinator hands off to a specialist and yields."""

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.turns: list[tuple[str, str]] = []
        self.coordinator: dict[str, Any] = {}
        self.specialist: dict[str, Any] = {}
        self.specialist_may_finish = asyncio.Event()

    def turns_on(self, session_key: str) -> list[str]:
        return [message for key, message in self.turns if key == session_key]

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(run.envelope)
        ctx.task_id = run.task_id
        token = current_tool_context.set(ctx)
        try:
            self.turns.append((run.session_key, run.message))
            if run.session_key == DM_SESSION:
                if not self.coordinator:
                    self.coordinator = json.loads(
                        await sessions_tool.sessions_spawn(task="plan the launch with the team")
                    )
                reply = "Asked the coordinator."
            elif run.session_key == self.coordinator.get("session_key"):
                if not self.specialist:
                    self.specialist = json.loads(
                        await sessions_tool.sessions_spawn(task="write the launch post")
                    )
                    await sessions_tool.sessions_yield()
                    reply = "Handed the post to the writer."
                else:
                    reply = "SUMMARY: the writer delivered."  # the wake turn
            else:
                await self.specialist_may_finish.wait()
                reply = "SPEC-DONE: launch post"
            await self.manager.append_message(run.session_key, role="assistant", content=reply)
        finally:
            current_tool_context.reset(token)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Bug A: a nested coordinator is never woken. Its own turn ends after sessions_yield, "
        "the announce to its parent calls SessionManager.finish on it, which evicts the "
        "in-memory closed-group mark (session/runtime_state.py -> _tracker.evict); the "
        "children's announce then fails the _group_closed gate (subagent_announce.py:224-228) "
        "and the outbox row stays 'awaiting'."
    ),
)
async def test_a_nested_coordinator_is_woken_when_its_specialists_finish(
    storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    team = _Team(manager)
    set_wake_outbox(SubagentWakeOutbox(storage))
    subagent_announce.set_background_completion_manager(None)
    runtime: TaskRuntime

    async def _announce(event: Any) -> None:
        await announce_subagent_completion(event, session_manager=manager, task_runtime=runtime)

    runtime = TaskRuntime(
        storage=storage,
        turn_handler=team,
        terminal_listener=_announce,
        max_concurrency=4,
        running_heartbeat_interval_s=None,
    )
    monkeypatch.setattr(sessions_tool, "_session_manager", manager)
    monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    await manager.get_or_create(DM_SESSION)
    try:
        handle = await runtime.enqueue(
            RouteEnvelope(
                source_kind=SourceKind.SYSTEM,
                source_name="test",
                agent_id="main",
                session_key=DM_SESSION,
            ),
            "ask the coordinator to plan the launch",
            run_kind="default",
        )
        await runtime.wait(handle.task_id, timeout=5)
        await _until(lambda: bool(team.specialist), "the coordinator to hand off")
        coordinator = team.coordinator["session_key"]
        coordinator_tasks = await runtime.list(session_key=coordinator)
        # The coordinator's yielding turn is over before its specialist finishes.
        await runtime.wait(coordinator_tasks[0].task_id, timeout=5)

        team.specialist_may_finish.set()
        await _until(lambda: len(team.turns_on(team.specialist["session_key"])) == 1, "specialist")
        specialist_tasks = await runtime.list(session_key=team.specialist["session_key"])
        await runtime.wait(specialist_tasks[0].task_id, timeout=5)

        await _until(lambda: len(team.turns_on(coordinator)) == 2, "the coordinator's wake turn")
    finally:
        await runtime.shutdown()
        set_wake_outbox(None)


# ------------------------------------------- B: your DM's prompt, real tool batch


@pytest.fixture
def _exec_env(monkeypatch: pytest.MonkeyPatch):
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: True)
    warn_rm = shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"])
    monkeypatch.setattr(shell_policy, "_policy", warn_rm)
    elevate = shell._elevate_current_call.set(False)
    entries = [SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=["42"])]
    config = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )
    yield
    shell._elevate_current_call.reset(elevate)
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()


class _Telegram(TelegramChannel):
    """The real adapter; its Bot API calls are recorded."""

    def __init__(self) -> None:
        super().__init__(TelegramChannelConfig(name="tg", token="123:dummy"))
        self.STREAM_UPDATE_STRATEGY = "final_only"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._next_id = 100

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, reason="dm_admitted", admission=None)

    async def _api(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, dict(payload or {})))
        self._next_id += 1
        return {"message_id": self._next_id, "chat": {"id": (payload or {}).get("chat_id")}}

    def buttons(self) -> list[dict[str, Any]]:
        return [p for name, p in self.calls if name == "sendMessage" and p.get("reply_markup")]


class _EngineTurn:
    """The agent loop's tool step: the engine's own ``ToolBatchExecutor`` runs the call.

    Like ``Agent`` it hands every event to the turn's stream sink and, on a pending
    approval, waits for it inside the turn and retries with the approval id.
    """

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.waiting = asyncio.Event()
        self.results: list[str] = []

    async def __call__(self, run: Any) -> None:
        ctx = tool_context_from_envelope(
            run.envelope,
            owner_dm_mode="on",
            default_elevated="bypass",
            workspace_dir=str(self.workspace),
        )
        ctx.task_id = run.task_id
        handler = build_tool_handler(get_default_registry(), ctx)
        loop = asyncio.get_running_loop()

        async def _project(result: Any, **_: Any) -> Any:
            return result

        async def _wait(payload: dict[str, Any], *, timeout: float) -> None:
            self.waiting.set()
            await wait_for_pending_approval(default_approval_waiter(), payload, timeout=timeout)

        batch = ToolBatchExecutor(
            execute=handler,
            project=_project,
            timeout_for=lambda _call: 30.0,
            spec_for=lambda _name: None,
            deadline=loop.time() + 30.0,
            iteration_timeout=30.0,
            session_key=run.session_key,
            approval_wait_timeout=3.0,
            pending_approval=_pending_approval_payload,
            wait_for_approval=_wait,
            clock=loop.time,
        )
        call = ToolCall(
            tool_use_id="call-0", tool_name="exec_command", arguments={"command": "rm target.txt"}
        )
        async for event in batch.run([call]):
            if isinstance(event, ToolResultEvent):
                self.results.append(event.result)
            if run.stream_event_sink is not None:
                await run.stream_event_sink(event)


def _press(prompt: dict[str, Any]) -> dict[str, Any]:
    callback = next(
        b["callback_data"]
        for b in prompt["reply_markup"]["inline_keyboard"][0]
        if b["callback_data"].startswith("approve:")
    )
    return {
        "id": "cb-1",
        "data": callback,
        "from": {"id": OWNER, "is_bot": False},
        "message": {
            "message_id": 555,
            "chat": {"id": OWNER, "type": "private"},
            "text": html.unescape(re.sub(r"<[^>]+>", "", prompt["text"])),
        },
    }


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Bug B: _RuntimeApprovalPrompts (gateway/channel_dispatch.py) only sends the DM's "
        "approval prompt from deliver(), after the runtime turn ends, but the engine's "
        "ToolBatchExecutor waits for the approval inside the turn (engine/tool_batch.py "
        "_approve_then_retry): no prompt until the wait times out, then the approval is gone."
    ),
)
@pytest.mark.usefixtures("_exec_env")
async def test_your_dm_gets_the_prompt_while_the_engine_waits_for_it(
    storage: SessionStorage, tmp_path: Path
) -> None:
    manager = SessionManager(storage, inject_time_prefix=False)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "target.txt").write_text("x")
    turn = _EngineTurn(workspace)
    runtime = TaskRuntime(
        storage=storage, turn_handler=turn, max_concurrency=1, running_heartbeat_interval_s=None
    )
    channel = _Telegram()
    loop = asyncio.create_task(
        run_channel_dispatch(
            channel,
            turn_runner=None,
            session_manager=manager,
            session_key_builder=lambda m: ChannelManager._build_session_key("tg", m),
            session_prefix="tg",
            task_runtime=runtime,
            config=SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode="on")),
        )
    )
    try:
        update = {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "chat": {"id": OWNER, "type": "private"},
                "from": {"id": OWNER, "is_bot": False, "first_name": "Owner"},
                "text": "delete target.txt",
            },
        }
        channel.enqueue(channel.parse_incoming(update))
        await _until(turn.waiting.is_set, "the engine to wait for the approval")
        # The turn is still waiting: the prompt must already be in the chat.
        await _until(lambda: bool(channel.buttons()), "the approval prompt", timeout=2.0)

        await channel._handle_telegram_callback(_press(channel.buttons()[0]))
        await _until(lambda: not (workspace / "target.txt").exists(), "the command to run")
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        await runtime.shutdown()
