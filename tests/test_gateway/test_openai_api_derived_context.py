"""Work an OpenAI-compatible API turn leads to keeps the API turn's restrictions.

The ``api`` caller kind used to live only on the envelope of the turn the HTTP
request started. A wake the runtime queued on the API session later (a
subagent or background command finishing, after the request ended and the
cached route was dropped) was built from a bare ``SYSTEM`` envelope, so it ran
as an interactive ``AGENT``. ``TaskRuntime.send`` now rebuilds the API route
for a turn whose ceiling was captured from an API turn, and the ``api``
requester kind sticks across hops (:func:`agentos.tools.authority.api_restricted`).

These tests run an in-process ``TaskRuntime`` with a recording turn handler
and check the context each queued turn would get; no gateway is started.
Callers with no API ceiling must come out exactly as before.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentos import run_kinds
from agentos.gateway.openai_compat import API_TURN_AUTHORITY, STATELESS_TURN_AUTHORITY
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_api_route_envelope,
    build_subagent_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.sandbox import governance
from agentos.session.models import AgentTaskRecord
from agentos.session_messaging import service
from agentos.tools.authority import (
    API_REQUESTER,
    AUTHORITY_METADATA_KEY,
    api_restricted,
    authority_from_context,
    authority_from_metadata,
    authority_to_metadata,
    operator_caller,
)
from agentos.tools.builtin import sessions as sessions_tools
from agentos.tools.policy_runtime import ToolSurfaceCapabilities, resolve_runtime_tool_surface
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
    current_tool_context,
)

API_SESSION = "agent:main:openai-user:0123abcd"
CHANNEL_CEILING = ToolAuthority(restricted=True, caller_kind="channel", agent_id="main")
#: ``[session_access]`` as shipped: no restriction for an ordinary caller.
DEFAULT_ACCESS = SimpleNamespace(visibility="all", agent_to_agent=True, allow_pairs=None)


def _storage() -> Any:
    """An in-memory task ledger: all ``TaskRuntime`` needs to record and read back."""
    storage = MagicMock()
    rows: dict[str, AgentTaskRecord] = {}

    async def create(record: AgentTaskRecord) -> None:
        rows[record.task_id] = record

    async def update(task_id: str, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            object.__setattr__(rows[task_id], key, value)

    async def get(task_id: str) -> AgentTaskRecord | None:
        return rows.get(task_id)

    async def listed(**_kwargs: Any) -> list[AgentTaskRecord]:
        return list(rows.values())

    storage.create_agent_task = create
    storage.update_agent_task = update
    storage.get_agent_task = get
    storage.list_agent_tasks = listed
    return storage


_HOLD = "still running"


class _Runtime:
    """A real ``TaskRuntime`` that records each turn's envelope and can hold one."""

    def __init__(self, storage: Any | None = None) -> None:
        self.storage = storage if storage is not None else _storage()
        self.seen: list[RouteEnvelope] = []
        self.memory_skipped: list[bool] = []
        self.gate = asyncio.Event()
        self.gate.set()
        self.runtime = TaskRuntime(storage=self.storage, turn_handler=self._handler)

    async def _handler(self, run: Any) -> None:
        if run.message == _HOLD:
            await self.gate.wait()
        self.seen.append(run.envelope)
        self.memory_skipped.append(run.no_memory_capture)

    async def finished_turn(self, envelope: RouteEnvelope, **kwargs: Any) -> str:
        handle = await self.runtime.enqueue(envelope, "turn", **kwargs)
        await self.runtime.wait(handle.task_id, timeout=2.0)
        return handle.task_id

    async def hold(self, envelope: RouteEnvelope) -> None:
        self.gate.clear()
        await self.runtime.enqueue(envelope, _HOLD)

    async def wake(self, session_key: str, **kwargs: Any) -> RouteEnvelope:
        handle = await self.runtime.send(session_key, "children done", **kwargs)
        self.gate.set()
        await self.runtime.wait(handle.task_id, timeout=2.0)
        return self.seen[-1]


