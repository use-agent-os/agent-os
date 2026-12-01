"""Proposals that only the console may decide: an agent changing its own access or routing.

``requiresConsole`` is computed when the proposal is filed, from the operations and the
config (never from the agent's words), and is part of the content hash. A chat channel
shows such a proposal without buttons and refuses a press or a code for it; the service
refuses a channel decider too, so no surface can skip the rule.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.agents.setup_ops import Requester, assess_risks, requires_console
from agentos.channels import _setup_cards as cards
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.session.storage import SessionStorage
from tests.test_channels.setup_rig import EMAIL_APPROVER, Rig

GROUP = {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"}
CONSOLE = sp.Decider(conn_id="console-1", surface="control")
SELF_CHANGE = {"op": "agent.set", "agent_id": "ops", "skills": ["docx"]}


def _config() -> GatewayConfig:
    return GatewayConfig(
        agents=[{"id": "ops"}, {"id": "editor"}, {"id": "writer"}],
        session_access={"visibility": "self"},
    )


def _requires(operations: list[dict[str, Any]], requester: str = "ops") -> bool:
    from agentos.agents.setup_ops import parse_operations

    before = _config()
    after = before.model_copy(deep=True)
    parsed = parse_operations(operations)
    if any(op["op"] == "session_access.set" for op in parsed):
        after.session_access = after.session_access.model_copy(
            update={k: v for op in parsed for k, v in op.items() if k == "visibility"}
        )
    return requires_console(
        before,
        after,
        parsed,
        requester=Requester(agent_id=requester, session_key=None, caller_kind="agent"),
    )


@pytest.mark.parametrize(
    ("operations", "expected"),
    [
        ([{"op": "session_access.set", "visibility": "all"}], True),
        ([{"op": "session_access.set", "visibility": "self"}], False),
        ([SELF_CHANGE], True),
        ([{"op": "agent.set", "agent_id": "editor", "skills": ["docx"]}], False),
        ([{"op": "binding.add", "agent_id": "ops", "match": GROUP}], True),
        ([{"op": "binding.add", "agent_id": "editor", "match": GROUP}], False),
        ([{"op": "binding.remove", "agent_id": "ops", "match": GROUP}], True),
        ([{"op": "binding.remove", "match": GROUP}], False),
        ([{"op": "agent.set", "agent_id": "editor", "allow_agents": ["ops"]}], True),
        ([{"op": "agent.set", "agent_id": "editor", "allow_agents": ["writer"]}], False),
        ([{"op": "agent.set", "agent_id": "ops", "allow_agents": ["*"]}], True),
        ([{"op": "agent.create", "agent_id": "research"}], False),
        ([{"op": "team.create", "prefix": "research"}], False),
        ([{"op": "agent.create", "agent_id": "research"}, SELF_CHANGE], True),
    ],
    ids=[
        "widen-session-access",
        "narrow-session-access",
        "agent-sets-itself",
        "agent-sets-another",
        "binds-itself",
        "binds-another",
        "unbinds-itself",
        "unbinds-anyone",
        "named-in-another-allow-list",
        "other-allow-list",
        "sets-its-own-allow-list",
        "create-agent",
        "create-team",
        "one-op-is-enough",
    ],
)
def test_which_proposals_need_the_console(operations: list[dict[str, Any]], expected: bool) -> None:
    assert _requires(operations) is expected


def test_the_requester_is_the_one_the_gateway_recorded_not_a_name_in_the_ops() -> None:
    assert _requires([SELF_CHANGE], requester="editor") is False
    assert _requires([SELF_CHANGE], requester="ops") is True


def test_the_risk_notes_are_untouched_by_the_flag() -> None:
    before = _config()
    after = before.model_copy(deep=True)
    requester = Requester(agent_id="ops", session_key=None, caller_kind="agent")

    notes = assess_risks(before, [SELF_CHANGE], requester=requester, after=after)

    assert notes == ["changes the requesting agent's own definition (ops)"]


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("agentos.gateway.config_persist.persist_config", lambda *a, **k: None)
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = _config()
    service = sp.SetupProposalService(
        storage=storage,
        registry=AgentRegistry(cfg),
        session_manager=SimpleNamespace(inject_message=lambda *a, **k: _true()),
        workspace_root=tmp_path / "workspaces",
    )
    yield SimpleNamespace(storage=storage, service=service, cfg=cfg)
    await storage.close()


async def _true() -> bool:
    return True


async def _file(env: Any, changes: list[dict[str, Any]]) -> dict[str, Any]:
    return await env.service.propose(
        summary="Change it",
        changes=changes,
        agent_id="ops",
        session_key="agent:ops:chat-1",
        caller_kind="agent",
    )


async def test_the_flag_is_in_the_view_and_stored_with_the_proposal(env: Any) -> None:
    view = await _file(env, [SELF_CHANGE])
    plain = await _file(env, [{"op": "agent.create", "agent_id": "research"}])

    assert view["requiresConsole"] is True and plain["requiresConsole"] is False
    assert (await env.service.get(view["id"]))["requiresConsole"] is True


async def test_the_flag_is_part_of_the_content_hash(env: Any) -> None:
    view = await _file(env, [SELF_CHANGE])
    row = await env.storage.get_setup_proposal(view["id"])

    flipped = sp.proposal_hash(
        row["id"],
        summary=row["summary"],
        operations=row["operations"],
        changes=row["changes"],
        risks=row["risks"],
        base_revision=row["base_revision"],
        requester=row["requester"],
        requires_console=False,
    )

    assert flipped != view["contentHash"]


async def test_a_row_whose_flag_was_cleared_after_filing_is_refused(env: Any) -> None:
    view = await _file(env, [SELF_CHANGE])
    await env.storage.transition_setup_proposal(
        view["id"],
        from_status="pending",
        to_status="pending",
        now_ms=1,
        fields={"requires_console": 0},
    )

    with pytest.raises(sp.SetupProposalError) as refused:
        await env.service.approve(view["id"], content_hash=view["contentHash"], decider=CONSOLE)
    assert refused.value.code == "hash_mismatch"


@pytest.mark.parametrize("surface", ["channel", "channel_code"])
async def test_the_service_refuses_a_chat_decider_and_accepts_the_console(
    env: Any, surface: str
) -> None:
    view = await _file(env, [SELF_CHANGE])
    chat = sp.Decider(conn_id="c", surface=surface, channel="telegram", sender_id="1")

    with pytest.raises(sp.SetupProposalError) as refused:
        await env.service.approve(view["id"], content_hash=view["contentHash"], decider=chat)
    assert refused.value.code == "console_required"
    assert (await env.service.get(view["id"]))["status"] == "pending"

    done = await env.service.approve(view["id"], content_hash=view["contentHash"], decider=CONSOLE)
    assert done["status"] == "applied"


# ── On the chat channels ─────────────────────────────────────────────────────

REFUSAL = (
    "This proposal can only be approved in the AgentOS console: it changes an agent's "
    "own access, routing or persona files, rewrites an existing agent's persona files, "
    "or widens session access."
)


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rig = await Rig.create(tmp_path, monkeypatch)
    rig.cfg.agents.extend(_config().agents)
    yield rig
    await rig.close()


async def _file_console_only(rig: Rig) -> dict[str, Any]:
    view = await rig.service.propose(
        summary="Change it",
        changes=[SELF_CHANGE],
        agent_id="ops",
        session_key="agent:ops:chat-1",
        caller_kind="agent",
    )
    await rig.approvals.drain()
    assert view["requiresConsole"] is True
    return view


async def test_the_cards_of_a_console_only_proposal_have_no_buttons(rig: Rig) -> None:
    await _file_console_only(rig)

    [telegram] = rig.http.of("telegram", "sendMessage")
    [slack] = rig.http.of("slack", "chat.postMessage")
    [discord] = rig.http.of("discord", "message_post")

    assert "reply_markup" not in telegram["json"]
    assert [b["type"] for b in slack["json"]["blocks"]] == ["header", "section"]
    assert discord["json"]["components"] == []
    assert "cannot be approved from chat" in telegram["json"]["text"]


async def test_a_forged_button_on_a_console_only_proposal_is_refused(rig: Rig) -> None:
    view = await _file_console_only(rig)
    forged = cards.button_token(cards.APPROVE, view["id"], view["contentHash"])

    await rig.press_telegram(forged)
    await rig.press_slack(forged)
    await rig.press_discord(forged)

    assert (await rig.service.get(view["id"]))["status"] == "pending"
    for platform in ("telegram", "slack", "discord"):
        assert rig.answers(platform) == [REFUSAL]
    # Deny is refused too: nothing about this proposal is decided from a chat.
    await rig.press_telegram(cards.button_token(cards.DENY, view["id"], view["contentHash"]))
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_a_code_cannot_be_minted_or_used_for_a_console_only_proposal(rig: Rig) -> None:
    view = await _file_console_only(rig)

    with pytest.raises(sp.SetupProposalError) as refused:
        await rig.approvals.mint_code(view["id"], channel="mail", approver=EMAIL_APPROVER)
    assert refused.value.code == "console_required"

    # A code minted before the flag could matter (stored by hand) is refused all the same.
    rig.approvals.codes.mint(
        view["id"],
        channel="mail",
        approver=EMAIL_APPROVER,
        content_hash=view["contentHash"],
        proposal_expires_at=view["expiresAt"],
    )
    reply = await rig.approvals.handle_command(
        "mail",
        sender_id=EMAIL_APPROVER,
        is_dm=True,
        admitted=True,
        text=f"/approve-setup {view['id']} AAAA-AAAA",
    )
    assert reply == REFUSAL
    assert (await rig.service.get(view["id"]))["status"] == "pending"


async def test_the_console_can_still_decide_it_and_the_cards_close(rig: Rig) -> None:
    view = await _file_console_only(rig)

    await rig.service.approve(view["id"], content_hash=view["contentHash"], decider=CONSOLE)
    await rig.approvals.drain()

    assert (await rig.service.get(view["id"]))["status"] == "applied"
    assert len(rig.http.of("telegram", "editMessageText")) == 1


async def test_a_proposal_that_is_not_console_only_still_works_from_a_dm(rig: Rig) -> None:
    view = await rig.file()

    await rig.press_telegram(rig.tokens("telegram", "sendMessage")["approve"])

    assert view["requiresConsole"] is False
    assert (await rig.service.get(view["id"]))["status"] == "applied"


async def test_the_tool_tells_the_agent_which_proposals_only_the_console_can_decide(
    rig: Rig,
) -> None:
    import json

    from agentos.tools.builtin import setup as setup_tool
    from agentos.tools.types import CallerKind, ToolContext, current_tool_context

    setup_tool.set_setup_proposals(rig.service)
    token = current_tool_context.set(
        ToolContext(caller_kind=CallerKind.AGENT, agent_id="ops", session_key="agent:ops:c")
    )
    try:
        reply = json.loads(await setup_tool.propose_setup(summary="Self", changes=[SELF_CHANGE]))
    finally:
        current_tool_context.reset(token)
        setup_tool.set_setup_proposals(None)

    assert reply["console_only"] is True and reply["approve_in"] == ["console"]
    assert "cannot be approved from a chat" in reply["instruction"]
    assert "telegram" not in reply["instruction"]
    # The agent is told how the user unlocks the web console, and never to fetch a link itself.
    assert "agentos console --unlock" in reply["instruction"]
    assert "never ask for or repeat a link or secret" in reply["instruction"]


async def test_removing_the_requesters_own_route_without_an_agent_id_needs_the_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.gateway.config_persist.persist_config", lambda *a, **k: None)
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    other = {"channel": "telegram", "peer_kind": "group", "peer_id": "-200"}
    cfg = GatewayConfig(
        agents=[{"id": "ops"}, {"id": "editor"}],
        bindings=[
            {"agent_id": "ops", "match": GROUP},
            {"agent_id": "editor", "match": other},
        ],
    )
    service = sp.SetupProposalService(
        storage=storage,
        registry=AgentRegistry(cfg),
        session_manager=SimpleNamespace(inject_message=lambda *a, **k: _true()),
        workspace_root=tmp_path / "workspaces",
    )
    try:
        own = await service.propose(
            summary="Drop a route",
            changes=[{"op": "binding.remove", "match": GROUP}],
            agent_id="ops",
            session_key="agent:ops:chat-1",
            caller_kind="agent",
        )
        theirs = await service.propose(
            summary="Drop a route",
            changes=[{"op": "binding.remove", "match": other}],
            agent_id="ops",
            session_key="agent:ops:chat-1",
            caller_kind="agent",
        )
        moved = await service.propose(
            summary="Move a route",
            changes=[
                {"op": "binding.remove", "match": GROUP},
                {"op": "binding.add", "agent_id": "editor", "match": GROUP},
            ],
            agent_id="ops",
            session_key="agent:ops:chat-1",
            caller_kind="agent",
        )
    finally:
        await storage.close()

    assert own["requiresConsole"] is True
    assert theirs["requiresConsole"] is False
    assert moved["requiresConsole"] is True
