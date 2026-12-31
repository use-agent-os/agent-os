"""A turn sent to a subagent session runs on its spawn route, busy or idle.

While a subagent session has work queued or running, ``TaskRuntime._send``
builds a sent turn from the route cached at spawn: a subagent turn, at its
chain's elevation, under the subagent tool policy. The cache is dropped once
that work ends, and a later message (the parent's follow-up, a peer's) used to
run on a bare ``SYSTEM`` route: an ``AGENT`` turn with no elevation, a strict
workspace and none of the subagent deny list. The same message gave a different
turn depending on whether the child had finished yet.

The runtime now rebuilds the spawn route from the task ledger for an idle
subagent session. These tests run a real ``TaskRuntime`` on a real ledger with
a recording turn handler and compare the context each turn would get.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from agentos import run_kinds
from agentos.gateway.openai_compat import API_TURN_AUTHORITY
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.attempts import ATTEMPT_METADATA_KEY
from agentos.session.storage import SessionStorage
from agentos.tools.authority import (
    api_restricted,
    approval_reaches_owner,
    authority_from_context,
    rooted_subagent,
)
from agentos.tools.types import (
    SUBAGENT_TOOL_DENY,
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
)

PARENT = "agent:main:webchat:abc123"
CHILD = "agent:design:subagent:feedc0de"
WORKSPACE = "/tmp/agentos-test-workspace-design"
_HOLD = "hold"


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


class _Runtime:
    """A real ``TaskRuntime`` that records each turn's envelope and run kind."""

    def __init__(self, storage: SessionStorage) -> None:
        self.seen: list[tuple[RouteEnvelope, str]] = []
        self.gate = asyncio.Event()
        self.gate.set()
        self.runtime = TaskRuntime(
            storage=storage, turn_handler=self._handler, running_heartbeat_interval_s=None
        )

    async def _handler(self, run: Any) -> None:
        if run.message == _HOLD:
            await self.gate.wait()
        self.seen.append((run.envelope, run.run_kind))

    async def spawn(self, ceiling: ToolAuthority | None, *, hold: bool = False) -> str:
        route = build_subagent_route_envelope(
            session_key=CHILD,
            parent_session_key=PARENT,
            agent_id="design",
            parent_task_id="parent-task",
            spawn_depth=1,
            authority=ceiling,
            attempt_id="attempt-1",
        )
        if hold:
            self.gate.clear()
        handle = await self.runtime.enqueue(
            route, _HOLD if hold else "do the work", run_kind=run_kinds.SUBAGENT
        )
        if not hold:
            await self.runtime.wait(handle.task_id, timeout=5.0)
        return handle.task_id

    async def follow_up(self, sender: ToolAuthority) -> tuple[RouteEnvelope, str]:
        handle = await self.runtime.send(
            CHILD,
            "one more thing",
            provenance={"kind": "inter_session"},
            authority=sender,
        )
        self.gate.set()
        await self.runtime.wait(handle.task_id, timeout=5.0)
        return self.seen[-1]


def _console_ceiling() -> ToolAuthority:
    """The ceiling a console turn in permission mode ``bypass`` hands its children."""
    envelope = RouteEnvelope(
        source_kind=SourceKind.WEB,
        source_name="webchat",
        agent_id="main",
        session_key=PARENT,
        interaction_mode=InteractionMode.INTERACTIVE,
        metadata={"elevated": "bypass"},
    )
    ctx = tool_context_from_envelope(envelope, default_elevated="bypass")
    ceiling = authority_from_context(ctx)
    assert ceiling is not None and ceiling.root_token
    return ceiling


def _channel_ceiling() -> ToolAuthority:
    return ToolAuthority(restricted=True, caller_kind="channel", agent_id="main")


def _ctx(envelope: RouteEnvelope) -> ToolContext:
    return tool_context_from_envelope(
        envelope, workspace_dir=WORKSPACE, workspace_strict=None, default_elevated="bypass"
    )


def _shape(ctx: ToolContext) -> tuple[Any, ...]:
    return (
        ctx.caller_kind,
        ctx.elevated,
        ctx.workspace_strict,
        rooted_subagent(ctx),
        approval_reaches_owner(ctx),
        ctx.subagent_depth,
        frozenset(ctx.denied_tools or ()),
    )


async def _busy_and_idle(
    storage: SessionStorage, spawned: ToolAuthority, sender: ToolAuthority
) -> tuple[tuple[RouteEnvelope, str], tuple[RouteEnvelope, str]]:
    """The follow-up from *sender* while the child still runs, and after it ended."""
    busy_rt = _Runtime(storage)
    try:
        await busy_rt.spawn(spawned, hold=True)
        busy = await busy_rt.follow_up(sender)
    finally:
        await busy_rt.runtime.shutdown()
    idle_rt = _Runtime(storage)
    try:
        await idle_rt.spawn(spawned)
        idle = await idle_rt.follow_up(sender)
    finally:
        await idle_rt.runtime.shutdown()
    return busy, idle


@pytest.mark.parametrize(
    ("spawned", "sender"),
    [
        pytest.param("console", "console", id="rooted-chain-rooted-sender"),
        pytest.param("console", "channel", id="rooted-chain-unrooted-sender"),
        pytest.param("channel", "console", id="unrooted-chain-rooted-sender"),
        pytest.param("channel", "channel", id="unrooted-chain-unrooted-sender"),
    ],
)
async def test_an_idle_child_takes_a_follow_up_as_a_busy_one_would(
    storage: SessionStorage, spawned: str, sender: str
) -> None:
    ceilings = {"console": _console_ceiling, "channel": _channel_ceiling}
    (busy, _), (idle, idle_kind) = await _busy_and_idle(
        storage, ceilings[spawned](), ceilings[sender]()
    )

    assert busy.source_kind is SourceKind.SUBAGENT
    assert idle.source_kind is SourceKind.SUBAGENT
    assert _shape(_ctx(idle)) == _shape(_ctx(busy))
    # A follow-up, not a new delegated run: its end is not announced to the
    # parent, and the spawn's attempt is not carried over.
    assert idle_kind == "default"
    assert ATTEMPT_METADATA_KEY not in idle.metadata
    assert idle.input_provenance == {"kind": "inter_session"}