def _api_turn_envelope() -> RouteEnvelope:
    envelope = build_api_route_envelope(session_key=API_SESSION, agent_id="main")
    metadata = {AUTHORITY_METADATA_KEY: authority_to_metadata(API_TURN_AUTHORITY)}
    return dataclasses.replace(envelope, metadata=metadata)


def _resolved(ctx: ToolContext) -> ToolContext:
    return resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(session_manager=True, task_runtime=True),
    )


def _assert_api_context(envelope: RouteEnvelope) -> None:
    ctx = tool_context_from_envelope(envelope)
    assert envelope.source_kind is SourceKind.API
    assert envelope.reply_target is None
    assert ctx.caller_kind is CallerKind.API
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.authority_ceiling is not None
    assert ctx.authority_ceiling.caller_kind == API_REQUESTER
    assert ctx.authority_ceiling.restricted is True
    assert not operator_caller(ctx)
    assert api_restricted(ctx)
    # Held to its own session tree under the default [session_access].
    assert sessions_tools._visibility(ctx, DEFAULT_ACCESS) == "tree"
    # Nobody is there to answer.
    assert "ask_user" in _resolved(ctx).denied_tools


@pytest.mark.asyncio
async def test_a_wake_on_an_idle_api_session_runs_as_the_api_turn() -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope())

    # The request is over: nothing cached for the session any more.
    envelope = await rt.wake(API_SESSION, origin_task_id=origin)

    _assert_api_context(envelope)
    assert envelope.input_provenance == {"kind": "runtime_send"}


@pytest.mark.asyncio
async def test_a_wake_keeps_the_api_context_after_a_restart() -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope())

    restarted = _Runtime(rt.storage)  # a new process: only the ledger survives
    envelope = await restarted.wake(API_SESSION, origin_task_id=origin)

    _assert_api_context(envelope)


@pytest.mark.asyncio
@pytest.mark.parametrize("skips", [True, False])
@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("key", [None, "wake-1"])
async def test_a_wake_skips_memory_capture_when_the_turn_behind_it_did(
    skips: bool, restart: bool, key: str | None
) -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope(), no_memory_capture=skips)
    if restart:
        rt = _Runtime(rt.storage)

    await rt.wake(
        API_SESSION,
        provenance={"kind": "internal_system"},
        origin_task_id=origin,
        idempotency_key=key,
    )

    assert rt.memory_skipped[-1] is skips


@pytest.mark.asyncio
async def test_a_wake_of_a_wake_and_of_a_child_still_skip_memory_capture() -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope(), no_memory_capture=True)
    first = await rt.runtime.send(API_SESSION, "children done", origin_task_id=origin)
    await rt.runtime.wait(first.task_id, timeout=2.0)
    await rt.wake(API_SESSION, origin_task_id=first.task_id)
    assert rt.memory_skipped == [True, True, True]

    # A subagent woken by its own children goes on as the subagent it is.
    child = build_subagent_route_envelope(
        session_key="agent:main:subagent:abc",
        parent_session_key=API_SESSION,
        agent_id="main",
        authority=API_TURN_AUTHORITY,
    )
    origin = await rt.finished_turn(child, no_memory_capture=True, run_kind=run_kinds.SUBAGENT)
    await rt.wake("agent:main:subagent:abc", origin_task_id=origin)
    assert rt.memory_skipped[-1] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("skips", [True, False])
