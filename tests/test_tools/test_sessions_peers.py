"""``sessions_spawn(peers=true)``: the subagents of one spawn group message each other.

A subagent reaches its own session and what it spawned, nothing else. Spawned
with ``peers=true`` it also reaches the other subagents its parent spawned
that way, and the parent: to send to, to list, and to steer while they work.
Nothing outside the group opens, and nothing a member could not already do to
a session it reaches (read its transcript, stop its turn) is added.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_sessions_control as control
from test_sessions_control import CHILD, PARENT, STRANGER, Gateway, _call, _cancel, _parent, _send

from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import RouteEnvelope, build_subagent_route_envelope
from agentos.tools.authority import authority_from_context
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import CallerKind, SafeToolError, ToolContext, ToolError


async def _spawn(ctx: ToolContext, task: str, **kwargs: Any) -> str:
    out = await _call(ctx, sessions_tool.sessions_spawn, task=task, **kwargs)
    return str(out["session_key"])


async def _team(gateway: Gateway) -> tuple[str, str]:
    """Two subagents the parent spawned as peers, their spawned runs done."""
    first = await _spawn(_parent(), "research the topic", peers=True)
    second = await _spawn(_parent(), "write the note", peers=True)
    await gateway.settle()
    return first, second


def _member(session_key: str, agent_id: str = "main", **fields: Any) -> ToolContext:
    return ToolContext(
        session_key=session_key, agent_id=agent_id, caller_kind=CallerKind.SUBAGENT, **fields
    )


# The same rig: a real runtime, session manager and reply router.
gateway = control.gateway


def _run_of(session_key: str, parent: str = PARENT) -> RouteEnvelope:
    """A spawned run on *session_key*, under the parent's ceiling."""
    return build_subagent_route_envelope(
        session_key=session_key,
        parent_session_key=parent,
        parent_task_id="t-parent",
        authority=authority_from_context(_parent()),
    )


async def _origin(gateway: Gateway, session_key: str) -> dict[str, Any]:
    row = await gateway.manager.get_session(session_key)
    return dict(getattr(row, "origin", None) or {})


async def _listed(ctx: ToolContext) -> dict[str, dict[str, Any]]:
    token = sessions_tool.current_tool_context.set(ctx)
    try:
        rows = json.loads(await sessions_tool.sessions_list())
    finally:
        sessions_tool.current_tool_context.reset(token)
    return {row["session_key"]: row for row in rows}


# -- the group -----------------------------------------------------------------


async def test_peers_puts_the_children_of_one_parent_in_one_group(gateway: Gateway) -> None:
    first, second = await _team(gateway)
    alone = await _spawn(_parent(), "work alone")
    await gateway.settle()

    group = (await _origin(gateway, first)).get("peer_group")
    assert group and (await _origin(gateway, second)).get("peer_group") == group
    assert "peer_group" not in await _origin(gateway, alone)


async def test_a_peer_messages_its_peer_and_gets_the_answer(gateway: Gateway) -> None:
    first, second = await _team(gateway)

    out = await _send(
        _member(first), session_key=second, message="what did you find?", wait_seconds=5
    )

    assert out["status"] == "replied" and out["reply"] == "answer to: what did you find?"
    [turn] = [run for run in gateway.ran if run.message == "what did you find?"]
    provenance = turn.envelope.input_provenance or {}
    assert provenance.get("kind") == "inter_session"
    assert first in json.dumps(provenance)


async def test_a_peer_messages_the_parent_that_spawned_the_group(gateway: Gateway) -> None:
    first, _second = await _team(gateway)

    out = await _send(
        _member(first), session_key=PARENT, message="a question for you", wait_seconds=5
    )

    assert out["status"] == "replied"
    assert "a question for you" in gateway.messages_on(PARENT)


async def test_without_peers_a_subagent_still_reaches_only_its_own_tree(
    gateway: Gateway,
) -> None:
    first, _second = await _team(gateway)
    alone = await _spawn(_parent(), "work alone")
    await gateway.settle()

    for ctx, target in (
        (_member(alone), first),
        (_member(first), alone),
        (_member(alone), PARENT),
        (_member(CHILD), first),
    ):
        with pytest.raises(SafeToolError, match="sessions it spawned"):
            await _send(ctx, session_key=target)


async def test_the_group_opens_nothing_outside_itself(gateway: Gateway) -> None:
    first, second = await _team(gateway)
    # Another parent's group, a peer's own child, and a session of no group.
    elsewhere = await _spawn(
        ToolContext(session_key=STRANGER, agent_id="other", task_id="t-stranger"),
        "their work",
        peers=True,
    )
    nephew = await _spawn(_member(second), "a sub-task")
    await gateway.settle()

    for target in (elsewhere, nephew, STRANGER, CHILD):
        with pytest.raises(SafeToolError, match="sessions it spawned"):
            await _send(_member(first), session_key=target)
    with pytest.raises(SafeToolError, match="sessions it spawned"):
        await _send(_member(elsewhere, agent_id="other"), session_key=first)


async def test_a_group_someone_wrote_on_a_row_of_another_parent_is_not_the_group(
    gateway: Gateway,
) -> None:
    """Membership is the parent's doing: same group value and the same parent."""
    first, _second = await _team(gateway)
    group = (await _origin(gateway, first))["peer_group"]
    forged = "agent:other:subagent:forged"
    await gateway.manager.create(
        forged,
        agent_id="other",
        spawned_by=STRANGER,
        parent_session_key=STRANGER,
        origin={"kind": "subagent", "peer_group": group},
    )

    with pytest.raises(SafeToolError, match="sessions it spawned"):
        await _send(_member(forged, agent_id="other"), session_key=first)
    with pytest.raises(SafeToolError, match="sessions it spawned"):
        await _send(_member(first), session_key=forged)


