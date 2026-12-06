"""Delegated work keeps the delegating turn's sandbox, lockdown and write-deny globs.

The authority ceiling used to bound only the tool list and elevation. A
sandboxed turn with write-deny globs could reach an agent in its
``allow_agents`` that had neither, and its child got an unsandboxed shell and
unrestricted file writes. The ceiling now carries all three, and the derived
turn takes the stricter side of each: the sandbox if either side ran under
it, lockdown if either side had it, and the union of the globs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the built-in tools
from agentos.acp.policy import AcpAgentNotAllowedError, check_spawn_allowed
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import (
    RouteEnvelope,
    SourceKind,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.integration import configure_runtime, reset_runtime
from agentos.sandbox.types import SandboxResult
from agentos.tool_boundary import ToolCall, ToolResult
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    apply_authority_ceiling,
    authority_from_context,
    authority_from_metadata,
    authority_from_stored_metadata,
    authority_to_metadata,
    narrow_authority,
    narrow_stored_authority,
    stored_authority_metadata,
)
from agentos.tools.builtin import acp_spawn, shell
from agentos.tools.builtin import agents as agents_tool
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.policy import apply_tool_policy_from_config
from agentos.tools.policy_runtime import ToolSurfaceCapabilities, resolve_runtime_tool_surface
from agentos.tools.registry import get_default_registry
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
    ToolError,
    current_tool_context,
)

_GLOBS = ["*.env", "secrets/**"]
_TEAM = {
    "agents": [
        {
            "id": "support",
            "tools": {"workspace_write_deny_globs": _GLOBS},
            "subagents": {"allow_agents": ["main"]},
        },
        {"id": "main"},
    ]
}
_SUPPORT_DM = "agent:support:telegram:direct:dummy"


@pytest.fixture
def sandbox_on(tmp_path: Path):
    configure_runtime(
        SandboxSettings(
            sandbox=True, security_grading=True, backend="noop", allow_legacy_mode=True
        ),
        workspace=tmp_path,
    )
    try:
        yield
    finally:
        reset_runtime()


def _sandbox_off(tmp_path: Path) -> None:
    configure_runtime(
        SandboxSettings(sandbox=False, security_grading=False, allow_legacy_mode=True),
        workspace=tmp_path,
    )


@pytest.fixture
def sandbox_off(tmp_path: Path):
    _sandbox_off(tmp_path)
    try:
        yield
    finally:
        reset_runtime()


def _resolve(envelope: RouteEnvelope, config: GatewayConfig, **kwargs: Any) -> ToolContext:
    """The same layers Runtime._build_tools applies."""
    ctx = tool_context_from_envelope(envelope, **kwargs)
    ctx = apply_tool_policy_from_config(
        ctx, available_tools=get_default_registry().list_names(), config=config
    )
    return resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(
            session_manager=True,
            task_runtime=True,
            scheduler=True,
            gateway_config=True,
            channel_backing=True,
        ),
    )


def _support_turn(config: GatewayConfig, workspace: Path) -> ToolContext:
    ctx = _resolve(
        RouteEnvelope(
            source_kind=SourceKind.CHANNEL,
            source_name="telegram",
            agent_id="support",
            session_key=_SUPPORT_DM,
            sender_id="dummy-sender",
            channel_type="telegram",
            channel_name="telegram",
            channel_id="dm-dummy",
            interaction_mode=InteractionMode.UNATTENDED,
        ),
        config,
    )
    ctx.workspace_dir = str(workspace)
    return ctx


class _SpawnManager:
    has_agent_registry = True

    async def get_agent_config(self, agent_id: str) -> dict | None:
        return {"id": agent_id} if agent_id in ("main", "support") else None

    async def get_current_session(self) -> None:
        return None

    async def get_session(self, key: str) -> Any:
        return SimpleNamespace(status="idle", session_key=key, spawned_by=None)

    async def list_sessions(self, **_kwargs: Any) -> list:
        return []

    async def create(self, **_kwargs: Any) -> None:
        return None

    async def append_message(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _CapturingRuntime:
    def __init__(self) -> None:
        self.envelopes: list[RouteEnvelope] = []

    async def enqueue(self, envelope: RouteEnvelope, _task: str, **_kwargs: Any) -> Any:
        self.envelopes.append(envelope)
        return SimpleNamespace(task_id=f"t-{len(self.envelopes)}")


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch):
    def _wire(config: GatewayConfig, runtime: Any) -> None:
        monkeypatch.setattr(sessions_tool, "_session_manager", _SpawnManager())
        monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)
        monkeypatch.setattr(sessions_tool, "_gateway_config", config)

    return _wire


async def _spawn(ctx: ToolContext, agent_id: str | None) -> None:
    token = current_tool_context.set(ctx)
    try:
        await sessions_tool.sessions_spawn(agent_id=agent_id, task="dummy task")
    finally:
        current_tool_context.reset(token)


async def _call(ctx: ToolContext, tool_name: str, **arguments: Any) -> ToolResult:
    handler = build_tool_handler(get_default_registry(), ctx)
    return await handler(ToolCall(tool_use_id="call-1", tool_name=tool_name, arguments=arguments))


def _child_of_sandboxed_support(
    config: GatewayConfig, runtime: _CapturingRuntime, workspace: Path
) -> ToolContext:
    child = _resolve(runtime.envelopes[-1], config)
    child.workspace_dir = str(workspace)
    return child


# ---------------------------------------------------------------------------
# Capture, storage and the stricter side
# ---------------------------------------------------------------------------


def test_capture_records_the_sandbox_lockdown_and_globs(sandbox_on) -> None:
    ctx = ToolContext(
        caller_kind=CallerKind.CHANNEL,
        workspace_lockdown=True,
        workspace_write_deny_globs=["*.env", " ", "*.env", "secrets/**"],
    )
    ceiling = authority_from_context(ctx)
    assert ceiling is not None
    assert ceiling.sandboxed is True
    assert ceiling.workspace_lockdown is True
    assert ceiling.write_deny_globs == ("*.env", "secrets/**")


def test_an_elevated_turn_or_a_sandbox_that_is_off_records_no_requirement(
    tmp_path: Path,
) -> None:
    configure_runtime(
        SandboxSettings(
            sandbox=True, security_grading=True, backend="noop", allow_legacy_mode=True
        ),
        workspace=tmp_path,
    )
    try:
        console = ToolContext(caller_kind=CallerKind.WEB, elevated="bypass")
        assert authority_from_context(console).sandboxed is False  # type: ignore[union-attr]
        _sandbox_off(tmp_path)
        channel = ToolContext(caller_kind=CallerKind.CHANNEL)
        assert authority_from_context(channel).sandboxed is False  # type: ignore[union-attr]
    finally:
        reset_runtime()


def test_the_confinement_survives_route_metadata() -> None:
    ceiling = ToolAuthority(
        caller_kind="channel",
        sandboxed=True,
        workspace_lockdown=True,
        write_deny_globs=("*.env", "secrets/**"),
    )
    stored = json.loads(json.dumps(authority_to_metadata(ceiling)))
    assert authority_from_metadata({AUTHORITY_METADATA_KEY: stored}) == ceiling


@pytest.mark.parametrize("new", [{}, None, ["read_file"]])
@pytest.mark.parametrize("current", [None, {"caller_kind": "device_session"}])
def test_narrowing_a_stored_ceiling_by_an_unreadable_one_fails_closed(
    current: dict[str, Any] | None, new: Any
) -> None:
    narrowed = narrow_stored_authority(current, new)

    assert narrowed
    ceiling = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: narrowed})
    assert ceiling is not None and ceiling.allowed_tools == frozenset()


def test_narrowing_a_stored_ceiling_keeps_the_intersection() -> None:
    owner = stored_authority_metadata(ToolAuthority(allowed_tools=frozenset({"a", "b"})))
    browser = stored_authority_metadata(
        ToolAuthority(allowed_tools=frozenset({"b", "c"}), caller_kind="device_session")
    )

    ceiling = authority_from_stored_metadata(
        {AUTHORITY_METADATA_KEY: narrow_stored_authority(owner, browser)}
    )
    unset = authority_from_stored_metadata(
        {AUTHORITY_METADATA_KEY: narrow_stored_authority(None, browser)}
    )

    assert ceiling is not None and ceiling.allowed_tools == frozenset({"b"})
    assert ceiling.caller_kind == "device_session"
    assert unset is not None and unset.allowed_tools == frozenset({"b", "c"})


def test_a_ceiling_stored_before_the_confinement_fields_carries_none() -> None:
    """Rows written by an older gateway: tool and elevation bounds still hold."""
    old_row = {
        "allowed_tools": ["read_file", "sessions_history"],
        "denied_tools": ["exec_command"],
        "elevated": None,
        "restricted": True,
        "caller_kind": "channel",
        "agent_id": "support",
        "session_key": _SUPPORT_DM,
    }
    ceiling = authority_from_metadata({AUTHORITY_METADATA_KEY: old_row})
    assert ceiling is not None
    assert (ceiling.sandboxed, ceiling.workspace_lockdown, ceiling.write_deny_globs) == (
        False,
        False,
        (),
    )

    envelope = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    envelope.metadata[AUTHORITY_METADATA_KEY] = old_row
    ctx = _resolve(envelope, GatewayConfig(), default_elevated="full")
    assert ctx.allowed_tools == {"read_file", "sessions_history"}
    assert ctx.elevated is None
    assert ctx.workspace_lockdown is False
    assert ctx.workspace_write_deny_globs == []


def test_pre_upgrade_api_authority_restore_denies_gateway() -> None:
    """Pre-upgrade API work saved before gateway was API-denied stays denied."""
    old_api = {
        "caller_kind": "api",
        "restricted": True,
        "denied_tools": ["cron", "acp"],
    }
    ceiling = authority_from_metadata({AUTHORITY_METADATA_KEY: old_api})
    assert ceiling is not None
    assert "gateway" in ceiling.denied_tools
    assert {"cron", "acp", "gateway"} <= ceiling.denied_tools

    stored = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: dict(old_api)})
    assert stored is not None
    assert "gateway" in stored.denied_tools

    old_api_allowed = {
        "caller_kind": "api",
        "restricted": True,
        "denied_tools": ["cron", "acp"],
        "allowed_tools": ["read_file", "gateway"],
    }
    allowed_ceiling = authority_from_metadata({AUTHORITY_METADATA_KEY: old_api_allowed})
    assert allowed_ceiling is not None
    assert "gateway" in allowed_ceiling.denied_tools
    assert allowed_ceiling.allowed_tools is not None
    assert "gateway" not in allowed_ceiling.allowed_tools


def test_non_api_restricted_authority_restore_does_not_gain_gateway() -> None:
    old_channel = {
        "caller_kind": "channel",
        "restricted": True,
        "denied_tools": ["cron", "acp"],
    }
    ceiling = authority_from_metadata({AUTHORITY_METADATA_KEY: old_channel})
    assert ceiling is not None
    assert "gateway" not in ceiling.denied_tools


def test_malformed_api_authority_metadata_still_denies_all() -> None:
    malformed = {"caller_kind": "api", "restricted": True, "denied_tools": ["cron", 1]}
    ceiling = authority_from_metadata({AUTHORITY_METADATA_KEY: malformed})
    assert ceiling is not None
    assert ceiling.allowed_tools == frozenset()


@pytest.mark.parametrize(
    ("field", "value", "check"),
    [
        ("sandboxed", "yes", lambda c: c.sandboxed is True),
        ("sandboxed", None, lambda c: c.sandboxed is True),
        ("workspace_lockdown", 1, lambda c: c.workspace_lockdown is True),
        ("write_deny_globs", "*.env", lambda c: c.allowed_tools == frozenset()),
        ("write_deny_globs", ["*.env", 3], lambda c: c.allowed_tools == frozenset()),
        ("write_deny_globs", None, lambda c: c.allowed_tools == frozenset()),
    ],
)
def test_malformed_confinement_fields_fail_closed(field: str, value: Any, check: Any) -> None:
    raw = authority_to_metadata(ToolAuthority(caller_kind="channel"))
    raw[field] = value
    ceiling = authority_from_metadata({AUTHORITY_METADATA_KEY: raw})
    assert ceiling is not None and check(ceiling)


def test_the_stricter_side_wins() -> None:
    first = ToolAuthority(write_deny_globs=("*.env",), elevated="full")
    second = ToolAuthority(sandboxed=True, workspace_lockdown=True, write_deny_globs=("*.pem",))
    narrowed = narrow_authority(first, second)
    assert narrowed.sandboxed and narrowed.workspace_lockdown
    assert narrowed.write_deny_globs == ("*.env", "*.pem")
    assert narrowed.elevated is None  # a sandboxed side had no host exec

    ctx = apply_authority_ceiling(
        ToolContext(
            caller_kind=CallerKind.WEB,
            elevated="full",
            workspace_write_deny_globs=["*.key", "*.env"],
            authority_ceiling=narrowed,
        )
    )
    assert ctx.workspace_lockdown is True
    assert ctx.workspace_write_deny_globs == ["*.key", "*.env", "*.pem"]
    assert ctx.elevated is None


# ---------------------------------------------------------------------------
# The derived paths
# ---------------------------------------------------------------------------


async def test_a_child_of_a_sandboxed_agent_keeps_its_sandbox_and_globs(
    wired, sandbox_on, tmp_path: Path
) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = _CapturingRuntime()
    wired(config, runtime)
    parent = _support_turn(config, tmp_path)
    assert sorted(parent.workspace_write_deny_globs) == sorted(_GLOBS)

    await _spawn(parent, "main")  # 'main' has no sandbox requirement and no globs

    child = _child_of_sandboxed_support(config, runtime, tmp_path)
    assert child.agent_id == "main"
    assert child.authority_ceiling is not None and child.authority_ceiling.sandboxed
    assert sorted(child.workspace_write_deny_globs) == sorted(_GLOBS)

    denied = await _call(child, "write_file", path="app.env", content="TOKEN=dummy")
    assert denied.is_error and "app.env" in str(denied.content)
    assert not (tmp_path / "app.env").exists()
    allowed = await _call(child, "write_file", path="notes.txt", content="ok")
    assert not allowed.is_error, allowed.content
    assert (tmp_path / "notes.txt").read_text() == "ok"


async def test_a_grandchild_keeps_the_confinement_too(wired, sandbox_on, tmp_path: Path) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = _CapturingRuntime()
    wired(config, runtime)
    await _spawn(_support_turn(config, tmp_path), "main")
    child = _child_of_sandboxed_support(config, runtime, tmp_path)

    await _spawn(child, None)

    grandchild = _resolve(runtime.envelopes[-1], config)
    assert grandchild.authority_ceiling is not None
    assert grandchild.authority_ceiling.sandboxed
    assert sorted(grandchild.workspace_write_deny_globs) == sorted(_GLOBS)


async def test_a_queued_send_takes_the_senders_confinement(
    wired, sandbox_on, tmp_path: Path
) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    captured: list[RouteEnvelope] = []
    runtime = TaskRuntime.__new__(TaskRuntime)
    runtime._last_envelope_by_session = {}

    async def _enqueue(envelope: RouteEnvelope, _message: str, **_kwargs: Any) -> Any:
        captured.append(envelope)
        return SimpleNamespace(task_id="t-1")

    runtime.enqueue = _enqueue  # type: ignore[method-assign]
    wired(config, runtime)
    token = current_tool_context.set(_support_turn(config, tmp_path))
    try:
        await sessions_tool.sessions_send(session_key="agent:main:main", message="(dummy)")
    finally:
        current_tool_context.reset(token)

    target = _resolve(captured[0], config, default_elevated="bypass")
    assert target.agent_id == "main"
    assert target.authority_ceiling is not None and target.authority_ceiling.sandboxed
    assert target.elevated is None
    assert sorted(target.workspace_write_deny_globs) == sorted(_GLOBS)


async def test_a_confined_turn_cannot_start_or_drive_an_acp_harness(
    wired, sandbox_on, tmp_path: Path
) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = _CapturingRuntime()
    wired(config, runtime)
    await _spawn(_support_turn(config, tmp_path), "main")
    child = _child_of_sandboxed_support(config, runtime, tmp_path)
    acp = SimpleNamespace(
        enabled=True,
        allowed_agents=["*"],
        permission_mode="approve-reads",
        non_interactive_permissions="deny",
        agents={},
    )

    with pytest.raises(AcpAgentNotAllowedError) as refused:
        check_spawn_allowed(acp, "claude", requester_ctx=child)  # type: ignore[arg-type]
    assert refused.value.details["reason"] == "sandboxed_requester"

    # A turn the confined child queued on the console, driving a harness from there.
    queued = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    queued.metadata[AUTHORITY_METADATA_KEY] = runtime.envelopes[-1].metadata[AUTHORITY_METADATA_KEY]
    token = current_tool_context.set(_resolve(queued, config, default_elevated="bypass"))
    try:
        with pytest.raises(ToolError, match="cannot drive an ACP harness session"):
            await sessions_tool.sessions_send(session_key="agent:main:acp:run1", message="(dummy)")
    finally:
        current_tool_context.reset(token)


class _AcpChildManager(_SpawnManager):
    """The console session already has an ACP harness child."""

    async def get_session(self, key: str) -> Any:
        return SimpleNamespace(
            status="idle",
            session_key=key,
            spawned_by="agent:main:main",
            origin={"kind": "acp", "agent_id": "claude"},
        )


async def test_steering_a_harness_is_refused_like_sending_to_it(
    wired, sandbox_on, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    runtime = _CapturingRuntime()
    wired(config, runtime)
    await _spawn(_support_turn(config, tmp_path), "main")
    monkeypatch.setattr(sessions_tool, "_session_manager", _AcpChildManager())

    # A turn the confined child queued on the console, which owns a harness child.
    queued = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    queued.metadata[AUTHORITY_METADATA_KEY] = runtime.envelopes[-1].metadata[AUTHORITY_METADATA_KEY]
    token = current_tool_context.set(_resolve(queued, config, default_elevated="bypass"))
    try:
        with pytest.raises(ToolError, match="cannot drive an ACP harness session"):
            await agents_tool.subagents(
                action="steer", session_key="agent:main:acp:run1", message="(dummy)"
            )
    finally:
        current_tool_context.reset(token)


def _web_turn(config: GatewayConfig, **kwargs: Any) -> ToolContext:
    envelope = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    return _resolve(envelope, config, **kwargs)


async def test_a_turn_confined_itself_cannot_start_or_drive_an_acp_harness(
    wired, sandbox_on, tmp_path: Path
) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    wired(config, _CapturingRuntime())
    acp = SimpleNamespace(
        enabled=True,
        allowed_agents=["*"],
        permission_mode="approve-reads",
        non_interactive_permissions="deny",
        agents={},
    )
    # Its own sandbox (channel turn, no elevation, sandbox on), its own
    # write-deny globs, its own lockdown: no inherited ceiling in any of them.
    own_globs = _support_turn(config, tmp_path)
    own_globs.workspace_write_deny_globs = list(_GLOBS)
    own_lockdown = _web_turn(config, default_elevated="bypass")
    own_lockdown.workspace_lockdown = True
    unelevated_console = _web_turn(config)
    for confined in (_support_turn(config, tmp_path), own_globs, own_lockdown, unelevated_console):
        assert confined.authority_ceiling is None
        assert acp_spawn.acp_drive_refusal(confined) is not None
        with pytest.raises(AcpAgentNotAllowedError) as refused:
            acp_spawn.check_spawn_allowed(acp, "claude", requester_ctx=confined)
        assert refused.value.details["reason"] == "sandboxed_requester"
        token = current_tool_context.set(confined)
        try:
            with pytest.raises(ToolError, match="cannot drive an ACP harness session"):
                await acp_spawn.send_to_acp_session("agent:main:acp:run1", "(dummy)")
        finally:
            current_tool_context.reset(token)


async def test_your_own_console_under_bypass_can_still_start_a_harness(
    wired, sandbox_on, tmp_path: Path
) -> None:
    config = GatewayConfig.model_validate(_TEAM)
    wired(config, _CapturingRuntime())
    acp = SimpleNamespace(
        enabled=True,
        allowed_agents=["*"],
        permission_mode="approve-reads",
        non_interactive_permissions="deny",
        agents={},
    )
    console = _web_turn(config, default_elevated="bypass")
    assert console.elevated == "bypass"
    assert acp_spawn.acp_drive_refusal(console) is None
    acp_spawn.check_spawn_allowed(acp, "claude", requester_ctx=console)


# ---------------------------------------------------------------------------
# Where it takes effect: processes and writes
# ---------------------------------------------------------------------------


def _sandboxed_child(workspace: Path | None, **ceiling: Any) -> ToolContext:
    return apply_authority_ceiling(
        ToolContext(
            caller_kind=CallerKind.SUBAGENT,
            interaction_mode=InteractionMode.UNATTENDED,
            agent_id="main",
            session_key="agent:main:subagent:dummy",
            workspace_dir=str(workspace) if workspace is not None else None,
            authority_ceiling=ToolAuthority(caller_kind="channel", **ceiling),
        )
    )


async def test_sandbox_unavailable_refuses_processes_and_writes(
    sandbox_off, tmp_path: Path
) -> None:
    child = _sandboxed_child(tmp_path, sandboxed=True)

    for tool_name, arguments in (
        ("exec_command", {"command": "echo hi > out.txt"}),
        ("background_process", {"command": "sleep 1"}),
        ("execute_code", {"code": "print(1)"}),
    ):
        result = await _call(child, tool_name, **arguments)
        payload = json.loads(str(result.content))
        assert payload["reason"] == "sandbox_required", tool_name

    write = await _call(child, "write_file", path="notes.txt", content="x")
    assert write.is_error and "sandbox is off" in str(write.content)
    (tmp_path / "existing.txt").write_text("before")
    edit = await _call(child, "edit_file", path="existing.txt", old_text="before", new_text="after")
    assert edit.is_error and "sandbox is off" in str(edit.content)
    assert (tmp_path / "existing.txt").read_text() == "before"
    patch = await _call(
        child,
        "apply_patch",
        patch="*** Begin Patch\n*** Add File: notes.txt\n+x\n*** End Patch\n",
    )
    assert "sandbox_required" in str(patch.content)
    assert not (tmp_path / "out.txt").exists()
    assert not (tmp_path / "notes.txt").exists()


async def test_a_sandboxed_ceiling_runs_the_child_under_the_backend(
    sandbox_on, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[tuple[str, ...]] = []

    async def _backend(request: Any, **_kwargs: Any) -> SandboxResult:
        ran.append(tuple(request.argv))
        return SandboxResult(
            returncode=0, stdout="hi\n", stderr="", wall_time_s=0.0, backend_used="fake"
        )

    monkeypatch.setattr(shell, "run_under_backend", _backend)
    child = _sandboxed_child(tmp_path, sandboxed=True)
    # Neither an elevation on the context nor a per-call approval grant
    # routes around the sandbox.
    child.elevated = "full"
    token = current_tool_context.set(child)
    try:
        shell._elevate_current_call.set(True)
        assert shell._elevated_mode() is None
        assert shell._context_elevated_mode() is None
    finally:
        current_tool_context.reset(token)

    result = await _call(child, "exec_command", command="echo hi")
    assert not result.is_error, result.content
    assert ran == [("sh", "-lc", "echo hi")]

    # background_process and execute_code go through the backend too.
    from agentos.tools.builtin import code_exec

    monkeypatch.setattr(code_exec, "run_under_backend", _backend)
    started: list[tuple[str, ...]] = []

    async def _sandboxed_background(*, runtime: Any, request: Any) -> Any:
        started.append(tuple(request.argv))
        raise ToolError("stopped before spawning (test)")

    async def _host(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("started on the host")

    monkeypatch.setattr(shell, "_spawn_sandboxed_background_process", _sandboxed_background)
    monkeypatch.setattr(shell.asyncio, "create_subprocess_shell", _host)
    background = await _call(child, "background_process", command="sleep 1")
    assert "stopped before spawning" in str(background.content)
    assert started == [("sh", "-lc", "sleep 1")]

    code = await _call(child, "execute_code", code="print(1)")
    assert not code.is_error, code.content
    # The interpreter starts under the run-time floor guard, then runs the code.
    # On Windows the guard is started by path (the command line is too short
    # to carry its source); elsewhere it is the ``-c`` program.
    assert ran[-1][-1] == "print(1)"
    if ran[-1][1] == "-c":
        # ``python -c <loader> <guard source> <floor> <code>``.
        assert "addaudithook" in ran[-1][3] and len(ran[-1]) == 6
    else:
        # ``python <guard path> <floor> <code>``.
        assert ran[-1][1].endswith("code_exec_guard.py") and len(ran[-1]) == 4


async def test_inherited_lockdown_confines_writes_and_fails_closed_without_a_workspace(
    sandbox_off, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    child = _sandboxed_child(workspace, workspace_lockdown=True)
    assert child.workspace_lockdown is True

    inside = await _call(child, "write_file", path="notes.txt", content="ok")
    assert not inside.is_error, inside.content
    escaped = await _call(child, "write_file", path=str(outside), content="x")
    assert escaped.is_error and "workspace lockdown" in str(escaped.content)
    shell_write = await _call(child, "exec_command", command=f"echo x > {outside}")
    assert json.loads(str(shell_write.content))["reason"] == "workspace_lockdown"

    # Locked down with no workspace: nowhere to write, not everywhere.
    monkeypatch.chdir(tmp_path)
    homeless = _sandboxed_child(None, workspace_lockdown=True)
    nowhere = await _call(homeless, "write_file", path="a.txt", content="x")
    assert nowhere.is_error and "workspace lockdown" in str(nowhere.content)
    patch = await _call(
        homeless, "apply_patch", patch="*** Begin Patch\n*** Add File: a.txt\n+x\n*** End Patch\n"
    )
    assert "workspace_lockdown" in str(patch.content)
    token = current_tool_context.set(homeless)
    try:
        assert shell._workspace_lockdown_shell_block("exec_command", "echo x > a.txt", None)
    finally:
        current_tool_context.reset(token)
    assert not outside.exists()
    assert not (tmp_path / "a.txt").exists()


async def test_a_sandbox_denial_is_never_re_run_on_the_host(
    sandbox_on, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.sandbox.integration import get_runtime
    from agentos.sandbox.types import ALLOW
    from agentos.tools.builtin import code_exec

    async def _denied(request: Any, **_kwargs: Any) -> SandboxResult:
        return SandboxResult(
            returncode=1,
            stdout="",
            stderr="",
            wall_time_s=0.0,
            backend_used="fake",
            backend_notes=("deny file-write-create",),
        )

    async def _approve(*_args: Any, **_kwargs: Any) -> Any:
        return ALLOW

    host_runs: list[Any] = []

    async def _host(*args: Any, **_kwargs: Any) -> Any:
        host_runs.append(args)
        raise AssertionError("re-ran on the host")

    runtime = get_runtime()
    assert runtime is not None
    monkeypatch.setattr(runtime.gate, "gate", _approve)
    monkeypatch.setattr(shell, "run_under_backend", _denied)
    monkeypatch.setattr(code_exec, "run_under_backend", _denied)
    monkeypatch.setattr(shell.asyncio, "create_subprocess_shell", _host)
    monkeypatch.setattr(code_exec.asyncio, "create_subprocess_exec", _host)
    child = _sandboxed_child(tmp_path, sandboxed=True)

    for tool_name, arguments in (
        ("exec_command", {"command": "echo hi > out.txt"}),
        ("execute_code", {"code": "print(1)"}),
    ):
        result = await _call(child, tool_name, **arguments)
        assert "cannot be re-run outside the sandbox" in str(result.content), tool_name
    assert host_runs == []


def test_an_approval_cannot_lift_elevation_above_the_ceiling(sandbox_off) -> None:
    # A turn queued on your console by a channel turn that had elevation "on".
    queued = apply_authority_ceiling(
        ToolContext(
            caller_kind=CallerKind.WEB,
            interaction_mode=InteractionMode.INTERACTIVE,
            agent_id="main",
            session_key="agent:main:main",
            authority_ceiling=ToolAuthority(caller_kind="channel", elevated="on"),
        )
    )
    token = current_tool_context.set(queued)
    try:
        shell._apply_approval_elevated_mode(SimpleNamespace(params={"elevatedMode": "full"}))
        assert queued.elevated == "on"
        assert shell._context_elevated_mode() == "on"
        # Set by anything else mid-turn, it is still capped where it is read.
        queued.elevated = "full"
        assert shell._context_elevated_mode() == "on"
    finally:
        current_tool_context.reset(token)


async def test_git_is_refused_when_the_sandbox_is_off(
    sandbox_off, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.builtin import git

    host_runs: list[Any] = []

    async def _host(*args: Any, **_kwargs: Any) -> Any:
        host_runs.append(args)
        raise AssertionError("ran git on the host")

    monkeypatch.setattr(git.asyncio, "create_subprocess_exec", _host)
    child = _sandboxed_child(tmp_path, sandboxed=True)
    result = await _call(child, "git_status")
    assert result.is_error and "sandbox is off" in str(result.content)
    # A subagent's surface has no git_commit; the gate sits under both.
    token = current_tool_context.set(child)
    try:
        with pytest.raises(ToolError, match="sandbox is off"):
            await git.git_commit(message="dummy", files=["notes.txt"])
    finally:
        current_tool_context.reset(token)
    assert host_runs == []


async def test_other_file_writers_keep_the_confinement(
    sandbox_off, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway.config import ImageGenerationConfig
    from agentos.skills.loader import SkillLoader
    from agentos.tools.builtin import media, skill_tools, web

    monkeypatch.chdir(tmp_path)
    no_sandbox = _sandboxed_child(tmp_path, sandboxed=True)
    homeless_lockdown = _sandboxed_child(None, workspace_lockdown=True)
    globbed = _sandboxed_child(tmp_path, write_deny_globs=("*.env",))

    def _as(ctx: ToolContext, fn: Any, *args: Any) -> Any:
        token = current_tool_context.set(ctx)
        try:
            return fn(*args)
        finally:
            current_tool_context.reset(token)

    # http_request's response body under .fetch/
    for ctx, refusal in (
        (no_sandbox, "sandbox is off"),
        (homeless_lockdown, "workspace lockdown"),
        (globbed, "write deny policy"),
    ):
        with pytest.raises(ToolError, match=refusal):
            _as(ctx, web._save_http_response_body, b"TOKEN=dummy", "app.env")
    assert not (tmp_path / ".fetch").exists()

    # image_generate: refused before the provider is even called.
    async def _never(**_kwargs: Any) -> Any:
        raise AssertionError("generated an image")

    monkeypatch.setattr(media, "generate_with_fallbacks", _never)
    config = ImageGenerationConfig(enabled=True, primary="openrouter/dummy-image-model")
    config.providers.openrouter.api_key = "sk-or-dummy"
    media.configure_image_generation(config)
    try:
        for ctx in (no_sandbox, homeless_lockdown):
            token = current_tool_context.set(ctx)
            try:
                with pytest.raises(ToolError, match="sandbox is off|workspace lockdown"):
                    await media.image_generate(prompt="a dummy", filename="out.png")
            finally:
                current_tool_context.reset(token)
    finally:
        media.configure_image_generation(None)

    # skill_create writes the skill directory.
    previous_loader = skill_tools._loader
    skill_tools.create_skill_tools(
        SkillLoader(
            bundled_dir=tmp_path / "bundled",
            workspace_dir=tmp_path / "skills",
            managed_dir=tmp_path / "managed",
            personal_agents_dir=tmp_path / "personal",
            project_agents_dir=tmp_path / "project",
            snapshot_path=tmp_path / "skills.snapshot.json",
        )
    )
    try:
        create = get_default_registry().get("skill_create")
        assert create is not None
        for ctx in (no_sandbox, homeless_lockdown):
            token = current_tool_context.set(ctx)
            try:
                with pytest.raises(ToolError, match="sandbox is off|workspace lockdown"):
                    await create.handler(name="dummy-skill", description="d", content="c")
            finally:
                current_tool_context.reset(token)
    finally:
        skill_tools._loader = previous_loader
    assert not (tmp_path / "skills" / "dummy-skill").exists()


async def test_a_refused_write_spends_no_request_or_provider_call(
    sandbox_off, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.builtin import media, web

    monkeypatch.chdir(tmp_path)
    no_sandbox = _sandboxed_child(tmp_path, sandboxed=True)
    homeless_lockdown = _sandboxed_child(None, workspace_lockdown=True)
    globbed = _sandboxed_child(tmp_path, write_deny_globs=("*.env", "*.mp3"))

    def _no_request(**_kwargs: Any) -> Any:
        raise AssertionError("sent the request")

    def _no_provider(_config: Any) -> Any:
        raise AssertionError("called the audio provider")

    monkeypatch.setattr(web, "ssrf_guarded_client", _no_request)
    monkeypatch.setattr(media, "_resolve_audio_config", lambda: SimpleNamespace())
    monkeypatch.setattr(media, "_audio_configured", lambda _config: True)
    monkeypatch.setattr(media, "_audio_provider_config", lambda _config: SimpleNamespace())
    monkeypatch.setattr(media, "_elevenlabs_provider", _no_provider)
    consent = {"consent": True}
    calls = (
        lambda: web.http_request(url="https://example.com/x", output_path="app.env"),
        lambda: media.tts(text="hello", voice="dummy-voice", output_path="speech.mp3"),
        lambda: media.music_generate(prompt="a tune", output_path="tune.mp3"),
        lambda: media.song_generate(lyrics="la la", output_path="song.mp3"),
        lambda: media.dubbing_download(dubbing_id="d1", language_code="en", output_path="dub.mp3"),
        lambda: media.voice_convert(
            source_audio="missing.wav",
            target_voice="dummy-voice",
            output_path="voice.mp3",
            consent_metadata=consent,
        ),
    )
    for ctx, refusal in (
        (no_sandbox, "sandbox is off"),
        (homeless_lockdown, "workspace lockdown"),
        (globbed, "write deny policy"),
    ):
        token = current_tool_context.set(ctx)
        try:
            for call in calls:
                with pytest.raises(ToolError, match=refusal):
                    await call()
        finally:
            current_tool_context.reset(token)
    assert list(tmp_path.iterdir()) == []


async def test_a_requester_without_host_tools_is_refused_as_restricted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # agentos.acp.policy is part of this package, so there is no fallback:
    # the spawn check always goes through it and keeps its refusal labels.
    monkeypatch.setattr(acp_spawn, "get_harness", lambda _agent_id: object())
    acp = SimpleNamespace(
        enabled=True,
        allowed_agents=["*"],
        permission_mode="approve-reads",
        non_interactive_permissions="deny",
        agents={},
    )
    for ctx, reason in (
        (ToolContext(denied_tools={"exec_command"}), "restricted_requester"),
        (ToolContext(allowed_tools={"read_file"}), "restricted_requester"),
        (ToolContext(workspace_lockdown=True), "sandboxed_requester"),
    ):
        with pytest.raises(AcpAgentNotAllowedError) as refused:
            acp_spawn.check_spawn_allowed(acp, "claude", requester_ctx=ctx)
        assert refused.value.details["reason"] == reason, ctx