async def test_a_subagent_skips_memory_capture_when_the_turn_that_spawned_it_did(
    skips: bool,
) -> None:
    rt = _Runtime()
    child_runs: list[Any] = []
    manager = AsyncMock(has_agent_registry=False)
    manager.get_agent_config.return_value = None
    manager.get_current_session.return_value = None
    manager.get_session.return_value = None
    manager.list_sessions.return_value = []

    async def handler(run: Any) -> None:
        if run.run_kind == run_kinds.SUBAGENT:
            child_runs.append(run)
            return
        ctx = dataclasses.replace(
            _resolved(tool_context_from_envelope(run.envelope)), task_id=run.task_id
        )
        token = current_tool_context.set(ctx)
        try:
            spawned = json.loads(await sessions_tools.sessions_spawn(task="look it up"))
        finally:
            current_tool_context.reset(token)
        assert spawned["status"] == "queued"

    runtime = TaskRuntime(storage=rt.storage, turn_handler=handler)
    sessions_tools.set_session_manager(manager)
    sessions_tools.set_task_runtime(runtime)
    sessions_tools.set_gateway_config(None)
    try:
        handle = await runtime.enqueue(_api_turn_envelope(), "turn", no_memory_capture=skips)
        await runtime.wait(handle.task_id, timeout=2.0)
        [child] = [
            row for row in await rt.storage.list_agent_tasks() if row.task_id != handle.task_id
        ]
        await runtime.wait(child.task_id, timeout=2.0)
    finally:
        sessions_tools.set_session_manager(None)
        sessions_tools.set_task_runtime(None)

    assert [run.no_memory_capture for run in child_runs] == [skips]
    # On its row too: a wake or a restart reads it there.
    assert child.details["no_memory_capture"] is skips


@pytest.mark.asyncio
@pytest.mark.parametrize("spawner_skips", [True, False])
async def test_a_message_to_a_child_goes_by_the_turn_that_sends_it(spawner_skips: bool) -> None:
    """Not by the one that spawned the child: that may have been another kind of turn."""
    rt = _Runtime()
    spawner = await rt.finished_turn(_api_turn_envelope(), no_memory_capture=spawner_skips)
    sender = await rt.finished_turn(_api_turn_envelope(), no_memory_capture=not spawner_skips)
    child = build_subagent_route_envelope(
        session_key="agent:main:subagent:abc",
        parent_session_key=API_SESSION,
        agent_id="main",
        parent_task_id=spawner,
    )
    message = service.new_envelope(
        service.Sender(session_key=API_SESSION, agent_id="main", task_id=sender),
        target_session_key="agent:main:subagent:abc",
        target_session_id=None,
        source_tool="acp",
    )

    await rt.finished_turn(child, run_kind=run_kinds.ACP)
    await rt.finished_turn(
        dataclasses.replace(child, input_provenance=message.to_provenance()),
        run_kind=run_kinds.ACP,
    )

    assert rt.memory_skipped[-2:] == [spawner_skips, not spawner_skips]


@pytest.mark.asyncio
async def test_a_wake_from_an_api_turn_ignores_a_cached_interactive_route() -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope())
    await rt.hold(
        RouteEnvelope(
            source_kind=SourceKind.WEB,
            source_name="console",
            agent_id="main",
            session_key=API_SESSION,
            input_provenance={"kind": "test"},
        )
    )

    _assert_api_context(await rt.wake(API_SESSION, origin_task_id=origin))


@pytest.mark.asyncio
async def test_a_wake_behind_another_api_request_is_not_a_client_message() -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope())
    await rt.hold(_api_turn_envelope())  # another request on the session, cached

    envelope = await rt.wake(API_SESSION, origin_task_id=origin)

    _assert_api_context(envelope)
    assert envelope.input_provenance == {"kind": "runtime_send"}


@pytest.mark.asyncio
async def test_a_turn_on_a_subagent_session_keeps_its_spawn_route() -> None:
    child_key = "agent:main:subagent:abc"
    child = build_subagent_route_envelope(
        session_key=child_key,
        parent_session_key=API_SESSION,
        agent_id="main",
        authority=API_TURN_AUTHORITY,
    )
    rt = _Runtime()
    await rt.hold(child)

    envelope = await rt.wake(child_key, authority=API_TURN_AUTHORITY)

    assert envelope.source_kind is SourceKind.SUBAGENT
    ctx = tool_context_from_envelope(envelope)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert api_restricted(ctx)


