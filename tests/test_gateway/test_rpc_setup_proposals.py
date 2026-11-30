"""The ``setup.proposals.*`` RPCs: who may read, who may decide, and what a decision does."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.gateway import setup_proposals as sp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.session.storage import SessionStorage

PROPOSER = {"agent_id": "main", "session_key": "agent:main:chat-1", "caller_kind": "agent"}

#: The bindings a connection can carry. ``unbound`` is what a connection with no
#: secret gets: the loopback console, and also an agent process that lost its token.
AGENT_BINDINGS = [
    pytest.param(
        AgentBinding(via="token", agent_id="main", session_key="agent:main:x"), id="token"
    ),
    pytest.param(AgentBinding(via="process", session_key="agent:main:x"), id="process"),
    pytest.param(AgentBinding(via="window", session_key="agent:main:x"), id="exec-window"),
]


def _ctx(cfg: GatewayConfig, registry: AgentRegistry, binding: AgentBinding | None = None):
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        agent=binding,
    )
    return RpcContext(conn_id="conn-1", access=access, config=cfg, agent_registry=registry)


async def _call(ctx: RpcContext, method: str, params: dict[str, Any] | None = None):
    return await get_dispatcher().dispatch("r1", method, params or {}, ctx)


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    writes: list[set[str]] = []
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config",
        lambda config, explicit_paths=None: writes.append(set(explicit_paths or ())),
    )
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg)
    service = sp.SetupProposalService(
        storage=storage,
        registry=registry,
        workspace_root=tmp_path / "workspaces",
    )
    sp.set_setup_service(service)
    view = await service.propose(
        summary="Add a research agent",
        changes=[{"op": "agent.create", "agent_id": "research"}],
        **PROPOSER,
    )
    yield SimpleNamespace(cfg=cfg, registry=registry, service=service, view=view, writes=writes)
    sp.set_setup_service(None)
    await storage.close()


# ── Who may decide ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("binding", AGENT_BINDINGS)
async def test_an_agent_bound_connection_cannot_approve(env: SimpleNamespace, binding) -> None:
    ctx = _ctx(env.cfg, env.registry, binding)

    res = await _call(
        ctx,
        "setup.proposals.approve",
        {"id": env.view["id"], "contentHash": env.view["contentHash"]},
    )

    assert res.ok is False
    assert res.error.code == "setup.operator_required"
    assert res.error.details["via"] == binding.via
    assert env.cfg.agents == []
    stored = await env.service.get(env.view["id"])
    assert stored["status"] == "pending"


@pytest.mark.parametrize("binding", AGENT_BINDINGS)
async def test_an_agent_bound_connection_cannot_deny(env: SimpleNamespace, binding) -> None:
    res = await _call(
        _ctx(env.cfg, env.registry, binding), "setup.proposals.deny", {"id": env.view["id"]}
    )

    assert res.error.code == "setup.operator_required"
    assert (await env.service.get(env.view["id"]))["status"] == "pending"


async def test_an_unbound_connection_may_read_but_not_decide(env: SimpleNamespace) -> None:
    """G2: ``unbound`` proves no operator, so it can view but never approve or deny."""
    unbound = _ctx(env.cfg, env.registry, AgentBinding(via="unbound"))

    listed = await _call(unbound, "setup.proposals.list", {})
    got = await _call(unbound, "setup.proposals.get", {"id": env.view["id"]})
    approved = await _call(
        unbound,
        "setup.proposals.approve",
        {"id": env.view["id"], "contentHash": env.view["contentHash"]},
    )
    denied = await _call(unbound, "setup.proposals.deny", {"id": env.view["id"]})

    assert listed.ok and [p["id"] for p in listed.payload["proposals"]] == [env.view["id"]]
    assert got.ok and got.payload["proposal"]["id"] == env.view["id"]
    assert approved.error.code == "setup.operator_required"
    assert denied.error.code == "setup.operator_required"
    assert env.cfg.agents == []


@pytest.mark.parametrize("binding", AGENT_BINDINGS)
async def test_an_agent_cannot_read_proposals_either(env: SimpleNamespace, binding) -> None:
    ctx = _ctx(env.cfg, env.registry, binding)

    listed = await _call(ctx, "setup.proposals.list", {})
    got = await _call(ctx, "setup.proposals.get", {"id": env.view["id"]})

    assert listed.error.code == "setup.operator_required"
    assert got.error.code == "setup.operator_required"


async def test_a_queued_or_wake_turn_inside_an_exec_window_cannot_decide(
    env: SimpleNamespace,
) -> None:
    """A turn resumed by a wake, a cron or a queued message runs inside an exec window."""
    wake = _ctx(env.cfg, env.registry, AgentBinding(via="window", session_key="agent:main:wake"))

    res = await _call(
        wake,
        "setup.proposals.approve",
        {"id": env.view["id"], "contentHash": env.view["contentHash"]},
    )

    assert res.error.code == "setup.operator_required"
    assert env.writes == []


# ── The operator's decision ──────────────────────────────────────────────────


async def test_the_operator_approves_with_the_hash_get_returned(env: SimpleNamespace) -> None:
    operator = _ctx(env.cfg, env.registry)
    got = await _call(operator, "setup.proposals.get", {"id": env.view["id"]})
    content_hash = got.payload["proposal"]["contentHash"]

    res = await _call(
        operator,
        "setup.proposals.approve",
        {"id": env.view["id"], "contentHash": content_hash},
    )

    assert res.ok, res.error
    assert res.payload["restartRequired"] is True
    proposal = res.payload["proposal"]
    assert proposal["status"] == "applied"
    assert proposal["decidedBy"]["kind"] == "operator"
    assert proposal["decidedBy"]["connId"] == "conn-1"
    assert proposal["result"]["restartReasons"] == ["agents"]
    assert [a.id for a in env.cfg.agents] == ["research"]
    assert env.cfg.agents[0].created_via == "agent_proposal"
    assert env.cfg.agents[0].created_by == "main"


async def test_a_wrong_hash_is_refused_over_rpc(env: SimpleNamespace) -> None:
    res = await _call(
        _ctx(env.cfg, env.registry),
        "setup.proposals.approve",
        {"id": env.view["id"], "contentHash": "f" * 64},
    )

    assert res.error.code == "setup.hash_mismatch"
    assert env.cfg.agents == []


async def test_a_second_approval_is_refused_over_rpc(env: SimpleNamespace) -> None:
    operator = _ctx(env.cfg, env.registry)
    params = {"id": env.view["id"], "contentHash": env.view["contentHash"]}
    assert (await _call(operator, "setup.proposals.approve", params)).ok

    again = await _call(operator, "setup.proposals.approve", params)

    assert again.error.code == "setup.already_decided"
    assert again.error.details["status"] == "applied"


async def test_the_operator_denies_with_a_reason(env: SimpleNamespace) -> None:
    res = await _call(
        _ctx(env.cfg, env.registry),
        "setup.proposals.deny",
        {"id": env.view["id"], "reason": "wait for next month"},
    )

    assert res.ok
    assert res.payload["proposal"]["status"] == "denied"
    assert res.payload["proposal"]["result"] == {"reason": "wait for next month"}


async def test_list_filters_by_status_and_validates_its_input(env: SimpleNamespace) -> None:
    operator = _ctx(env.cfg, env.registry)

    pending = await _call(operator, "setup.proposals.list", {"status": "pending"})
    bogus = await _call(operator, "setup.proposals.list", {"status": "maybe"})
    bad_limit = await _call(operator, "setup.proposals.list", {"limit": 0})

    assert [p["id"] for p in pending.payload["proposals"]] == [env.view["id"]]
    assert not bogus.ok
    assert not bad_limit.ok


async def test_approve_requires_the_content_hash(env: SimpleNamespace) -> None:
    res = await _call(
        _ctx(env.cfg, env.registry), "setup.proposals.approve", {"id": env.view["id"]}
    )

    assert not res.ok
    assert env.cfg.agents == []


async def test_the_rpcs_report_unavailable_without_a_service(env: SimpleNamespace) -> None:
    sp.set_setup_service(None)

    res = await _call(_ctx(env.cfg, env.registry), "setup.proposals.list", {})

    assert not res.ok


def test_the_operator_helpers_are_public_names_of_rpc_setup() -> None:
    from agentos.gateway import rpc_setup

    assert callable(rpc_setup.require_operator) and callable(rpc_setup.proposal_id_param)
    assert not hasattr(rpc_setup, "_decider") and not hasattr(rpc_setup, "_proposal_id")


@pytest.mark.parametrize("binding", AGENT_BINDINGS)
def test_require_operator_refuses_an_agent_and_names_the_action(binding: AgentBinding) -> None:
    from agentos.gateway.rpc import RpcHandlerError
    from agentos.gateway.rpc_setup import require_operator

    cfg = GatewayConfig()
    with pytest.raises(RpcHandlerError) as refused:
        require_operator(_ctx(cfg, AgentRegistry(cfg), binding), "Deciding a thing")

    assert refused.value.code == "setup.operator_required"
    assert "Deciding a thing" in refused.value.message


def test_require_operator_returns_the_decider_for_a_proved_operator() -> None:
    from agentos.gateway.rpc_setup import require_operator

    cfg = GatewayConfig()

    decider = require_operator(_ctx(cfg, AgentRegistry(cfg)), "Deciding a thing")

    assert decider.conn_id == "conn-1" and decider.surface == "control"


@pytest.mark.parametrize("params", [None, {}, {"id": ""}, {"id": 3}, {"id": "  "}, []])
def test_proposal_id_param_rejects_what_is_not_an_id(params: Any) -> None:
    from agentos.gateway.rpc_setup import proposal_id_param

    with pytest.raises(ValueError):
        proposal_id_param(params)


def test_proposal_id_param_strips_the_id() -> None:
    from agentos.gateway.rpc_setup import proposal_id_param

    assert proposal_id_param({"id": " sp_0123456789abcdef "}) == "sp_0123456789abcdef"
