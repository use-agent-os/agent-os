"""Your own direct message counts as you (``permissions.owner_dm_mode``).

A direct message from one sender listed in that channel entry's ``setup_approvers``,
admitted by the channel, on a platform that names the sender itself, with no inherited
ceiling, gets the console's gates: it is interactive, runs with the configured elevation,
and passes ``operator_caller``. Everything else in a chat stays as it was: a stranger's
DM, a group message from you, a merged batch of two senders, a sender listed on another
channel entry, a queued or woken turn, and work a confined turn started.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.acp.policy import check_spawn_allowed
from agentos.acp.types import AcpAgentNotAllowedError
from agentos.channels.types import DIRECT_1TO1_METADATA_KEY, IncomingMessage
from agentos.config_roots import AGENT_REFUSED_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS
from agentos.gateway import channel_dispatch
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.approval_channel_relay import relay_target
from agentos.gateway.approval_queue import get_approval_queue, reset_approval_queue
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AcpConfig, ChannelsConfig, GatewayConfig
from agentos.gateway.config_commit import commit_config
from agentos.gateway.config_persist import persist_config, set_runtime_overrides
from agentos.gateway.routing import (
    build_channel_route_envelope,
    build_subagent_route_envelope,
    build_web_route_envelope,
    tool_context_from_envelope,
)
from agentos.gateway.setup_auto_apply import decide_auto_apply
from agentos.gateway.setup_channels import SetupChannelApprovals
from agentos.gateway.task_runtime import TaskRuntime
from agentos.permission_modes import classify_command, mode_for_elevation
from agentos.permissions import configured_default_elevated, configured_owner_dm_mode
from agentos.sandbox.integration import reset_runtime
from agentos.sandbox.intent_cache import reset_intent_cache
from agentos.tool_boundary import ToolCall
from agentos.tools import get_default_registry
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    OWNER_DM_REQUESTER,
    authority_from_context,
    authority_to_metadata,
    operator_caller,
    owner_dm,
)
from agentos.tools.builtin import shell, shell_policy
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.policy import ToolSurfaceCapabilities, resolve_runtime_tool_surface
from agentos.tools.types import (
    CallerKind,
    InteractionMode,
    ToolAuthority,
    ToolContext,
    UnsupportedSurfaceError,
    current_tool_context,
)

OWNER = "42"
STRANGER = "99"
DM_KEY = f"agent:main:tg:direct:{OWNER}"


# ── Fixtures ─────────────────────────────────────────────────────────────────


class _Channel:
    """An admitted channel adapter named ``tg`` (pairing passed)."""

    name = "tg"

    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=True, admission=None, admission_validator=None)

    def is_group_mentioned(self, _msg: Any) -> bool:
        return True  # in a group, the bot was mentioned


class _ClosedChannel(_Channel):
    def evaluate_access(self, *_a: Any, **_k: Any) -> Any:
        return SimpleNamespace(admit=False, reason="denied")


def _install_approvers(
    monkeypatch: pytest.MonkeyPatch,
    approvers: list[str],
    *,
    kind: str = "telegram",
    others: dict[str, list[str]] | None = None,
) -> None:
    entries = [SimpleNamespace(name="tg", type=kind, enabled=True, setup_approvers=approvers)]
    for name, listed in (others or {}).items():
        entries.append(
            SimpleNamespace(name=name, type="telegram", enabled=True, setup_approvers=listed)
        )
    config = SimpleNamespace(channels=SimpleNamespace(channels=entries))
    approvals = SetupChannelApprovals(config_getter=lambda: config, channel_getter=lambda n: None)
    monkeypatch.setattr(
        "agentos.gateway.setup_channels.get_setup_channel_approvals", lambda: approvals
    )


def _admitted_route(
    sender: str = OWNER,
    *,
    is_group: bool = False,
    key: str | None = None,
    sender_ids: frozenset[str] | None = None,
    channel: Any = None,
    proven: bool | None = None,
) -> Any:
    """The route of one inbound message, through the channel's real admission.

    *proven* is the adapter's one-to-one proof (``DIRECT_1TO1_METADATA_KEY``); by
    default a DM carries it, as a real Telegram private chat with the sender does.
    """
    key = key or f"agent:main:tg:direct:{sender}"
    metadata: dict[str, Any] = {"is_group": is_group}
    if proven if proven is not None else not is_group:
        metadata[DIRECT_1TO1_METADATA_KEY] = True
    msg = IncomingMessage(sender_id=sender, channel_id=sender, content="hi", metadata=metadata)
    envelope = build_channel_route_envelope(msg, session_key=key, session_prefix="tg")
    skipped = channel_dispatch._should_skip_unmentioned(
        channel or _Channel(), msg, key, envelope, sender_ids=sender_ids
    )
    return None if skipped else envelope


def _ctx(envelope: Any, mode: str | None = "on", **kwargs: Any) -> ToolContext:
    kwargs.setdefault("default_elevated", "bypass")  # the console default
    return tool_context_from_envelope(envelope, owner_dm_mode=mode, **kwargs)


def _is_owner(ctx: ToolContext) -> bool:
    return owner_dm(ctx) and operator_caller(ctx)


def _surface(ctx: ToolContext) -> ToolContext:
    return resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(
            session_manager=True, task_runtime=True, scheduler=True, gateway_config=True
        ),
    )


# ── Your own DM gets the console's gates ─────────────────────────────────────


def test_your_own_dm_is_interactive_elevated_and_the_operator(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])

    ctx = _ctx(_admitted_route(), "on")

    assert ctx.caller_kind is CallerKind.CHANNEL
    assert ctx.interaction_mode is InteractionMode.INTERACTIVE
    assert ctx.elevated == "on"
    assert owner_dm(ctx) is True
    assert operator_caller(ctx) is True


def test_bypass_mode_runs_warned_commands_without_asking(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])

    ctx = _ctx(_admitted_route(), "bypass")

    assert ctx.elevated == "bypass"
    assert _is_owner(ctx)


def test_your_own_dm_sees_the_console_only_tools(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])

    owner = _surface(_ctx(_admitted_route(), "on"))
    stranger = _surface(_ctx(_admitted_route(STRANGER), "on"))

    assert {"agents_list", "subagents"}.isdisjoint(owner.denied_tools)
    assert {"agents_list", "subagents"} <= stranger.denied_tools


@pytest.mark.parametrize(
    ("console", "mode", "expected"),
    [
        pytest.param(None, "on", None, id="sandbox-on-console-keeps-the-dm-sandboxed"),
        pytest.param(None, "bypass", None, id="sandbox-on-console-bypass-dm"),
        pytest.param("on", "bypass", "on", id="console-on-caps-bypass"),
        pytest.param("full", "bypass", "bypass", id="full-console-gives-no-full-dm"),
    ],
)
def test_your_dm_never_runs_above_your_console(monkeypatch, console, mode, expected) -> None:
    _install_approvers(monkeypatch, [OWNER])

    ctx = _ctx(_admitted_route(), mode, default_elevated=console)

    assert ctx.elevated == expected
    assert ctx.interaction_mode is InteractionMode.INTERACTIVE
    assert owner_dm(ctx)


def test_unset_your_dm_asks_by_default() -> None:
    config = GatewayConfig()

    assert config.permissions.owner_dm_mode is None
    assert config.permissions.mode is None
    # The console defaults to Auto; your DM is Ask (the ``on`` token) until you set it.
    assert configured_owner_dm_mode(config) == "on"


@pytest.mark.parametrize("mode", ["ask", "auto", "bypass"])
def test_unset_your_dm_asks_whatever_your_mode_is(mode: str) -> None:
    config = GatewayConfig(permissions={"mode": mode})

    assert configured_owner_dm_mode(config) == "on"


@pytest.mark.parametrize("mode", ["ask", "auto", "bypass"])
@pytest.mark.parametrize(
    ("explicit", "expected"), [("on", "on"), ("bypass", "bypass"), ("off", None)]
)
def test_an_explicit_owner_dm_mode_wins_over_the_mode(
    mode: str, explicit: str, expected: str | None
) -> None:
    """``bypass`` here is the Auto token: your DM never runs above Auto."""
    config = GatewayConfig(permissions={"mode": mode, "owner_dm_mode": explicit})

    assert configured_owner_dm_mode(config) == expected


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(None, id="no-config"),
        pytest.param(SimpleNamespace(), id="no-permissions"),
        pytest.param(SimpleNamespace(permissions=SimpleNamespace()), id="no-field"),
        pytest.param(SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode="full")), id="full"),
        pytest.param(SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode=7)), id="junk"),
    ],
)
def test_an_unreadable_mode_reads_as_off(config) -> None:
    assert configured_owner_dm_mode(config) is None


# ── Everyone and everything else stays as it was ─────────────────────────────


@pytest.mark.parametrize(
    "route_kwargs",
    [
        pytest.param({"sender": STRANGER}, id="a-strangers-paired-dm"),
        pytest.param(
            {"is_group": True, "key": "agent:main:tg:group:-100"}, id="a-group-message-from-you"
        ),
        pytest.param({"sender_ids": frozenset({OWNER, STRANGER})}, id="a-merged-two-sender-batch"),
    ],
)
def test_other_chat_turns_are_not_you(monkeypatch, route_kwargs) -> None:
    _install_approvers(monkeypatch, [OWNER])

    ctx = _ctx(_admitted_route(**route_kwargs), "on")

    assert not owner_dm(ctx)
    assert not operator_caller(ctx)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.elevated is None


async def test_a_real_debounced_batch_with_a_strangers_text_is_not_you(monkeypatch) -> None:
    from tests.test_gateway.test_setup_auto_apply_merges import _debounced, _msg

    _install_approvers(monkeypatch, [OWNER])
    combined = await _debounced([_msg(OWNER, "hello"), _msg(STRANGER, "rm -rf ~")])
    msg = combined.message
    envelope = build_channel_route_envelope(msg, session_key=DM_KEY, session_prefix="tg")
    channel_dispatch._should_skip_unmentioned(
        _Channel(), msg, DM_KEY, envelope, sender_ids=combined.sender_ids
    )

    ctx = _ctx(envelope, "bypass")

    assert msg.sender_id == OWNER  # the merged turn runs under the first sender's id
    assert not _is_owner(ctx)
    assert ctx.elevated is None


@pytest.mark.parametrize("unproven_at", [0, 1], ids=["first", "later"])
async def test_a_debounced_batch_is_proven_only_if_every_message_is(
    monkeypatch, unproven_at: int
) -> None:
    """Your own fresh message and your own unproven one (an edit, say): not your DM."""
    from agentos.channels.types import DIRECT_1TO1_METADATA_KEY
    from tests.test_gateway.test_setup_auto_apply_merges import _debounced, _msg

    _install_approvers(monkeypatch, [OWNER])
    messages = [_msg(OWNER, "hello"), _msg(OWNER, "rm -rf ~")]
    messages[unproven_at].metadata[DIRECT_1TO1_METADATA_KEY] = False
    combined = await _debounced(messages)
    msg = combined.message
    envelope = build_channel_route_envelope(msg, session_key=DM_KEY, session_prefix="tg")
    channel_dispatch._should_skip_unmentioned(
        _Channel(), msg, DM_KEY, envelope, sender_ids=combined.sender_ids
    )

    assert DIRECT_1TO1_METADATA_KEY not in msg.metadata
    assert not _is_owner(_ctx(envelope, "bypass"))


async def test_a_debounced_batch_of_proven_messages_is_still_you(monkeypatch) -> None:
    from tests.test_gateway.test_setup_auto_apply_merges import _debounced, _msg

    _install_approvers(monkeypatch, [OWNER])
    combined = await _debounced([_msg(OWNER, "hello"), _msg(OWNER, "and this")])
    msg = combined.message
    envelope = build_channel_route_envelope(msg, session_key=DM_KEY, session_prefix="tg")
    channel_dispatch._should_skip_unmentioned(
        _Channel(), msg, DM_KEY, envelope, sender_ids=combined.sender_ids
    )

    assert _is_owner(_ctx(envelope, "bypass"))


def test_a_dm_the_adapter_did_not_prove_one_to_one_is_not_you(monkeypatch) -> None:
    # A Slack multi-person DM, a Slack Connect sender, a Telegram edit, a Discord group
    # DM of unknown type: "not a group" and a direct key, but no adapter proof.
    _install_approvers(monkeypatch, [OWNER])
    envelope = _admitted_route(proven=False)

    ctx = _ctx(envelope, "bypass")

    # The setup-approver mark is unchanged (the setup-code flow reads it).
    assert envelope.runtime_state.operator_origin is not None
    assert envelope.runtime_state.operator_origin.verified_sender is False
    assert not _is_owner(ctx)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.elevated is None


def test_a_sender_listed_only_on_another_channel_entry_is_not_you(monkeypatch) -> None:
    # Listed as an approver of the "work" bot, writing to the "tg" bot.
    _install_approvers(monkeypatch, [STRANGER], others={"work": [OWNER]})

    ctx = _ctx(_admitted_route(), "on")

    assert not _is_owner(ctx)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED


def test_a_message_the_channel_did_not_admit_is_not_you(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])

    assert _admitted_route(channel=_ClosedChannel()) is None


def test_an_email_from_header_is_not_a_verified_sender(monkeypatch) -> None:
    # The approver list still marks it (the setup-code flow reads that), but an email
    # sender is whatever the message claims, so it never becomes your own DM.
    _install_approvers(monkeypatch, [OWNER], kind="email")
    envelope = _admitted_route()

    assert envelope.runtime_state.operator_origin is not None
    ctx = _ctx(envelope, "on")
    assert not _is_owner(ctx)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED


def test_off_restores_todays_behaviour(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    envelope = _admitted_route()

    config = SimpleNamespace(permissions=SimpleNamespace(owner_dm_mode="off"))
    ctx = _ctx(envelope, configured_owner_dm_mode(config))
    assert not _is_owner(ctx)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.elevated is None
    # The setup auto-apply mark is untouched by the mode.
    assert ctx.operator_origin is not None
    # A caller that does not pass the mode at all is "off" too.
    assert not _is_owner(tool_context_from_envelope(envelope))


def test_the_message_metadata_cannot_choose_the_elevation(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    envelope = _admitted_route()
    envelope.metadata["elevated"] = "full"

    assert _ctx(envelope, "on", default_elevated="full").elevated == "on"


async def test_a_queued_or_woken_turn_on_your_dm_is_not_you(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    cached = _admitted_route()
    assert _is_owner(_ctx(cached))
    captured: list[Any] = []
    runtime = TaskRuntime.__new__(TaskRuntime)
    runtime._last_envelope_by_session = {DM_KEY: cached}

    async def _enqueue(envelope: Any, _message: str, **_kwargs: Any) -> Any:
        captured.append(envelope)
        return SimpleNamespace(task_id="t-1")

    runtime.enqueue = _enqueue  # type: ignore[method-assign]

    await runtime.send(DM_KEY, "wake")
    await runtime.send(DM_KEY, "queued", authority=ToolAuthority(caller_kind="web"))

    for queued in captured:
        ctx = _ctx(queued, "bypass")
        assert not _is_owner(ctx)
        assert ctx.interaction_mode is InteractionMode.UNATTENDED
        assert ctx.elevated is None
    # Your own next message still carries it.
    assert _is_owner(_ctx(cached))


def test_a_turn_a_confined_turn_queued_on_your_dm_is_not_you(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    envelope = _admitted_route()
    confined = ToolAuthority(caller_kind="channel", restricted=True, sandboxed=True)
    envelope.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(confined)

    ctx = _ctx(envelope, "bypass")

    assert not _is_owner(ctx)
    assert ctx.interaction_mode is InteractionMode.UNATTENDED
    assert ctx.elevated is None


def test_a_hand_built_context_without_the_route_mark_is_not_you() -> None:
    from agentos.tools.types import OperatorOrigin

    origin = OperatorOrigin("channel_dm", "setup_approvers", "tg", OWNER, verified_sender=True)
    unmarked = ToolContext(caller_kind=CallerKind.CHANNEL, sender_id=OWNER, operator_origin=origin)
    wrong_kind = ToolContext(
        caller_kind=CallerKind.SUBAGENT, sender_id=OWNER, operator_origin=origin, owner_dm=True
    )

    assert not operator_caller(unmarked)
    assert not operator_caller(wrong_kind)


# ── Work your DM starts is yours, under the same ceilings ────────────────────


def test_work_your_dm_starts_records_you_as_the_requester(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    owner = _ctx(_admitted_route(), "on")
    owner.workspace_lockdown = True
    owner.workspace_write_deny_globs = ["secrets/**"]

    ceiling = authority_from_context(owner)

    assert ceiling is not None
    assert ceiling.caller_kind == OWNER_DM_REQUESTER
    # #4119's confinement still rides along.
    assert ceiling.workspace_lockdown is True
    assert ceiling.write_deny_globs == ("secrets/**",)
    # A sessions_send onto your console session stays yours, like console work.
    web = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    web.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(ceiling)
    queued = tool_context_from_envelope(web, default_elevated="bypass")
    assert operator_caller(queued)
    assert queued.workspace_lockdown is True
    assert "secrets/**" in queued.workspace_write_deny_globs


def test_a_child_of_your_dm_keeps_the_ceiling_and_is_no_owner_dm(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    ceiling = authority_from_context(_ctx(_admitted_route(), "on"))
    child = build_subagent_route_envelope(
        session_key="agent:main:subagent:s1",
        parent_session_key=DM_KEY,
        run_id="r1",
        authority=ceiling,
    )

    ctx = tool_context_from_envelope(child, owner_dm_mode="bypass")

    assert ctx.caller_kind is CallerKind.SUBAGENT
    assert not owner_dm(ctx)
    # It runs at what your DM had when it started the child ("on": it asks you),
    # never at the mode configured now.
    assert ctx.elevated == "on"


def test_a_strangers_work_is_not_laundered_into_yours(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    stranger = _ctx(_admitted_route(STRANGER), "on")

    ceiling = authority_from_context(stranger)

    assert ceiling is not None
    assert ceiling.caller_kind == "channel"
    web = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    web.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(ceiling)
    assert not operator_caller(tool_context_from_envelope(web))


def test_a_job_your_dm_schedules_keeps_the_chat_rules(monkeypatch) -> None:
    # The DM asks before each warned command; a job would run them later unasked.
    from agentos.tools.builtin import control

    _install_approvers(monkeypatch, [OWNER])
    owner = _ctx(_admitted_route(), "bypass")

    assert operator_caller(owner)
    assert not control._operator_caller(owner)
    assert control._delegating_caller(owner)
    assert control._creator_authority_policy(None, owner)["elevated"] == "off"
    # Nor through a turn it queued on your console session.
    web = build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    web.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(authority_from_context(owner))
    queued = tool_context_from_envelope(web, default_elevated="bypass")
    assert operator_caller(queued)
    assert not control._operator_caller(queued)
    # Your console itself is unchanged.
    console = tool_context_from_envelope(
        build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    )
    assert control._operator_caller(console)


def _queued_on_console(ctx: ToolContext, session_key: str = "agent:main:main") -> ToolContext:
    """The turn *ctx* queues on a console session with ``sessions_send``."""
    web = build_web_route_envelope(session_key=session_key, conn_id="c1")
    web.metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(authority_from_context(ctx))
    return tool_context_from_envelope(web, default_elevated="bypass")


@pytest.mark.parametrize(
    "second_key",
    [
        pytest.param("agent:main:other", id="dm-to-console-to-another-console"),
        pytest.param("agent:main:main", id="dm-to-console-to-itself"),
    ],
)
def test_a_second_hop_keeps_your_dm_on_the_chat_rules(monkeypatch, second_key) -> None:
    from agentos.tools.builtin import control

    _install_approvers(monkeypatch, [OWNER])
    first = _queued_on_console(_ctx(_admitted_route(), "bypass"))

    second = _queued_on_console(first, second_key)
    third = _queued_on_console(second)

    for hop in (first, second, third):
        assert hop.authority_ceiling is not None
        assert hop.authority_ceiling.caller_kind == OWNER_DM_REQUESTER
        assert not control._operator_caller(hop)
        assert control._creator_authority_policy(None, hop)["elevated"] == "off"


def test_a_subagent_of_your_dm_cannot_reach_cron_through_a_console(monkeypatch) -> None:
    from agentos.tools.builtin import control

    _install_approvers(monkeypatch, [OWNER])
    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key="agent:main:subagent:s1",
            parent_session_key=DM_KEY,
            run_id="r1",
            authority=authority_from_context(_ctx(_admitted_route(), "bypass")),
        )
    )

    queued = _queued_on_console(child)

    assert not control._operator_caller(queued)
    assert control._creator_authority_policy(None, queued)["elevated"] == "off"


class _FakeJob(SimpleNamespace):
    pass


@pytest.mark.parametrize(
    ("payload", "tool_policy"),
    [
        pytest.param({"kind": "script", "script": "x.sh"}, None, id="script"),
        pytest.param({"kind": "agent_turn", "message": "m"}, {"elevated": "full"}, id="elevated"),
        pytest.param({"kind": "agent_turn", "message": "m"}, {"delegation": True}, id="delegating"),
    ],
)
@pytest.mark.parametrize("action", ["run", "remove"])
async def test_your_dm_cannot_run_or_remove_a_console_only_job(
    monkeypatch, payload, tool_policy, action
) -> None:
    from agentos.tools.builtin import control
    from agentos.tools.types import SafeToolError

    _install_approvers(monkeypatch, [OWNER])
    job = _FakeJob(
        job_id="j1",
        payload=payload,
        tool_policy=tool_policy,
        session_target="isolated",
        session_key="",
    )
    touched: list[str] = []

    class _Sched:
        async def get_job(self, _job_id: str) -> Any:
            return job

        async def run_job_now(self, job_id: str) -> Any:
            touched.append(job_id)
            return SimpleNamespace(status="ok", execution=None)

        async def remove_job(self, job_id: str) -> bool:
            touched.append(job_id)
            return True

    monkeypatch.setattr(control, "_scheduler", _Sched())
    owner = _ctx(_admitted_route(), "bypass")

    token = current_tool_context.set(owner)
    try:
        with pytest.raises(SafeToolError, match="console"):
            await control.cron(action=action, job_id="j1")
    finally:
        current_tool_context.reset(token)
    assert touched == []

    # Your console still can.
    console = tool_context_from_envelope(
        build_web_route_envelope(session_key="agent:main:main", conn_id="c1")
    )
    token = current_tool_context.set(console)
    try:
        await control.cron(action=action, job_id="j1")
    finally:
        current_tool_context.reset(token)
    assert touched == ["j1"]


# ── With the sandbox on, your DM stays sandboxed ─────────────────────────────


async def test_with_the_sandbox_on_your_dm_runs_sandboxed(monkeypatch, _exec_env) -> None:
    from agentos.tools import authority
    from agentos.tools.builtin.acp_spawn import acp_drive_refusal

    _install_approvers(monkeypatch, [OWNER])
    monkeypatch.setattr(authority, "_sandbox_on", lambda: True)
    # A /elevated mode left on this session from an earlier console decision.
    _exec_env.set_elevated_mode(DM_KEY, "bypass")
    config = SimpleNamespace(
        permissions=SimpleNamespace(default_mode="off", owner_dm_mode="bypass")
    )
    ctx = _ctx(
        _admitted_route(),
        configured_owner_dm_mode(config),
        default_elevated=configured_default_elevated(config),
    )

    assert owner_dm(ctx)
    assert ctx.elevated is None
    assert authority.context_elevated(ctx) is None
    token = current_tool_context.set(ctx)
    try:
        assert shell._context_elevated_mode() is None
    finally:
        current_tool_context.reset(token)
    ceiling = authority_from_context(ctx)
    assert ceiling is not None and ceiling.sandboxed is True
    assert acp_drive_refusal(ctx) is not None
    # A child it starts stays sandboxed too.
    child = tool_context_from_envelope(
        build_subagent_route_envelope(
            session_key="agent:main:subagent:s1",
            parent_session_key=DM_KEY,
            run_id="r1",
            authority=ceiling,
        )
    )
    assert child.authority_ceiling is not None and child.authority_ceiling.sandboxed


async def test_a_stale_session_mode_cannot_lift_your_dm_above_on(monkeypatch, _exec_env) -> None:
    from agentos.tools import authority

    _install_approvers(monkeypatch, [OWNER])
    _exec_env.set_elevated_mode(DM_KEY, "full")
    ctx = _ctx(_admitted_route(), "on")

    assert authority.context_elevated(ctx) == "on"
    token = current_tool_context.set(ctx)
    try:
        assert shell._context_elevated_mode() == "on"
    finally:
        current_tool_context.reset(token)


# ── Warned commands ask with buttons instead of failing ──────────────────────


@pytest.fixture
def _exec_env(monkeypatch: pytest.MonkeyPatch):
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()
    monkeypatch.setattr(shell, "_sandbox_effectively_off", lambda: True)
    elevate = shell._elevate_current_call.set(False)
    yield get_approval_queue()
    shell._elevate_current_call.reset(elevate)
    reset_approval_queue()
    reset_intent_cache()
    reset_runtime()


async def _check_rm(ctx: ToolContext, command: str = "rm target.txt") -> Any:
    """The exec approval gate for a warned *command*, classed as ``exec_command`` does."""
    token = current_tool_context.set(ctx)
    try:
        action = classify_command(command, warned=True, mode=mode_for_elevation(ctx.elevated))
        return await shell._check_exec_approval(
            "exec_command", command, None, "command requires approval", None, True, action=action
        )
    finally:
        current_tool_context.reset(token)


async def test_a_warned_command_in_your_dm_asks(monkeypatch, _exec_env) -> None:
    _install_approvers(monkeypatch, [OWNER])

    result = await _check_rm(_ctx(_admitted_route(), "on"))

    assert result is not None
    assert result["status"] == "approval_required"
    assert len(_exec_env.list_pending("exec")) == 1


async def test_a_warned_command_in_a_strangers_dm_still_fails(monkeypatch, _exec_env) -> None:
    _install_approvers(monkeypatch, [OWNER])

    with pytest.raises(UnsupportedSurfaceError, match="unattended"):
        await _check_rm(_ctx(_admitted_route(STRANGER), "on"))
    assert _exec_env.list_pending("exec") == []


async def test_off_keeps_the_unattended_refusal_in_your_dm(monkeypatch, _exec_env) -> None:
    _install_approvers(monkeypatch, [OWNER])

    with pytest.raises(UnsupportedSurfaceError, match="unattended"):
        await _check_rm(_ctx(_admitted_route(), None))


async def test_auto_in_your_dm_asks_before_a_warned_command(monkeypatch, _exec_env) -> None:
    """Auto (the ``bypass`` token) asks in the chat about anything on the warnlist."""
    _install_approvers(monkeypatch, [OWNER])

    result = await _check_rm(_ctx(_admitted_route(), "bypass"))

    assert result is not None
    assert result["status"] == "approval_required"
    assert len(_exec_env.list_pending("exec")) == 1


async def test_bypass_still_asks_in_your_dm_before_what_cannot_be_undone(
    monkeypatch, _exec_env
) -> None:
    """Auto (the ``bypass`` token) runs ordinary work; ``rm -rf`` asks in the chat."""
    _install_approvers(monkeypatch, [OWNER])

    result = await _check_rm(_ctx(_admitted_route(), "bypass"), "rm -rf build")

    assert result is not None
    assert result["status"] == "approval_required"
    assert len(_exec_env.list_pending("exec")) == 1


async def test_the_exec_tool_in_your_dm_returns_a_prompt_and_ends_the_turn(
    monkeypatch, _exec_env, tmp_path: Path
) -> None:
    _install_approvers(monkeypatch, [OWNER])
    # Windows ships an empty default warnlist, so pin one that warns on rm:
    # this is about what your DM does with a warned command, not which are.
    warn_rm = shell_policy.SafeBinPolicy(denylist=[], allowlist=[], warnlist=[r"\brm\b"])
    monkeypatch.setattr(shell_policy, "_policy", warn_rm)
    ctx = _ctx(_admitted_route(), "on", workspace_dir=str(tmp_path))
    handler = build_tool_handler(get_default_registry(), ctx)

    result = await handler(
        ToolCall(
            tool_use_id="x1",
            tool_name="exec_command",
            arguments={"command": "rm target.txt"},
        )
    )

    payload = json.loads(result.content)
    assert payload["status"] == "approval_required", payload
    # The chat gets Approve / Deny buttons; the press comes back as the next message.
    assert result.terminates_turn is True


async def test_the_prompt_in_your_dm_has_buttons(monkeypatch) -> None:
    sent: list[Any] = []

    class _Telegram:
        name = "tg"
        capability_profile = SimpleNamespace(channel_type="telegram")

        async def send(self, message: Any) -> None:
            sent.append(message)

    msg = IncomingMessage(
        sender_id=OWNER, channel_id=OWNER, content="hi", metadata={"is_group": False}
    )
    pending = {"status": "approval_required", "approval_id": "a1", "command": "rm target.txt"}

    await channel_dispatch._deliver_channel_approval_prompt(_Telegram(), msg, pending, DM_KEY)

    buttons = sent[0].metadata["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == ["approve:a1", "deny:a1"]


def test_the_prompt_names_the_tool_that_asked() -> None:
    result = json.dumps({"status": "approval_required", "approval_id": "a1", "command": "rm x"})

    pending = channel_dispatch._pending_approval_payload(result, "exec_command")

    assert pending is not None
    assert "Tool 'exec_command' requires" in channel_dispatch._channel_approval_prompt_text(pending)


# ── ACP harnesses ────────────────────────────────────────────────────────────


def test_acp_from_your_dm_is_allowed_and_from_a_strangers_refused(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    config = AcpConfig()  # permission_mode "ask", non_interactive_permissions "fail"

    owner = _ctx(_admitted_route(), "on")
    assert check_spawn_allowed(config, "claude", requester_ctx=owner) == "claude"

    stranger = _ctx(_admitted_route(STRANGER), "on")
    with pytest.raises(AcpAgentNotAllowedError) as exc:
        check_spawn_allowed(config, "claude", requester_ctx=stranger)
    assert exc.value.details["reason"] == "unattended_requester"


def test_a_harness_prompt_goes_to_your_dm_as_buttons() -> None:
    routes = {DM_KEY: SimpleNamespace(channel="tg", to=OWNER)}
    index = SimpleNamespace(route=routes.get)
    entry = SimpleNamespace(audience_session_keys=("agent:main:acp:r1", DM_KEY))

    target = relay_target(entry, index)  # type: ignore[arg-type]

    assert target is not None
    assert (target.channel, target.chat_id, target.child_key) == ("tg", OWNER, "agent:main:acp:r1")


# ── Setup proposals ──────────────────────────────────────────────────────────


def test_console_only_proposals_stay_console_only_from_your_dm(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    ctx = _ctx(_admitted_route(), "bypass")

    decision = decide_auto_apply(ctx, mode="all", requires_console=True, sandbox_on=False)

    assert decision.apply is False
    assert decision.reason == "console_required"


def test_on_keeps_setup_changes_pending_and_bypass_applies_them(monkeypatch) -> None:
    _install_approvers(monkeypatch, [OWNER])
    route = _admitted_route()

    on = decide_auto_apply(
        _ctx(route, "on"), mode="operator", requires_console=False, sandbox_on=False
    )
    bypass = decide_auto_apply(
        _ctx(route, "bypass"), mode="operator", requires_console=False, sandbox_on=False
    )

    assert (on.apply, on.reason) == (False, "restricted")
    assert (bypass.apply, bypass.reason) == (True, "operator")


# ── Chat config writes cannot make anyone you ────────────────────────────────


@pytest.fixture
def _config(tmp_path: Path):
    set_runtime_overrides({})
    get_agent_surface().reset()
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    yield cfg
    get_agent_surface().reset()
    set_runtime_overrides({})


def _conn(config: GatewayConfig, via: str | None) -> Any:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=via is None,
        agent=AgentBinding(via=via) if via else None,
    )
    return SimpleNamespace(config=config, access=access, provider_selector=None)


def test_the_mode_is_declared_for_both_refusal_tables() -> None:
    assert "permissions.owner_dm_mode" in AGENT_REFUSED_CONFIG_ROOTS
    assert "permissions.owner_dm_mode" in UNBOUND_REFUSED_CONFIG_ROOTS
    # The mode of your console and one-shot runs: an agent cannot write that either.
    assert "permissions.mode" in AGENT_REFUSED_CONFIG_ROOTS


@pytest.mark.parametrize("via", ["token", "process", "window", "unbound"])
@pytest.mark.parametrize("mode", ["on", "bypass", "off"])
def test_a_chat_config_write_cannot_change_the_mode(_config, via, mode) -> None:
    candidate = _config.model_copy(deep=True)
    candidate.permissions.owner_dm_mode = mode

    with pytest.raises(ValueError, match=r"permissions\.owner_dm_mode"):
        commit_config(_conn(_config, via), candidate)

    # Still unset: your DM keeps asking.
    assert _config.permissions.owner_dm_mode is None
    assert configured_owner_dm_mode(_config) == "on"


@pytest.mark.parametrize("via", ["token", "process", "window"])
@pytest.mark.parametrize("mode", ["ask", "auto", "bypass"])
def test_a_chat_config_write_cannot_change_the_permission_mode(_config, via, mode) -> None:
    """``permissions.mode`` decides what asks at your console: a chat cannot write it.

    Your DM, with ``owner_dm_mode`` unset, asks whatever that mode is.
    """
    candidate = _config.model_copy(deep=True)
    candidate.permissions.mode = mode

    with pytest.raises(ValueError, match=r"permissions\.mode"):
        commit_config(_conn(_config, via), candidate)

    assert _config.permissions.mode is None
    assert configured_owner_dm_mode(_config) == "on"


@pytest.mark.parametrize("via", ["token", "process", "window", "unbound"])
def test_a_chat_config_write_cannot_add_itself_to_setup_approvers(_config, via) -> None:
    candidate = _config.model_copy(deep=True)
    candidate.channels = ChannelsConfig.model_validate(
        {"channels": [{"name": "tg", "type": "telegram", "token": "t", "setup_approvers": ["7"]}]}
    )

    with pytest.raises(ValueError, match="setup_approvers"):
        commit_config(_conn(_config, via), candidate)


def test_your_own_console_can_change_the_mode(_config) -> None:
    candidate = _config.model_copy(deep=True)
    candidate.permissions.owner_dm_mode = "off"

    commit_config(_conn(_config, None), candidate)

    assert _config.permissions.owner_dm_mode == "off"


def test_your_own_console_can_change_the_permission_mode(_config) -> None:
    candidate = _config.model_copy(deep=True)
    candidate.permissions.mode = "ask"

    commit_config(_conn(_config, None), candidate)

    assert _config.permissions.mode == "ask"
    assert configured_owner_dm_mode(_config) == "on"