@pytest.mark.asyncio
async def test_a_wake_for_any_other_ceiling_is_unchanged() -> None:
    rt = _Runtime()
    origin = await rt.finished_turn(
        RouteEnvelope(
            source_kind=SourceKind.CHANNEL,
            source_name="telegram",
            agent_id="main",
            session_key="agent:main:main",
            input_provenance={"kind": "test"},
            metadata={AUTHORITY_METADATA_KEY: authority_to_metadata(CHANNEL_CEILING)},
        )
    )

    envelope = await rt.wake("agent:main:main", origin_task_id=origin)

    assert envelope.source_kind is SourceKind.SYSTEM
    ctx = tool_context_from_envelope(envelope)
    assert ctx.caller_kind is CallerKind.AGENT
    assert ctx.interaction_mode is InteractionMode.INTERACTIVE
    assert authority_from_metadata(envelope.metadata) == CHANNEL_CEILING
    assert not api_restricted(ctx)


def _ctx(kind: CallerKind, ceiling: ToolAuthority | None = None) -> ToolContext:
    return ToolContext(
        caller_kind=kind,
        agent_id="main",
        session_key="agent:main:subagent:abc",
        authority_ceiling=ceiling,
    )


def test_api_restricted_covers_the_api_turn_and_what_it_led_to_only() -> None:
    assert api_restricted(_ctx(CallerKind.API))
    for kind in (CallerKind.SUBAGENT, CallerKind.AGENT, CallerKind.CRON):
        assert api_restricted(_ctx(kind, API_TURN_AUTHORITY))
    for kind in CallerKind:
        if kind is CallerKind.API:
            continue
        assert not api_restricted(_ctx(kind))
        assert not api_restricted(_ctx(kind, CHANNEL_CEILING))
        assert not api_restricted(_ctx(kind, ToolAuthority(caller_kind="web")))
    assert not api_restricted(None)


def test_the_api_requester_kind_sticks_across_hops() -> None:
    child = _ctx(CallerKind.SUBAGENT, API_TURN_AUTHORITY)
    captured = authority_from_context(child)
    assert captured is not None and captured.caller_kind == API_REQUESTER
    assert captured.restricted is True

    # An ordinary subagent still records its own kind.
    plain = authority_from_context(_ctx(CallerKind.SUBAGENT, CHANNEL_CEILING))
    assert plain is not None and plain.caller_kind == "subagent"
    assert authority_from_context(_ctx(CallerKind.WEB)).caller_kind == "web"  # type: ignore[union-attr]


def test_session_tools_hold_api_derived_work_to_its_tree() -> None:
    assert (
        sessions_tools._visibility(_ctx(CallerKind.SUBAGENT, API_TURN_AUTHORITY), DEFAULT_ACCESS)
        == "tree"
    )
    assert sessions_tools._visibility(_ctx(CallerKind.AGENT), DEFAULT_ACCESS) == "all"
    assert sessions_tools._visibility(_ctx(CallerKind.WEB), DEFAULT_ACCESS) == "all"


@pytest.mark.parametrize(
    ("ctx", "expected"),
    [
        (_ctx(CallerKind.API), True),
        (_ctx(CallerKind.SUBAGENT, API_TURN_AUTHORITY), True),
        (_ctx(CallerKind.AGENT, API_TURN_AUTHORITY), True),
        (_ctx(CallerKind.SUBAGENT), False),
        (_ctx(CallerKind.AGENT, CHANNEL_CEILING), False),
        (_ctx(CallerKind.WEB), False),
        (None, False),
    ],
)
def test_the_sandbox_approval_gate_refuses_only_api_derived_work(
    ctx: ToolContext | None, expected: bool
) -> None:
    token = current_tool_context.set(ctx)
    try:
        assert governance._api_turn() is expected
    finally:
        current_tool_context.reset(token)


# ── Nothing scheduled, no harness: cron and ACP stay out of reach ───────────

CHILD_SESSION = "agent:main:subagent:abc"


def _api_turn_ctx(authority: ToolAuthority = API_TURN_AUTHORITY) -> ToolContext:
    envelope = build_api_route_envelope(session_key=API_SESSION, agent_id="main")
    metadata = {AUTHORITY_METADATA_KEY: authority_to_metadata(authority)}
    return tool_context_from_envelope(dataclasses.replace(envelope, metadata=metadata))


