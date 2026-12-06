"""``sessions_spawn(peers=true)``: the subagents of one spawn group message each other.

A subagent reaches its own session and what it spawned, nothing else. Spawned
with ``peers=true`` it also reaches the other subagents its parent spawned
that way, and the parent: to send to and to list. Nothing outside the group
opens, and nothing else is added: a member does not read a peer's transcript,
and steers or stops a peer's turn only where ``[session_access] control`` lets
its agent (``pairs``).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest
import test_sessions_control as control
from test_sessions_control import CHILD, PARENT, STRANGER, Gateway, _call, _cancel, _parent, _send

from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import RouteEnvelope, build_subagent_route_envelope
from agentos.session.models import AgentTaskStatus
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
    assert "sessions_list" in told and "sessions_send" in told
    # Steering a peer is not part of being one: it is not offered.
    assert "steer" not in told
    assert "sessions_send" not in (await _origin(gateway, alone))["execution_task"]


# -- review round: what the group does not open ----------------------------------


def _pairs(*pairs: list[str]) -> GatewayConfig:
    return GatewayConfig.model_validate(
        {"session_access": {"control": "pairs", "control_pairs": [list(p) for p in pairs]}}
    )


async def test_peers_do_not_drive_each_other_under_the_default_control(
    gateway: Gateway,
) -> None:
    """The group opens sending and listing. Steering a peer's running turn is
    driving a session one did not spawn: ``control = "tree"`` does not allow it."""
    first, second = await _team(gateway)
    work = await gateway.running_on(_run_of(second))

    for mode in ("steer", "preempt"):
        out = await _send(_member(first), session_key=second, mode=mode, message=f"{mode} it")
        assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed"), mode
    with pytest.raises(SafeToolError, match="Cannot stop"):
        await _cancel(_member(first), session_key=second)

    await gateway.checked()
    assert gateway.took == [None]
    assert gateway.runtime.is_task_active(work.task_id)


async def test_control_pairs_lets_peers_steer_each_other(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await _team(gateway)
    monkeypatch.setattr(sessions_tool, "_gateway_config", _pairs(["main", "main"]))
    work = await gateway.running_on(_run_of(second))

    out = await _send(_member(first), session_key=second, mode="steer", message="use my notes")

    assert out["mode"] == "steer", out
    gateway.check.set()
    await gateway.runtime.wait(out["task_id"], timeout=2)
    [taken] = gateway.took
    assert taken is not None and "use my notes" in str(taken)
    assert gateway.runtime.is_task_active(work.task_id)


async def test_control_pairs_opens_a_peer_to_its_group_only(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent stays confined: a pair lets it steer a peer, not the parent's
    other children, and not the parent."""
    first, _second = await _team(gateway)
    monkeypatch.setattr(sessions_tool, "_gateway_config", _pairs(["*", "*"]))
    grand = "agent:main:webchat:grand"
    await gateway.manager.create(grand)
    await gateway.running_on(_run_of(PARENT, parent=grand))

    out = await _send(_member(first), session_key=PARENT, mode="steer")

    assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed")