async def test_a_peer_does_not_read_its_peers_transcript(gateway: Gateway) -> None:
    first, second = await _team(gateway)

    with pytest.raises(ToolError, match="Session not found|sessions it spawned|cannot"):
        await _call(_member(first), sessions_tool.sessions_history, session_key=second)


async def test_a_closed_peer_takes_no_message(gateway: Gateway) -> None:
    first, second = await _team(gateway)
    await gateway.manager.set_lifecycle(second, "closed")

    with pytest.raises(SafeToolError, match="closed"):
        await _send(_member(first), session_key=second)


# -- listing -------------------------------------------------------------------


async def test_a_peer_is_listed_its_peers_and_its_parent(gateway: Gateway) -> None:
    first, second = await _team(gateway)
    alone = await _spawn(_parent(), "work alone")
    await gateway.settle()

    listed = await _listed(_member(first))

    assert set(listed) == {first, second, PARENT}
    assert listed[second]["relation"] == "peer"
    assert listed[second]["task"] == "write the note"
    assert listed[PARENT]["relation"] == "parent"
    # Only what is needed to address them: no transcript, no origin.
    assert "origin" not in listed[second] and "origin" not in listed[PARENT]
    assert set(await _listed(_member(alone))) == {alone}


# -- steering ------------------------------------------------------------------


async def test_a_peer_steers_a_peer_that_is_working(gateway: Gateway) -> None:
    first, second = await _team(gateway)
    work = await gateway.running_on(_run_of(second))

    out = await _send(_member(first), session_key=second, mode="steer", message="use my notes")

    assert out["mode"] == "steer", out
    gateway.check.set()
    await gateway.runtime.wait(out["task_id"], timeout=2)
    [taken] = gateway.took
    assert taken is not None and "use my notes" in str(taken)
    assert gateway.runtime.is_task_active(work.task_id)


async def test_a_peer_does_not_stop_a_peers_turn(gateway: Gateway) -> None:
    first, second = await _team(gateway)
    work = await gateway.running_on(_run_of(second))

    out = await _send(_member(first), session_key=second, mode="preempt")

    assert (out["mode"], out["mode_reason"]) == ("followup", "no_standing")
    with pytest.raises(SafeToolError, match="Cannot stop"):
        await _cancel(_member(first), session_key=second)
    assert gateway.runtime.is_task_active(work.task_id)


async def test_control_none_keeps_peers_from_steering(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await _team(gateway)
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"control": "none"}}),
    )
    await gateway.running_on(_run_of(second))

    out = await _send(_member(first), session_key=second, mode="steer")

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")


async def test_a_peer_does_not_steer_its_parent(gateway: Gateway) -> None:
    first, _second = await _team(gateway)
    grand = "agent:main:webchat:grand"
    await gateway.manager.create(grand)
    await gateway.running_on(_run_of(PARENT, parent=grand))

    out = await _send(_member(first), session_key=PARENT, mode="steer")

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")


# -- the rest of [session_access] still applies ---------------------------------


@pytest.mark.parametrize(
    ("access", "refusal"),
    [
        ({"visibility": "self"}, "visibility is 'self'"),
        ({"agent_to_agent": False}, "agent_to_agent is false"),
        ({"allow_pairs": [["main", "main"]]}, "allow_pairs does not list"),
    ],
)
async def test_the_operators_settings_outrank_the_group(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, access: dict[str, Any], refusal: str
) -> None:
    first = await _spawn(_parent(), "research the topic", peers=True)
    second = await _spawn(_parent(), "review it", peers=True, agent_id="other")
    await gateway.settle()
    monkeypatch.setattr(
        sessions_tool, "_gateway_config", GatewayConfig.model_validate({"session_access": access})
    )

    with pytest.raises(SafeToolError, match=refusal):
        await _send(_member(first), session_key=second)


async def test_peers_of_two_agents_talk_when_nothing_forbids_it(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await _spawn(_parent(), "research the topic", peers=True)
    second = await _spawn(_parent(), "review it", peers=True, agent_id="other")
    await gateway.settle()
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"visibility": "tree"}}),
    )

    out = await _send(_member(first), session_key=second, message="over to you", wait_seconds=5)

    assert out["status"] == "replied"


async def test_the_exchange_limits_bound_a_conversation_between_peers(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.types import PeerTurn

    first, second = await _team(gateway)
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"max_exchange_hops": 2}}),
    )
    deep = _member(
        first,
        peer_conversation=PeerTurn(conversation_id="conv-peers", hop=2, requester_session_key=None),
    )

    with pytest.raises(SafeToolError, match="2 messages deep"):
        await _send(deep, session_key=second)


# -- what the member is told ----------------------------------------------------


async def test_a_peer_is_told_it_has_peers_and_how_to_reach_them(gateway: Gateway) -> None:
    first, _second = await _team(gateway)
    alone = await _spawn(_parent(), "work alone")
    await gateway.settle()

    told = (await _origin(gateway, first))["execution_task"]
    assert "sessions_list" in told and "sessions_send" in told and "steer" in told
    assert "sessions_send" not in (await _origin(gateway, alone))["execution_task"]