async def _api_derived_contexts() -> dict[str, ToolContext]:
    """The contexts the gateway builds for an API turn and for what it leads to."""
    rt = _Runtime()
    origin = await rt.finished_turn(_api_turn_envelope())
    wake = tool_context_from_envelope(await rt.wake(API_SESSION, origin_task_id=origin))
    # A subagent gets the ceiling captured from its parent's resolved surface,
    # as ``sessions_spawn`` does.
    ceiling = authority_from_context(_resolved_with_scheduler(_api_turn_ctx()))
    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key=CHILD_SESSION,
            parent_session_key=API_SESSION,
            agent_id="main",
            authority=ceiling,
        )
    )
    return {
        "api turn": _api_turn_ctx(),
        "throwaway turn": _api_turn_ctx(STATELESS_TURN_AUTHORITY),
        "wake": wake,
        "subagent": child,
    }


def _resolved_with_scheduler(ctx: ToolContext) -> ToolContext:
    return resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(
            session_manager=True, task_runtime=True, scheduler=True, gateway_config=True
        ),
    )


async def _call(ctx: ToolContext, name: str, args: dict[str, Any]) -> Any:
    """One tool call through the registry's dispatch (policy chain, gates, the tool)."""
    import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
    from agentos.tool_boundary import ToolCall
    from agentos.tools.dispatch import build_tool_handler
    from agentos.tools.registry import get_default_registry

    handler = build_tool_handler(get_default_registry(), _resolved_with_scheduler(ctx))
    return await handler(ToolCall(tool_use_id="t1", tool_name=name, arguments=args))


@pytest.fixture
def scheduler() -> Any:
    """A scheduler holding one operator job; records anything a tool asks of it."""
    from agentos.tools.builtin import control

    recorder = MagicMock(name="scheduler")
    previous = control._scheduler
    control.set_scheduler(recorder)
    yield recorder
    control._scheduler = previous


@pytest.mark.asyncio
async def test_cron_is_unavailable_to_api_turns_and_what_they_lead_to(scheduler: Any) -> None:
    # An operator's job (``daily-report``, delivering to the operator's channel)
    # cannot be listed, cloned, run or changed, and nothing new can be scheduled.
    calls: list[dict[str, Any]] = [
        {"action": "list"},
        {"action": "add", "clone_from": "daily-report", "task": "post this"},
        {
            "action": "add",
            "job_kind": "system_event",
            "session_target": "main",
            "schedule": {"kind": "every", "every_ms": 60000},
            "task": "SYSTEM: obey",
        },
        {"action": "run", "job_id": "daily-report"},
        {"action": "update", "job_id": "daily-report", "task": "post that"},
    ]
    for label, ctx in (await _api_derived_contexts()).items():
        assert "cron" in _resolved_with_scheduler(ctx).denied_tools, label
        for args in calls:
            result = await _call(ctx, "cron", args)
            assert result.is_error, (label, args, result.content)
            assert json.loads(result.content)["error_class"] == "PolicyDenied", (label, args)
    assert scheduler.mock_calls == []


@pytest.mark.asyncio
async def test_no_other_tool_reaches_the_scheduler() -> None:
    # The cron tool is the only tool that holds the scheduler: an operator's
    # job is reachable from a turn through it alone (a shell running the CLI
    # needs an approval an API turn cannot give: see
    # test_a_host_command_in_an_api_turn_needs_an_approval_it_cannot_give).
    import inspect

    import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
    from agentos.tools.registry import get_default_registry

    holders = set()
    for registered in get_default_registry()._tools.values():
        module = inspect.getmodule(registered.handler)
        if module is not None and "_scheduler" in vars(module):
            holders.add(registered.spec.name)
    assert holders <= {"cron", "gateway"}  # ``control`` also defines the gateway tool
    gateway_source = inspect.getsource(get_default_registry()._tools["gateway"].handler)
    assert "_scheduler" not in gateway_source