async def test_a_peer_with_a_narrower_ceiling_does_not_steer_a_wider_peer(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.authority import ToolAuthority

    first, second = await _team(gateway)
    monkeypatch.setattr(sessions_tool, "_gateway_config", _pairs(["main", "main"]))
    await gateway.running_on(_run_of(second))
    narrow = ToolAuthority(
        caller_kind="subagent", restricted=True, allowed_tools=frozenset({"read_file"})
    )

    out = await _send(_member(first, authority_ceiling=narrow), session_key=second, mode="steer")

    assert (out["mode"], out["mode_reason"]) == ("followup", "authority_not_covered")


async def test_allow_agents_is_asked_of_each_member_that_sends(gateway: Gateway) -> None:
    """The parent's right to hand work to another agent is not that agent's
    right to hand work back: a member whose tools were narrowed, of an agent
    with no ``allow_agents``, does not reach the other agent's sessions."""
    from agentos.tools.authority import ToolAuthority

    first = await _spawn(_parent(), "research", peers=True)
    second = await _spawn(_parent(), "review", peers=True, agent_id="other")
    await gateway.settle()
    narrowed = ToolAuthority(
        caller_kind="subagent", restricted=True, allowed_tools=frozenset({"read_file"})
    )
    member = _member(second, agent_id="other", authority_ceiling=narrowed)

    for target in (PARENT, first):
        with pytest.raises(SafeToolError, match="Cross-agent send not allowed"):
            await _send(member, session_key=target, message="hi from other")
    assert "hi from other" not in gateway.messages_on(PARENT)
    assert "hi from other" not in gateway.messages_on(first)


@pytest.mark.parametrize("whose", ["peer", "parent"])
async def test_a_peer_reads_no_transcript_of_its_group(gateway: Gateway, whose: str) -> None:
    first, second = await _team(gateway)
    target = second if whose == "peer" else PARENT

    with pytest.raises(ToolError, match="sessions it spawned|Session not found"):
        await _call(_member(first), sessions_tool.sessions_history, session_key=target)


async def test_the_group_is_listed_whatever_the_limit(gateway: Gateway) -> None:
    """``limit`` bounds the caller's own rows, not who it may address."""
    first, second = await _team(gateway)
    token = sessions_tool.current_tool_context.set(_member(first))
    try:
        rows = json.loads(await sessions_tool.sessions_list(limit=1))
    finally:
        sessions_tool.current_tool_context.reset(token)

    assert {row["session_key"] for row in rows} == {first, second, PARENT}


async def test_every_peers_child_of_one_parent_is_one_group(gateway: Gateway) -> None:
    """The group lasts as long as the parent session: a later ``peers=true``
    spawn joins the earlier ones, and they see the task it was given."""
    first, _second = await _team(gateway)
    later = await _spawn(_parent(), "a later, unrelated job", peers=True)
    await gateway.settle()

    listed = await _listed(_member(first))

    assert listed[later]["relation"] == "peer"
    assert listed[later]["task"] == "a later, unrelated job"


async def test_a_message_to_the_busy_parent_waits_its_turn(gateway: Gateway) -> None:
    first, _second = await _team(gateway)
    grand = "agent:main:webchat:grand"
    await gateway.manager.create(grand)
    work = await gateway.running_on(_run_of(PARENT, parent=grand))

    out = await _send(_member(first), session_key=PARENT, message="when you are free")

    assert out["status"] == "pending"
    assert "when you are free" not in gateway.messages_on(PARENT)
    gateway.hold["work"].set()
    await gateway.runtime.wait(work.task_id, timeout=2)
    await gateway.settle()
    assert gateway.messages_on(PARENT)[-1] == "when you are free"


async def test_a_wait_through_three_members_is_not_entered(gateway: Gateway) -> None:
    """first waits on second, second on a third: the third does not wait on first."""
    first, second = await _team(gateway)
    third = await _spawn(_parent(), "check the note", peers=True)
    await gateway.settle()
    gateway.holding("one asks two")
    gateway.holding("two asks three")
    one = asyncio.ensure_future(
        _send(_member(first), session_key=second, message="one asks two", wait_seconds=5)
    )
    await asyncio.wait_for(gateway.started["one asks two"].wait(), timeout=2)
    two = asyncio.ensure_future(
        _send(_member(second), session_key=third, message="two asks three", wait_seconds=5)
    )
    await asyncio.wait_for(gateway.started["two asks three"].wait(), timeout=2)

    out = await asyncio.wait_for(
        _send(_member(third), session_key=first, message="three asks one", wait_seconds=5),
        timeout=2,
    )

    # Sent, but not waited for: the answer comes later, as a message.
    assert out["status"] == "pending"
    gateway.hold["two asks three"].set()
    gateway.hold["one asks two"].set()
    assert (await asyncio.wait_for(two, timeout=3))["status"] == "replied"
    assert (await asyncio.wait_for(one, timeout=3))["status"] == "replied"


async def test_a_child_does_not_wait_on_the_parent_that_waits_on_it(gateway: Gateway) -> None:
    """The parent's turn waits, inside itself, for the child it spawned
    (``sessions_yield`` of a turn that cannot be woken). The child asking the
    parent something would wait on a turn that waits on it."""
    first, _second = await _team(gateway)
    grand = "agent:main:webchat:grand"
    await gateway.manager.create(grand)
    parent_turn = await gateway.running_on(_run_of(PARENT, parent=grand), "parent work")
    child_run = await gateway.running_on(
        replace(
            _run_of(first),
            metadata={**_run_of(first).metadata, "parent_task_id": parent_turn.task_id},
        ),
        "child work",
    )
    waiting = asyncio.ensure_future(
        gateway.runtime.wait_inline(
            child_run.task_id, waiter_task_id=parent_turn.task_id, timeout=10
        )
    )
    await asyncio.sleep(0)

    out = await asyncio.wait_for(
        _send(
            _member(first, task_id=child_run.task_id),
            session_key=PARENT,
            message="a question while you wait",
            wait_seconds=5,
        ),
        timeout=2,
    )

    assert out["status"] == "pending"
    gateway.hold["child work"].set()
    await asyncio.wait_for(waiting, timeout=3)
    gateway.hold["parent work"].set()


async def test_a_request_of_a_run_that_ended_is_taken_back(gateway: Gateway) -> None:
    """A subagent takes an answer only inside its run. Its run over, a request
    of its that still waits its turn would be answered to nobody: it does not run."""
    first, second = await _team(gateway)
    busy = await gateway.running_on(_run_of(second), "busy")
    asking = await gateway.running_on(_run_of(first), "asking")

    out = await _send(
        _member(first, task_id=asking.task_id),
        session_key=second,
        message="will you look at this?",
    )
    assert out["status"] == "pending"

    gateway.hold["asking"].set()
    await gateway.runtime.wait(asking.task_id, timeout=2)
    await gateway.settle()
    gateway.hold["busy"].set()
    await gateway.runtime.wait(busy.task_id, timeout=2)
    await gateway.settle()

    assert "will you look at this?" not in gateway.messages_on(second)
    assert gateway.status(out["task_id"]) == AgentTaskStatus.CANCELLED


async def test_max_exchange_messages_bounds_what_peers_send_each_other(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count is the conversation's, whoever of the group sends next."""
    from agentos.tools.types import PeerTurn

    first, second = await _team(gateway)
    monkeypatch.setattr(
        sessions_tool,
        "_gateway_config",
        GatewayConfig.model_validate({"session_access": {"max_exchange_messages": 2}}),
    )
    opened = await _send(_member(first), session_key=second, message="one", wait_seconds=5)
    assert opened["status"] == "replied"
    [turn] = [run for run in gateway.ran if run.message == "one"]
    conversation = (turn.envelope.input_provenance or {})["conversation_id"]

    def _in_it(session_key: str, hop: int) -> ToolContext:
        return _member(
            session_key,
            peer_conversation=PeerTurn(
                conversation_id=conversation, hop=hop, requester_session_key=None
            ),
        )

    await _send(_in_it(second, 1), session_key=first, message="two", wait_seconds=5)
    with pytest.raises(SafeToolError, match="2 messages"):
        await _send(_in_it(first, 2), session_key=second, message="three")
    assert "three" not in gateway.messages_on(second)


async def test_control_pairs_without_the_pair_keeps_peers_from_driving_each_other(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``pairs`` alone opens nothing: the operator has to name the two agents."""
    first, second = await _team(gateway)
    monkeypatch.setattr(sessions_tool, "_gateway_config", _pairs(["main", "other"]))
    work = await gateway.running_on(_run_of(second))

    for mode in ("steer", "preempt"):
        out = await _send(_member(first), session_key=second, mode=mode, message=f"{mode} it")
        assert (out["mode"], out["mode_reason"]) == ("followup", "control_not_allowed"), mode
    with pytest.raises(SafeToolError, match="Cannot stop"):
        await _cancel(_member(first), session_key=second)

    await gateway.checked()
    assert gateway.took == [None]
    assert gateway.runtime.is_task_active(work.task_id)


async def test_a_named_pair_lets_a_peer_steer_but_stopping_still_needs_standing(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pair gives control. Stopping a turn asks for more: having spawned
    the session, or running under the very ceiling its turn runs under. A peer
    under another ceiling has neither."""
    from agentos.tools.authority import ToolAuthority

    first, second = await _team(gateway)
    monkeypatch.setattr(sessions_tool, "_gateway_config", _pairs(["main", "main"]))
    work = await gateway.running_on(_run_of(second))
    other = ToolAuthority(
        caller_kind="subagent", restricted=True, allowed_tools=frozenset({"read_file"})
    )
    member = _member(first, authority_ceiling=other)

    out = await _send(member, session_key=second, mode="preempt", message="mine first")
    assert (out["mode"], out["mode_reason"]) == ("followup", "no_standing"), out
    with pytest.raises(SafeToolError, match="Cannot stop"):
        await _cancel(member, session_key=second)

    await gateway.checked()
    assert gateway.runtime.is_task_active(work.task_id)
