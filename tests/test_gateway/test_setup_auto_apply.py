"""The operator's own setup requests apply at once; every other origin keeps the approval card.

The decision is the gateway's, from the turn's own context: who started the turn
(``OperatorOrigin``, set where the turn is admitted and dropped from every derived turn), and
whether the session runs with unrestricted authority.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.agents.registry import AgentRegistry
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.gateway import channel_dispatch
from agentos.gateway import setup_proposals as sp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, AgentSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AgentEntryConfig, GatewayConfig
from agentos.gateway.routing import (
    build_channel_route_envelope,
    build_cron_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
    without_operator_origin,
)
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc_sessions import _operator_origin
from agentos.gateway.setup_auto_apply import decide_auto_apply
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import setup as setup_tool
from agentos.tools.types import (
    CallerKind,
    OperatorOrigin,
    ToolAuthority,
    ToolContext,
    current_tool_context,
)

GROUP = {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"}
TEAM = [{"op": "team.create", "prefix": "research"}]
ROUTE = [*TEAM, {"op": "binding.add", "agent_id": "research-coordinator", "match": GROUP}]
CONSOLE = OperatorOrigin(surface="console", via="proof")


def _ctx(
    origin: OperatorOrigin | None = CONSOLE,
    *,
    caller: CallerKind = CallerKind.WEB,
    elevated: str | None = "bypass",
    agent_id: str = "main",
    **fields: Any,
) -> ToolContext:
    return ToolContext(
        caller_kind=caller,
        agent_id=agent_id,
        session_key=f"agent:{agent_id}:main",
        elevated=elevated,
        operator_origin=origin,
        **fields,
    )


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    writes: list[set[str]] = []
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config",
        lambda config, explicit_paths=None: writes.append(set(explicit_paths or ())),
    )
    # The process's sandbox is off unless a test turns it on.
    monkeypatch.setattr("agentos.gateway.setup_auto_apply.sandbox_enabled", lambda: False)
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig()
    notices: list[str] = []
    events: list[tuple[str, dict[str, Any]]] = []

    class _Sessions:
        async def inject_message(self, key: str, text: str, provenance: Any = None) -> bool:
            notices.append(text)
            return True

    service = sp.SetupProposalService(
        storage=storage,
        registry=AgentRegistry(cfg),
        session_manager=_Sessions(),
        emit=lambda name, payload: events.append((name, payload)),
        workspace_root=tmp_path / "workspaces",
    )
    setup_tool.set_setup_proposals(service)
    yield SimpleNamespace(
        service=service, cfg=cfg, writes=writes, notices=notices, events=events, storage=storage
    )
    setup_tool.set_setup_proposals(None)
    await storage.close()


async def _tool(ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
    token = current_tool_context.set(ctx)
    try:
        return json.loads(await setup_tool.propose_setup(**kwargs))
    finally:
        current_tool_context.reset(token)


async def _file(
    env: Any, ctx: ToolContext | None, changes: Any = ROUTE, agent: str = "main"
) -> dict[str, Any]:
    return await env.service.propose(
        summary="Set up a research team",
        changes=changes,
        agent_id=agent,
        session_key=f"agent:{agent}:main",
        caller_kind="web",
        tool_context=ctx,
    )


# ── The decision, origin by origin ───────────────────────────────────────────


@pytest.mark.parametrize(
    "origin,caller",
    [
        pytest.param(OperatorOrigin("console", "proof"), CallerKind.WEB, id="proved-console"),
        pytest.param(OperatorOrigin("console", "file"), CallerKind.WEB, id="console-file-secret"),
        pytest.param(OperatorOrigin("desktop", "desktop"), CallerKind.WEB, id="desktop"),
        pytest.param(OperatorOrigin("cli", "file"), CallerKind.CLI, id="cli-operator-path"),
    ],
)
async def test_a_proved_operator_turn_applies_at_once(env, origin, caller) -> None:
    view = await _file(env, _ctx(origin, caller=caller))

    assert view["status"] == "applied"
    assert view["auto"] == {"decision": "applied", "reason": "operator"}
    assert {e.id for e in env.cfg.agents} >= {"research-coordinator"}
    assert [b.agent_id for b in env.cfg.bindings] == ["research-coordinator"]
    assert view["decidedBy"]["surface"] == "auto"
    assert view["decidedBy"]["origin"] == origin.surface
    assert all(e.created_via == "agent_proposal" for e in env.cfg.agents)


async def test_an_auto_applied_proposal_posts_no_card_but_the_gateways_own_notice(env) -> None:
    view = await _file(env, _ctx())

    assert [name for name, _ in env.events] == [sp.EVENT_DECIDED]
    assert env.events[0][1]["proposal"]["id"] == view["id"]
    # The gateway announces the change in the requesting session, whatever the agent says.
    assert len(env.notices) == 1
    notice = env.notices[0]
    assert view["id"] in notice
    assert "applied at once" in notice
    assert "Undo" in notice
    assert "Set up a research team" not in notice, "agent-written text stays out of the notice"
    assert env.writes, "the same registry write as an approval"


async def test_a_failed_auto_apply_is_announced_too(env, monkeypatch) -> None:
    original = env.service._preview
    calls: list[int] = []

    async def preview(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:  # the dry run at apply time no longer works
            raise sp.SetupProposalError("invalid_operation", "gone")
        return await original(*args, **kwargs)

    monkeypatch.setattr(env.service, "_preview", preview)

    view = await _file(env, _ctx())

    assert view["status"] == "failed"
    assert len(env.notices) == 1
    assert "not applied" in env.notices[0]
    assert "gone" not in env.notices[0]


async def test_a_pending_proposal_posts_no_notice_in_the_transcript(env) -> None:
    await _file(env, None)

    assert env.notices == []


async def test_a_channel_dm_auto_apply_is_announced_in_that_chat_by_the_gateway(env) -> None:
    from agentos.channels.types import OutgoingMessage

    sent: list[OutgoingMessage] = []

    class _Adapter:
        async def send(self, message: OutgoingMessage) -> None:
            sent.append(message)

    entry = SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=["42"])
    cfg = SimpleNamespace(channels=SimpleNamespace(channels=[entry]))
    approvals = SetupChannelApprovals(
        config_getter=lambda: cfg, channel_getter=lambda name: _Adapter()
    )
    env.service.add_listener(approvals.on_event)
    origin = OperatorOrigin(
        "channel_dm", "setup_approvers", channel="tg", sender_id="42", reply_to="42"
    )

    view = await _file(env, _ctx(origin, caller=CallerKind.CHANNEL))
    await approvals.drain()

    assert view["status"] == "applied"
    assert len(sent) == 1
    assert sent[0].reply_to == "42"
    assert view["id"] in sent[0].content
    assert "Undo" in sent[0].content
    assert "Set up a research team" not in sent[0].content
    assert len(env.notices) == 1


async def test_a_console_auto_apply_sends_nothing_to_any_chat(env) -> None:
    sent: list[Any] = []

    class _Adapter:
        async def send(self, message: Any) -> None:
            sent.append(message)

    approvals = SetupChannelApprovals(
        config_getter=lambda: SimpleNamespace(channels=SimpleNamespace(channels=[])),
        channel_getter=lambda name: _Adapter(),
    )
    env.service.add_listener(approvals.on_event)

    await _file(env, _ctx())
    await approvals.drain()

    assert sent == []


async def test_the_apply_path_is_the_approval_path(env) -> None:
    pending = await _file(env, None)
    manual = await env.service.approve(
        pending["id"], content_hash=pending["contentHash"], decider=sp.Decider("c", "control")
    )
    for e in list(env.cfg.agents):
        env.cfg.agents.remove(e)
    env.cfg.bindings.clear()

    auto = await _file(env, _ctx())

    assert auto["result"]["applied"] == manual["result"]["applied"]
    assert auto["result"]["restartRequired"] == manual["result"]["restartRequired"]
    assert auto["result"]["restartReasons"] == manual["result"]["restartReasons"]


async def test_a_channel_approver_direct_message_applies_when_exec_is_unrestricted(env) -> None:
    origin = OperatorOrigin("channel_dm", "setup_approvers", channel="tg", sender_id="42")

    view = await _file(env, _ctx(origin, caller=CallerKind.CHANNEL))

    assert view["status"] == "applied"
    assert view["decidedBy"]["origin"] == "channel_dm"
    assert view["decidedBy"]["channel"] == "tg"
    assert view["decidedBy"]["senderId"] == "42"


async def test_a_channel_approver_dm_with_restricted_exec_waits(env) -> None:
    # A chat turn runs unattended: without /elevated bypass in that chat, exec asks first.
    origin = OperatorOrigin("channel_dm", "setup_approvers", channel="tg", sender_id="42")

    view = await _file(env, _ctx(origin, caller=CallerKind.CHANNEL, elevated=None))

    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "restricted"
    assert env.cfg.agents == []


@pytest.mark.parametrize(
    "ctx,reason",
    [
        pytest.param(None, "no_context", id="no-context"),
        pytest.param(_ctx(None), "not_operator", id="no-operator-origin"),
        pytest.param(
            _ctx(OperatorOrigin("console"), caller=CallerKind.CHANNEL),
            "caller_mismatch",
            id="console-origin-in-a-channel-envelope",
        ),
        pytest.param(
            _ctx(OperatorOrigin("channel_dm"), caller=CallerKind.WEB),
            "caller_mismatch",
            id="dm-origin-in-a-web-envelope",
        ),
    ],
)
async def test_other_origins_file_a_pending_proposal(env, ctx, reason) -> None:
    view = await _file(env, ctx)

    assert view["status"] == "pending"
    assert view["auto"]["reason"] == reason
    assert view["auto"]["reasonText"]
    assert env.cfg.agents == []
    assert [name for name, _ in env.events] == [sp.EVENT_CREATED]


async def test_auto_apply_never_keeps_approval_for_every_change(env) -> None:
    env.cfg.setup.auto_apply = "never"

    view = await _file(env, _ctx())

    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "disabled"
    assert env.cfg.agents == []


@pytest.mark.parametrize(
    "ctx",
    [
        pytest.param(_ctx(elevated=None), id="exec-needs-approval"),
        pytest.param(_ctx(elevated="on"), id="host-exec-with-approval"),
        pytest.param(_ctx(allowed_tools={"propose_setup"}), id="allowlist"),
        pytest.param(_ctx(tool_policy_restricted=True), id="tool-policy"),
        pytest.param(_ctx(denied_tools={"exec_command"}), id="exec-denied"),
        pytest.param(_ctx(workspace_lockdown=True), id="workspace-lockdown"),
        pytest.param(_ctx(workspace_write_deny_globs=["**/.env"]), id="write-deny-globs"),
        pytest.param(
            _ctx(authority_ceiling=ToolAuthority(restricted=True, elevated="full")),
            id="restricting-ceiling",
        ),
        pytest.param(
            _ctx(authority_ceiling=ToolAuthority(denied_tools=frozenset({"exec_command"}))),
            id="ceiling-denying-exec",
        ),
        pytest.param(
            _ctx(elevated="full", authority_ceiling=ToolAuthority(elevated="on")),
            id="ceiling-lowering-elevation",
        ),
    ],
)
async def test_a_restricted_session_waits_for_approval(env, ctx) -> None:
    view = await _file(env, ctx)

    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "restricted"
    assert env.cfg.agents == []


async def test_a_sandboxed_session_waits_for_approval(env, monkeypatch) -> None:
    monkeypatch.setattr("agentos.gateway.setup_auto_apply.sandbox_enabled", lambda: True)

    view = await _file(env, _ctx())

    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "restricted"


def test_the_default_console_context_is_unrestricted() -> None:
    """A gateway with a workspace builds every turn with ``workspace_strict`` on: that is the
    default, not a narrowing, and must not switch the feature off."""
    ctx = _ctx(workspace_strict=True, workspace_dir="/tmp/workspace")

    assert decide_auto_apply(ctx, mode="operator", requires_console=False, sandbox_on=False).apply


def test_full_elevation_and_bypass_are_both_unrestricted() -> None:
    for mode in ("bypass", "full"):
        assert decide_auto_apply(
            _ctx(elevated=mode), mode="operator", requires_console=False, sandbox_on=False
        ).apply


def test_an_unknown_sandbox_counts_as_on(monkeypatch) -> None:
    import agentos.sandbox.integration as integration
    from agentos.gateway import setup_auto_apply

    def boom() -> None:
        raise RuntimeError("no runtime")

    monkeypatch.setattr(integration, "get_runtime", boom)

    assert setup_auto_apply.sandbox_enabled() is True


# ── requiresConsole ──────────────────────────────────────────────────────────

SELF_ACCESS = [{"op": "agent.set", "agent_id": "ops", "skills": ["a"]}]


async def test_requires_console_stays_a_pending_card_by_default(env) -> None:
    env.cfg.agents.append(AgentEntryConfig(id="ops"))

    view = await _file(env, _ctx(agent_id="ops"), SELF_ACCESS, agent="ops")

    assert view["requiresConsole"] is True
    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "console_required"
    assert env.cfg.agents[-1].skills != ["a"]


async def test_widening_session_access_stays_pending_by_default(env) -> None:
    env.cfg.session_access.visibility = "self"
    changes = [{"op": "session_access.set", "visibility": "all"}]

    view = await _file(env, _ctx(), changes)

    assert view["requiresConsole"] is True
    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "console_required"


async def test_all_mode_applies_requires_console_from_a_proved_console_turn(env) -> None:
    env.cfg.setup.auto_apply = "all"
    env.cfg.agents.append(AgentEntryConfig(id="ops"))

    view = await _file(env, _ctx(agent_id="ops"), SELF_ACCESS, agent="ops")

    assert view["requiresConsole"] is True
    assert view["status"] == "applied"


async def test_all_mode_still_leaves_ordinary_changes_to_the_operator_rule(env) -> None:
    env.cfg.setup.auto_apply = "all"

    assert (await _file(env, _ctx(None)))["status"] == "pending"
    assert (await _file(env, _ctx()))["status"] == "applied"


async def test_requires_console_from_a_chat_dm_stays_pending(env) -> None:
    origin = OperatorOrigin("channel_dm", "setup_approvers", channel="tg", sender_id="42")

    env.cfg.setup.auto_apply = "all"
    env.cfg.agents.append(AgentEntryConfig(id="ops"))

    view = await _file(
        env, _ctx(origin, caller=CallerKind.CHANNEL, agent_id="ops"), SELF_ACCESS, agent="ops"
    )

    assert view["status"] == "pending"
    assert view["requiresConsole"] is True
    assert view["auto"]["reason"] == "console_required"


async def test_the_service_itself_refuses_a_dm_auto_decider_on_a_console_only_proposal(env) -> None:
    env.cfg.agents.append(AgentEntryConfig(id="ops"))
    pending = await _file(env, None, SELF_ACCESS, agent="ops")
    decider = sp.Decider(conn_id="auto:channel_dm", surface="auto", origin="channel_dm")

    with pytest.raises(sp.SetupProposalError) as err:
        await env.service.approve(
            pending["id"], content_hash=pending["contentHash"], decider=decider
        )

    assert err.value.code == "console_required"


# ── What reaches the agent ───────────────────────────────────────────────────


async def test_the_tool_reports_an_applied_change_with_its_undo(env) -> None:
    reply = await _tool(_ctx(), summary="Set up a research team", changes=ROUTE)

    assert reply["status"] == "applied"
    assert reply["applied"] is True
    assert reply["proposal_id"].startswith("sp_")
    assert reply["restart_required"] is True
    assert "added agents.research-coordinator" in reply["changes"]
    assert reply["undo"]["how"].endswith("proposal_id")
    assert "undo" in reply["instruction"].lower()
    assert "restart" in reply["instruction"]


async def test_the_tool_reports_a_waiting_change_and_where_to_approve(env) -> None:
    reply = await _tool(_ctx(None), summary="Set up a research team", changes=ROUTE)

    assert reply["status"] == "pending"
    assert reply["applied"] is False
    assert reply["waiting_because"]
    assert reply["approve_in"][0] == "console"
    assert "console" in reply["instruction"]
    assert "never ask" in reply["instruction"].lower()


async def test_the_tool_reports_a_change_that_could_not_be_applied(env, monkeypatch) -> None:
    async def stale(*args: Any, **kwargs: Any) -> Any:
        raise sp.SetupProposalError("stale_revision", sp.STALE_MESSAGE)

    monkeypatch.setattr(env.service, "_verified_preview", stale)

    reply = await _tool(_ctx(), summary="Set up a research team", changes=ROUTE)

    assert reply["status"] == "failed"
    assert reply["applied"] is False
    assert "Nothing changed" in reply["instruction"]
    assert env.cfg.agents == []


async def test_the_agent_cannot_pass_the_decision_in(env) -> None:
    # The tool takes no origin, mode or surface: only the turn's own context decides.
    with pytest.raises(TypeError):
        await _tool(_ctx(None), summary="x", changes=ROUTE, operator=True)  # type: ignore[call-arg]


# ── Where the origin is set ──────────────────────────────────────────────────


def _rpc(binding: AgentBinding | None, via: str | None, surface=ConnectionSurface.CONTROL):
    access = AccessContext(
        surface=surface,
        admitted=True,
        credential_verified=True,
        agent=binding,
        operator_via=via,
    )
    return RpcContext(conn_id="c1", access=access)


@pytest.mark.parametrize(
    "via,hint,surface",
    [
        ("desktop", {}, "desktop"),
        ("proof", {}, "console"),
        ("file", {}, "console"),
        ("file", {"caller_kind": "cli"}, "cli"),
        ("remote", {}, "console"),
    ],
)
def test_a_proved_connection_is_the_operator(via, hint, surface) -> None:
    origin = _operator_origin(_rpc(None, via), hint)

    assert origin is not None
    assert origin.surface == surface
    assert origin.via == via


@pytest.mark.parametrize(
    "ctx",
    [
        pytest.param(_rpc(AgentBinding(via="unbound"), None), id="unbound-console"),
        pytest.param(
            _rpc(AgentBinding(via="token", agent_id="main", session_key="agent:main:x"), None),
            id="agent-token",
        ),
        pytest.param(_rpc(AgentBinding(via="process"), None), id="agent-process"),
        pytest.param(
            _rpc(AgentBinding(via="window", session_key="agent:main:x"), None), id="exec-window"
        ),
        pytest.param(_rpc(None, None), id="admitted-but-proved-nothing"),
        pytest.param(_rpc(None, "proof", ConnectionSurface.CHANNEL), id="channel-surface"),
        pytest.param(
            _rpc(AgentBinding(via="window"), "proof"), id="a-binding-outranks-a-stale-proof"
        ),
    ],
)
def test_an_unproved_or_agent_connection_is_not_the_operator(ctx) -> None:
    assert _operator_origin(ctx, {"caller_kind": "web", "_claims": "operator"}) is None


def test_a_connection_that_presents_a_proof_next_to_an_agent_token_is_the_agents() -> None:
    surface = AgentSurface()
    proof = surface.proofs.mint("Test")
    token = surface.mint_token("agent:main:x", "main")
    access = AccessContext(ConnectionSurface.CONTROL, True, True)

    attached = surface.attach(access, {"agentToken": token, "operatorProof": proof})

    assert attached.agent is not None
    assert attached.operator_via is None
    assert _operator_origin(_rpc(attached.agent, attached.operator_via), {}) is None


def test_the_origin_reaches_the_tool_context_of_a_direct_turn_only() -> None:
    envelope = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    envelope.runtime_state.operator_origin = CONSOLE

    assert tool_context_from_envelope(envelope).operator_origin == CONSOLE
    assert tool_context_from_envelope(without_operator_origin(envelope)).operator_origin is None
    assert envelope.runtime_state.operator_origin == CONSOLE


def test_cron_and_subagent_envelopes_never_carry_an_origin() -> None:
    sub = build_subagent_route_envelope(
        session_key="agent:main:subagent:1", parent_session_key="agent:main:main", run_id="r1"
    )
    sub.runtime_state.operator_origin = CONSOLE  # even if something set it, the kind refuses
    assert tool_context_from_envelope(sub).operator_origin is None

    job = SimpleNamespace(id="j1", name="job", payload={}, tool_policy=None, delivery=None)
    cron = build_cron_route_envelope(job, session_key="agent:main:cron:1", agent_id="main")
    cron.runtime_state.operator_origin = CONSOLE
    assert tool_context_from_envelope(cron).operator_origin is None


def _runtime_capturing_send() -> tuple[TaskRuntime, list[Any]]:
    captured: list[Any] = []
    runtime = TaskRuntime.__new__(TaskRuntime)
    runtime._last_envelope_by_session = {}

    async def _enqueue(envelope: Any, _message: str, **_kwargs: Any) -> Any:
        captured.append(envelope)
        return SimpleNamespace(task_id="t-1")

    runtime.enqueue = _enqueue  # type: ignore[method-assign]
    return runtime, captured


@pytest.mark.parametrize(
    "send_kwargs",
    [
        pytest.param({}, id="wake-or-goal-continuation-with-the-cached-route"),
        pytest.param({"provenance": {"kind": "goal_continuation"}}, id="goal-provenance"),
        pytest.param(
            {"authority": ToolAuthority(caller_kind="web", elevated="full")}, id="sessions-send"
        ),
    ],
)
async def test_a_turn_the_runtime_queues_is_never_the_operators_own(send_kwargs) -> None:
    runtime, captured = _runtime_capturing_send()
    cached = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    cached.runtime_state.operator_origin = CONSOLE
    runtime._last_envelope_by_session["agent:main:main"] = cached

    await runtime.send("agent:main:main", "wake", **send_kwargs)

    queued = captured[0]
    assert queued.runtime_state.operator_origin is None
    assert tool_context_from_envelope(queued).operator_origin is None
    # The operator's own envelope is untouched: their next message still carries it.
    assert cached.runtime_state.operator_origin == CONSOLE


async def test_a_queued_turn_does_not_auto_apply_end_to_end(env) -> None:
    runtime, captured = _runtime_capturing_send()
    cached = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    cached.runtime_state.operator_origin = CONSOLE
    runtime._last_envelope_by_session["agent:main:main"] = cached
    await runtime.send(
        "agent:main:main", "from another session", authority=ToolAuthority(caller_kind="web")
    )
    queued_ctx = replace(tool_context_from_envelope(captured[0]), elevated="bypass")

    view = await _file(env, queued_ctx)

    assert view["status"] == "pending"
    assert view["auto"]["reason"] == "not_operator"


# ── Channel direct messages ──────────────────────────────────────────────────


class _Channel:
    name = "tg"


def _install_approvers(monkeypatch, approvers: list[str]) -> None:
    entry = SimpleNamespace(name="tg", type="telegram", enabled=True, setup_approvers=approvers)
    config = SimpleNamespace(channels=SimpleNamespace(channels=[entry]))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )


def _dm(sender: str, *, is_group: Any = False, key: str = "agent:main:tg:direct:42"):
    # A Telegram private chat with the sender proves a one-to-one DM.
    metadata = {"is_group": is_group, DIRECT_1TO1_METADATA_KEY: is_group is False}
    msg = IncomingMessage(sender_id=sender, channel_id=sender, content="hi", metadata=metadata)
    return msg, key


def _marked(monkeypatch, msg: IncomingMessage, key: str) -> OperatorOrigin | None:
    envelope = build_channel_route_envelope(msg, session_key=key, session_prefix="tg")
    channel_dispatch._mark_operator_dm(_Channel(), msg, key, envelope)
    return envelope.runtime_state.operator_origin


def test_an_approvers_direct_message_is_marked(monkeypatch) -> None:
    _install_approvers(monkeypatch, ["42"])
    msg, key = _dm("42")

    origin = _marked(monkeypatch, msg, key)

    assert origin == OperatorOrigin(
        "channel_dm",
        "setup_approvers",
        channel="tg",
        sender_id="42",
        reply_to="42",
        verified_sender=True,
    )


@pytest.mark.parametrize(
    "sender,is_group,key",
    [
        pytest.param("42", True, "agent:main:tg:group:-100", id="group-chat"),
        pytest.param("42", False, "agent:main:tg:group:-100", id="group-session-key"),
        pytest.param("42", None, "agent:main:tg:direct:42", id="no-dm-signal"),
        pytest.param("99", False, "agent:main:tg:direct:99", id="not-an-approver"),
    ],
)
def test_a_group_or_a_stranger_is_not_the_operator(monkeypatch, sender, is_group, key) -> None:
    _install_approvers(monkeypatch, ["42"])
    msg, _ = _dm(sender, is_group=is_group)

    assert _marked(monkeypatch, msg, key) is None


def test_a_channel_with_no_approvers_marks_nothing(monkeypatch) -> None:
    _install_approvers(monkeypatch, [])
    msg, key = _dm("42")

    assert _marked(monkeypatch, msg, key) is None


def test_the_mention_gate_marks_only_an_admitted_message(monkeypatch) -> None:
    _install_approvers(monkeypatch, ["42"])
    msg, key = _dm("42")

    class _Closed(_Channel):
        def evaluate_access(self, *a: Any, **k: Any) -> Any:
            return SimpleNamespace(admit=False, reason="denied")

    class _Open(_Channel):
        def evaluate_access(self, *a: Any, **k: Any) -> Any:
            return SimpleNamespace(admit=True, admission=None, admission_validator=None)

    denied = build_channel_route_envelope(msg, session_key=key, session_prefix="tg")
    assert channel_dispatch._should_skip_unmentioned(_Closed(), msg, key, denied) is True
    assert denied.runtime_state.operator_origin is None

    admitted = build_channel_route_envelope(msg, session_key=key, session_prefix="tg")
    assert channel_dispatch._should_skip_unmentioned(_Open(), msg, key, admitted) is False
    assert admitted.runtime_state.operator_origin is not None


# ── Steering ─────────────────────────────────────────────────────────────────


class _Running:
    def __init__(self, admits: bool) -> None:
        self._admits = admits

    def accepts_steering(self, key: str) -> bool:
        return True

    def running_turn_admits(self, key: str, sender: Any) -> bool:
        return self._admits


def test_only_the_operator_steers_a_turn_of_other_standing() -> None:
    from agentos.gateway.rpc_sessions import STEER_FALLBACK_OPERATOR_TURN, _steer_fallback_reason

    operator = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    operator.runtime_state.operator_origin = CONSOLE
    other = build_web_route_envelope(session_key="agent:main:main", conn_id="c2")

    def reason(runtime: Any, sender: Any) -> str | None:
        return _steer_fallback_reason(
            runtime,
            "agent:main:main",
            requested_mode="steer",
            has_attachments=False,
            sender=sender,
        )

    assert reason(_Running(False), operator) is None
    assert reason(_Running(False), other) == STEER_FALLBACK_OPERATOR_TURN
    # A turn of the sender's own standing takes its steering, as before.
    assert reason(_Running(True), other) is None


def test_the_runtime_admits_steering_only_from_a_sender_of_the_same_standing() -> None:
    from agentos.tools.authority import AUTHORITY_METADATA_KEY, authority_to_metadata
    from agentos.tools.types import ToolAuthority

    runtime = TaskRuntime.__new__(TaskRuntime)
    running = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    runtime._running_by_session = {"agent:main:main": SimpleNamespace(envelope=running)}
    sender = build_web_route_envelope(session_key="agent:main:main", conn_id="c2")

    assert runtime.running_turn_admits("agent:main:main", sender) is True
    assert runtime.running_turn_admits("agent:main:other", sender) is False
    running.runtime_state.operator_origin = CONSOLE
    assert runtime.running_turn_admits("agent:main:main", sender) is False
    running.runtime_state.operator_origin = None
    sender.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(
        ToolAuthority(caller_kind="device_session", elevated="full")
    )
    assert runtime.running_turn_admits("agent:main:main", sender) is False


# ── A queued turn must not inherit the sender's tool context ─────────────────


async def test_a_turn_queued_from_a_tool_call_does_not_inherit_the_senders_tool_context() -> None:
    """``sessions_send`` creates the queued turn's task inside the sender's tool call.

    Tool dispatch prefers the context variable over the turn's own context, so a task that
    inherited the operator's would run (and file proposals) as the operator.
    """
    import asyncio

    from tests.test_gateway.test_task_runtime_terminal_cleanup import _make_runtime

    seen: list[Any] = []

    async def handler(run: Any) -> None:
        seen.append(current_tool_context.get())

    runtime = _make_runtime(handler)
    operators = _ctx(CONSOLE)
    token = current_tool_context.set(operators)  # the sender is inside its own tool call
    try:
        envelope = build_web_route_envelope(session_key="agent:main:webchat:other", conn_id="c1")
        await runtime.enqueue(envelope, "queued from a tool")
        await asyncio.sleep(0.2)
    finally:
        current_tool_context.reset(token)

    assert seen == [None]