async def test_the_parents_follow_up_keeps_the_chains_mode(storage: SessionStorage) -> None:
    ceiling = _console_ceiling()
    _, (idle, _) = await _busy_and_idle(storage, ceiling, ceiling)

    ctx = _ctx(idle)
    assert ctx.caller_kind is CallerKind.SUBAGENT
    assert ctx.elevated == "bypass"
    assert ctx.workspace_strict is False
    assert rooted_subagent(ctx) is not None
    assert approval_reaches_owner(ctx)
    assert ctx.subagent_depth == 1
    assert ctx.denied_tools


async def test_an_unrooted_sender_gains_nothing_on_an_idle_child(
    storage: SessionStorage,
) -> None:
    _, (idle, _) = await _busy_and_idle(storage, _console_ceiling(), _channel_ceiling())

    ctx = _ctx(idle)
    assert ctx.caller_kind is CallerKind.SUBAGENT
    assert ctx.elevated is None
    assert ctx.workspace_strict is True
    assert rooted_subagent(ctx) is None
    assert not approval_reaches_owner(ctx)
    assert ctx.authority_ceiling is not None and ctx.authority_ceiling.restricted


async def test_api_work_on_a_child_you_are_writing_to_runs_as_the_child(
    storage: SessionStorage,
) -> None:
    rt = _Runtime(storage)
    try:
        await rt.spawn(API_TURN_AUTHORITY)
        # Your own console turn on the child's session replaces its cached route.
        rt.gate.clear()
        await rt.runtime.enqueue(
            build_web_route_envelope(session_key=CHILD, agent_id="design"), _HOLD
        )
        envelope, kind = await rt.follow_up(API_TURN_AUTHORITY)
    finally:
        await rt.runtime.shutdown()

    ctx = _ctx(envelope)
    assert envelope.source_kind is SourceKind.SUBAGENT
    assert envelope.reply_target is None
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.subagent_depth == 1
    assert SUBAGENT_TOOL_DENY <= ctx.denied_tools
    assert api_restricted(ctx)
    assert ctx.elevated is None
    assert kind == "default"


async def test_a_session_with_no_subagent_run_keeps_the_bare_route(
    storage: SessionStorage,
) -> None:
    rt = _Runtime(storage)
    try:
        plain = RouteEnvelope(
            source_kind=SourceKind.SYSTEM,
            source_name="test",
            agent_id="design",
            session_key=CHILD,
        )
        handle = await rt.runtime.enqueue(plain, "turn")
        await rt.runtime.wait(handle.task_id, timeout=5.0)
        envelope, _ = await rt.follow_up(_console_ceiling())
    finally:
        await rt.runtime.shutdown()

    assert envelope.source_kind is SourceKind.SYSTEM
    assert envelope.source_name == "task_runtime"


async def test_an_unreadable_ledger_keeps_the_bare_route(storage: SessionStorage) -> None:
    rt = _Runtime(storage)
    try:
        await rt.spawn(_console_ceiling())

        async def _broken(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("ledger down")

        rt.runtime._storage = _BrokenLatest(storage, _broken)  # type: ignore[assignment]
        envelope, _ = await rt.follow_up(_console_ceiling())
    finally:
        await rt.runtime.shutdown()

    assert envelope.source_kind is SourceKind.SYSTEM


async def test_a_long_lived_child_is_found_past_many_follow_ups(
    storage: SessionStorage,
) -> None:
    rt = _Runtime(storage)
    try:
        await rt.spawn(_console_ceiling())
        # More plain follow-ups than any fixed window of recent tasks.
        for _ in range(60):
            await rt.follow_up(_console_ceiling())
        envelope, kind = await rt.follow_up(_console_ceiling())
    finally:
        await rt.runtime.shutdown()

    assert kind == "default"
    assert envelope.source_kind is SourceKind.SUBAGENT
    ctx = _ctx(envelope)
    assert ctx.elevated == "bypass"
    assert ctx.workspace_strict is False


async def test_a_session_that_is_not_a_subagent_never_reads_the_ledger(
    storage: SessionStorage,
) -> None:
    rt = _Runtime(storage)
    lookups: list[Any] = []

    async def _counted(*args: Any, **kwargs: Any) -> Any:
        lookups.append(args)
        return await storage.latest_agent_task(*args, **kwargs)

    rt.runtime._storage = _BrokenLatest(storage, _counted)  # type: ignore[assignment]
    try:
        handle = await rt.runtime.send(
            PARENT, "hello", provenance={"kind": "inter_session"}, authority=_console_ceiling()
        )
        await rt.runtime.wait(handle.task_id, timeout=5.0)
    finally:
        await rt.runtime.shutdown()

    assert lookups == []
    assert rt.seen[-1][0].source_kind is SourceKind.SYSTEM


class _BrokenLatest:
    """*storage* whose ``latest_agent_task`` fails."""

    def __init__(self, storage: SessionStorage, broken: Any) -> None:
        self._storage = storage
        self.latest_agent_task = broken

    def __getattr__(self, name: str) -> Any:
        return getattr(self._storage, name)