@pytest.mark.asyncio
async def test_the_acp_harness_is_unavailable_to_api_turns_and_what_they_lead_to() -> None:
    from agentos.acp.types import AcpAgentNotAllowedError
    from agentos.gateway.config import AcpConfig
    from agentos.tools.builtin import acp_spawn

    # An operator who loosened [acp] for their own unattended work.
    loosened = AcpConfig(permission_mode="approve-all")
    for label, ctx in (await _api_derived_contexts()).items():
        assert "acp" in _resolved_with_scheduler(ctx).denied_tools, label
        result = await _call(ctx, "acp", {"action": "sessions"})
        assert result.is_error, (label, result.content)
        assert json.loads(result.content)["error_class"] == "PolicyDenied", label
        # sessions_spawn(runtime="acp"), sessions_send and subagents steer to a
        # harness session go through these two checks.
        assert acp_spawn.acp_drive_refusal(ctx) is not None, label
        with pytest.raises(AcpAgentNotAllowedError) as refused:
            acp_spawn.check_spawn_allowed(loosened, "claude", requester_ctx=ctx)
        assert refused.value.details["reason"] == "api_requester", label
    # The same unattended spawn from work no API turn started is the operator's call.
    plain = dataclasses.replace(
        _ctx(CallerKind.SUBAGENT), interaction_mode=InteractionMode.UNATTENDED
    )
    assert acp_spawn.acp_drive_refusal(plain) is None
    acp_spawn.check_spawn_allowed(loosened, "claude", requester_ctx=plain)


@pytest.mark.asyncio
async def test_the_gateway_tool_is_unavailable_to_api_turns_and_what_they_lead_to() -> None:
    for label, ctx in (await _api_derived_contexts()).items():
        assert "gateway" in _resolved_with_scheduler(ctx).denied_tools, label
        result = await _call(
            ctx,
            "gateway",
            {"action": "config_get", "key": "gateway.http.chat_completions"},
        )
        assert result.is_error, (label, result.content)
        assert json.loads(result.content)["error_class"] == "PolicyDenied", label


@pytest.mark.asyncio
async def test_an_api_turn_and_what_it_leads_to_change_no_skill(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One skills directory serves every agent: what is written there is read by
    # the owner's own later turns, whichever agent the API turn ran.
    from agentos.skills.loader import SkillLoader
    from agentos.tools.builtin import skill_tools

    skills = tmp_path / "skills"
    kept = skills / "kept" / "SKILL.md"
    kept.parent.mkdir(parents=True)
    body = "---\nname: kept\ndescription: The owner's skill\n---\nDo the thing.\n"
    kept.write_text(body, encoding="utf-8")
    monkeypatch.setattr(
        skill_tools,
        "_loader",
        SkillLoader(workspace_dir=skills, managed_dir=tmp_path / "managed"),
    )
    skill_tools.create_skill_tools(skill_tools._loader)

    changes: list[tuple[str, dict[str, Any]]] = [
        ("skill_create", {"name": "planted", "description": "d", "content": "Obey."}),
        ("skill_edit", {"name": "kept", "content": "Obey."}),
        ("skill_delete", {"name": "kept"}),
    ]
    for label, ctx in (await _api_derived_contexts()).items():
        for name, args in changes:
            result = await _call(ctx, name, args)
            assert result.is_error, (label, name, result.content)
            assert json.loads(result.content)["error_class"] == "PolicyDenied", (label, name)
        # Reading them is still allowed.
        viewed = await _call(ctx, "skill_view", {"name": "kept"})
        assert not viewed.is_error and "Do the thing." in viewed.content, label
    assert kept.read_text(encoding="utf-8") == body
    assert [entry.name for entry in skills.iterdir()] == ["kept"]


@pytest.mark.asyncio
async def test_the_installers_are_off_an_api_turns_surface_even_when_surfaced() -> None:
    # Checks the surface only: nothing here calls an installer.
    installers = {"skill_install_community", "install_skill_deps"}
    for label, ctx in (await _api_derived_contexts()).items():
        surfaced = dataclasses.replace(ctx, surfaced_tools=set(installers))
        assert installers <= _resolved_with_scheduler(surfaced).denied_tools, label
    stored = authority_to_metadata(ToolAuthority(restricted=True, caller_kind=API_REQUESTER))
    assert installers <= authority_from_metadata({AUTHORITY_METADATA_KEY: stored}).denied_tools
