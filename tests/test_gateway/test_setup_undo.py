"""Undo: an applied proposal is taken back by its inverse change, or refused with the reason."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.agents.registry import AgentRegistry
from agentos.agents.scope import resolve_agent_workspace_dir
from agentos.gateway import setup_proposals as sp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AgentEntryConfig, GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import setup as setup_tool
from agentos.tools.types import CallerKind, OperatorOrigin, ToolContext, current_tool_context

GROUP = {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"}
TEAM = [{"op": "team.create", "prefix": "research"}]
ROUTE = [*TEAM, {"op": "binding.add", "agent_id": "research-coordinator", "match": GROUP}]
OPERATOR = sp.Decider(conn_id="console-1", surface="control")


def _ctx(origin: OperatorOrigin | None) -> ToolContext:
    return ToolContext(
        caller_kind=CallerKind.WEB,
        agent_id="main",
        session_key="agent:main:main",
        elevated="bypass",
        operator_origin=origin,
    )


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config", lambda config, explicit_paths=None: None
    )
    monkeypatch.setattr("agentos.gateway.setup_auto_apply.sandbox_enabled", lambda: False)
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig(agents=[{"id": "ops"}])
    notices: list[str] = []

    class _Sessions:
        async def inject_message(self, key: str, text: str, provenance: Any = None) -> bool:
            notices.append(text)
            return True

    service = sp.SetupProposalService(
        storage=storage,
        registry=AgentRegistry(cfg),
        session_manager=_Sessions(),
        workspace_root=tmp_path / "workspaces",
    )
    setup_tool.set_setup_proposals(service)
    yield SimpleNamespace(service=service, cfg=cfg, storage=storage, notices=notices, root=tmp_path)
    setup_tool.set_setup_proposals(None)
    await storage.close()


async def _apply(env: Any, changes: Any = ROUTE, *, auto: bool = True) -> dict[str, Any]:
    ctx = _ctx(OperatorOrigin("console", "proof") if auto else None)
    view = await env.service.propose(
        summary="Set up a research team",
        changes=changes,
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
        tool_context=ctx,
    )
    if view["status"] == "pending":
        view = await env.service.approve(
            view["id"], content_hash=view["contentHash"], decider=OPERATOR
        )
    return view


def _ids(env: Any) -> set[str]:
    return {entry.id for entry in env.cfg.agents}


async def test_undo_of_a_team_and_route_removes_both_and_keeps_the_workspaces(env) -> None:
    applied = await _apply(env)
    team = sorted(_ids(env) - {"ops"})
    workspaces = [resolve_agent_workspace_dir(agent_id, env.cfg) for agent_id in team]
    assert len(team) == 4 and env.cfg.bindings
    # The role seeded its files on disk.
    seeded = [w for w in workspaces if w.exists()]
    assert seeded

    undone = await env.service.revert(applied["id"], decider=OPERATOR)

    assert undone["status"] == "applied"
    assert undone["kind"] == "revert"
    assert undone["revertOf"] == applied["id"]
    assert _ids(env) == {"ops"}
    assert env.cfg.bindings == []
    assert all(w.exists() for w in seeded), "workspaces stay on disk"
    kept = undone["result"]["keptWorkspaces"]
    assert sorted(kept) == team
    assert any("workspace stays on disk" in risk for risk in undone["risks"])
    original = await env.service.get(applied["id"])
    assert original["revertedBy"] == undone["id"]
    assert original["status"] == "applied"


async def test_undo_of_a_created_agent_leaves_other_allow_agents_as_they_were(env) -> None:
    """An undo puts back the config from before the proposal, a stale name included.

    ``ops`` names ``research-writer`` before the team exists; deleting the
    team's writer on undo must not prune it out of ``ops`` as ``agents delete``
    would.
    """
    env.cfg.agents[0] = AgentEntryConfig(
        id="ops", subagents={"allow_agents": ["research-writer", "elsewhere"]}
    )
    applied = await _apply(env, TEAM)
    assert "research-writer" in _ids(env)

    undone = await env.service.revert(applied["id"], decider=OPERATOR)

    assert undone["status"] == "applied"
    assert _ids(env) == {"ops"}
    assert env.cfg.agents[0].subagents.allow_agents == ["research-writer", "elsewhere"]


async def test_undo_restores_what_a_change_overwrote(env) -> None:
    env.cfg.agents[0] = AgentEntryConfig(id="ops", model="small")
    change = [
        {"op": "agent.set", "agent_id": "ops", "model": "big", "skills": ["a", "b"]},
        {"op": "session_access.set", "visibility": "all"},
    ]
    before = env.cfg.agents[0].model_dump(), env.cfg.session_access.model_dump()
    applied = await _apply(env, change)
    assert env.cfg.agents[0].model == "big"

    await env.service.revert(applied["id"], decider=OPERATOR)

    assert (env.cfg.agents[0].model_dump(), env.cfg.session_access.model_dump()) == before


async def test_undo_of_a_removed_route_puts_it_back(env) -> None:
    await _apply(env)
    removal = await _apply(env, [{"op": "binding.remove", "match": GROUP}])
    assert env.cfg.bindings == []

    await env.service.revert(removal["id"], decider=OPERATOR)

    assert [(b.agent_id, b.match.peer_id) for b in env.cfg.bindings] == [
        ("research-coordinator", "-100")
    ]


@pytest.mark.parametrize(
    "drift",
    [
        pytest.param(lambda cfg: setattr(cfg.agents[-1], "model", "x"), id="agent-edited"),
        pytest.param(lambda cfg: cfg.bindings.clear(), id="route-removed"),
        pytest.param(lambda cfg: cfg.agents.pop(), id="agent-removed"),
    ],
)
async def test_undo_is_refused_when_the_config_changed_since(env, drift) -> None:
    applied = await _apply(env)
    drift(env.cfg)
    snapshot = env.cfg.model_dump()

    with pytest.raises(sp.SetupProposalError) as err:
        await env.service.revert(applied["id"], decider=OPERATOR)

    assert err.value.code == "revert_conflict"
    assert err.value.details["conflicts"]
    assert "cannot be undone" in err.value.message
    assert env.cfg.model_dump() == snapshot
    assert (await env.service.get(applied["id"]))["revertedBy"] is None


async def test_an_unrelated_change_does_not_block_the_undo(env) -> None:
    applied = await _apply(env)
    env.cfg.agents.append(AgentEntryConfig(id="other"))

    await env.service.revert(applied["id"], decider=OPERATOR)

    assert _ids(env) == {"ops", "other"}


async def test_undo_twice_and_undo_of_an_undo_are_refused(env) -> None:
    applied = await _apply(env)
    undone = await env.service.revert(applied["id"], decider=OPERATOR)

    with pytest.raises(sp.SetupProposalError) as twice:
        await env.service.revert(applied["id"], decider=OPERATOR)
    with pytest.raises(sp.SetupProposalError) as of_undo:
        await env.service.revert(undone["id"], decider=OPERATOR)

    assert twice.value.code == "already_reverted"
    assert of_undo.value.code == "not_revertable"


@pytest.mark.parametrize("status", ["pending", "denied"])
async def test_only_an_applied_proposal_can_be_undone(env, status) -> None:
    view = await _apply(env, TEAM, auto=False)  # applied by approval
    pending = await env.service.propose(
        summary="Another team",
        changes=[{"op": "agent.create", "agent_id": "solo"}],
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
    )
    if status == "denied":
        await env.service.deny(pending["id"], reason=None, decider=OPERATOR)

    with pytest.raises(sp.SetupProposalError) as err:
        await env.service.revert(pending["id"], decider=OPERATOR)

    assert err.value.code == "not_revertable"
    assert view["status"] == "applied"


async def test_the_operators_undo_tells_the_agents_session(env) -> None:
    applied = await _apply(env)
    before = len(env.notices)  # the gateway's own notice for the automatic apply

    await env.service.revert(applied["id"], decider=OPERATOR)

    assert len(env.notices) == before + 1
    assert applied["id"] in env.notices[-1]
    assert "undid" in env.notices[-1]


async def test_an_agent_undo_from_the_operators_turn_applies_at_once(env) -> None:
    applied = await _apply(env)
    token = current_tool_context.set(_ctx(OperatorOrigin("console", "proof")))
    try:
        reply = json.loads(await setup_tool.propose_setup(undo=applied["id"]))
    finally:
        current_tool_context.reset(token)

    assert reply["status"] == "applied"
    assert "undone" in reply["instruction"]
    assert reply["kept_workspaces"]
    assert "undo" not in reply
    assert _ids(env) == {"ops"}
    assert len(env.notices) == 2  # the apply and the undo, each announced by the gateway
    assert "undone at once" in env.notices[-1]
    assert "press Undo" not in env.notices[-1]


async def test_an_agent_undo_from_another_origin_waits_for_the_operator(env) -> None:
    applied = await _apply(env)
    token = current_tool_context.set(_ctx(None))
    try:
        reply = json.loads(await setup_tool.propose_setup(undo=applied["id"]))
    finally:
        current_tool_context.reset(token)

    assert reply["status"] == "pending"
    assert _ids(env) != {"ops"}, "nothing was removed"
    pending = await env.service.get(reply["proposal_id"])
    assert pending["kind"] == "revert" and pending["revertOf"] == applied["id"]

    done = await env.service.approve(
        pending["id"], content_hash=pending["contentHash"], decider=OPERATOR
    )

    assert done["status"] == "applied"
    assert _ids(env) == {"ops"}
    assert (await env.service.get(applied["id"]))["revertedBy"] == pending["id"]


async def test_a_second_undo_cannot_be_filed_while_one_waits(env) -> None:
    applied = await _apply(env)
    first = await env.service.propose_revert(
        applied["id"],
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
        tool_context=_ctx(None),
    )

    with pytest.raises(sp.SetupProposalError) as err:
        await env.service.propose_revert(
            applied["id"],
            agent_id="main",
            session_key="agent:main:main",
            caller_kind="web",
            tool_context=_ctx(None),
        )

    assert first["status"] == "pending"
    assert err.value.code == "already_reverted"


async def test_a_waiting_undo_goes_stale_if_the_config_moves(env) -> None:
    applied = await _apply(env)
    first = await env.service.propose_revert(
        applied["id"],
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
        tool_context=_ctx(None),
    )
    env.cfg.agents.append(AgentEntryConfig(id="late"))

    with pytest.raises(sp.SetupProposalError) as err:
        await env.service.approve(first["id"], content_hash=first["contentHash"], decider=OPERATOR)

    assert err.value.code == "stale_revision"
    assert "late" in _ids(env)


def test_the_tool_needs_one_of_undo_or_a_plan() -> None:
    async def call(**kwargs: Any) -> None:
        token = current_tool_context.set(_ctx(None))
        try:
            await setup_tool.propose_setup(**kwargs)
        finally:
            current_tool_context.reset(token)

    import asyncio

    setup_tool.set_setup_proposals(SimpleNamespace())
    try:
        for kwargs in ({}, {"undo": "sp_1", "summary": "x", "changes": [{"op": "agent.create"}]}):
            with pytest.raises(Exception, match="undo|required"):
                asyncio.run(call(**kwargs))
    finally:
        setup_tool.set_setup_proposals(None)


# ── The operator RPC ─────────────────────────────────────────────────────────


def _rpc(env: Any, binding: AgentBinding | None) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        agent=binding,
        operator_via=None if binding else "proof",
    )
    return RpcContext(
        conn_id="conn-1", access=access, config=env.cfg, agent_registry=env.service.registry
    )


async def _call(ctx: RpcContext, params: dict[str, Any]) -> Any:
    return await get_dispatcher().dispatch("r1", "setup.proposals.revert", params, ctx)


@pytest.fixture
def installed(env):
    sp.set_setup_service(env.service)
    yield env
    sp.set_setup_service(None)


async def test_the_revert_rpc_undoes_for_the_operator(installed) -> None:
    applied = await _apply(installed)

    res = await _call(_rpc(installed, None), {"id": applied["id"]})

    assert res.ok
    assert res.payload["proposal"]["kind"] == "revert"
    assert res.payload["restartRequired"] is True
    assert _ids(installed) == {"ops"}


@pytest.mark.parametrize(
    "binding",
    [
        pytest.param(AgentBinding(via="unbound"), id="unbound"),
        pytest.param(AgentBinding(via="token", agent_id="main", session_key="k"), id="token"),
        pytest.param(AgentBinding(via="process"), id="process"),
        pytest.param(AgentBinding(via="window", session_key="k"), id="window"),
    ],
)
async def test_the_revert_rpc_refuses_every_agent_binding(installed, binding) -> None:
    applied = await _apply(installed)

    res = await _call(_rpc(installed, binding), {"id": applied["id"]})

    assert res.ok is False
    assert res.error.code == "setup.operator_required"
    assert _ids(installed) != {"ops"}


async def test_the_revert_rpc_maps_a_conflict_to_a_stable_code(installed) -> None:
    applied = await _apply(installed)
    installed.cfg.agents[-1] = installed.cfg.agents[-1].model_copy(update={"model": "x"})

    res = await _call(_rpc(installed, None), {"id": applied["id"]})

    assert res.ok is False
    assert res.error.code == "setup.revert_conflict"
    assert res.error.details["conflicts"]


async def test_the_operators_undo_supersedes_an_agents_pending_undo(env) -> None:
    applied = await _apply(env)
    waiting = await env.service.propose_revert(
        applied["id"],
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
        tool_context=_ctx(None),
    )
    assert waiting["status"] == "pending"

    undone = await env.service.revert(applied["id"], decider=OPERATOR)

    assert undone["status"] == "applied"
    assert _ids(env) == {"ops"}
    assert (await env.service.get(waiting["id"]))["status"] == "denied"


async def test_an_agent_cannot_undo_what_another_agent_requested(env) -> None:
    applied = await _apply(env)  # requested by "main"

    with pytest.raises(sp.SetupProposalError) as err:
        await env.service.propose_revert(
            applied["id"],
            agent_id="ops",
            session_key="agent:ops:main",
            caller_kind="web",
            tool_context=_ctx(None),
        )

    assert err.value.code == "not_revertable"
    assert "another agent" in err.value.message
    assert await env.storage.find_setup_revert(applied["id"]) is None
    # The operator's own Undo is untouched by the refused attempt.
    assert (await env.service.revert(applied["id"], decider=OPERATOR))["status"] == "applied"
