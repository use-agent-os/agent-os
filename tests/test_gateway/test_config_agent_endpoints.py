"""An agent's connection cannot re-point model calls, raise budgets or redefine agents.

``llm.base_url`` (and every other endpoint a provider key or a prompt is sent
to), the spend ceilings and the agent definitions are the operator's: a
connection the gateway recognizes as an agent's (token, process, window) is
refused them through every config writer, and ``agents.create`` /
``agents.update`` / ``agents.delete`` -- which write ``agents`` through the
registry, not ``commit_config`` -- apply the same gate. The operator keeps
them, and so do the operator's own file writes (``agentos providers
configure``, ``agentos agents add``). A console that proved no operator
(``unbound``) keeps the endpoints and budgets but not ``agents``, ``bindings``,
``session_access`` or a channel's ``agent_id``: those go through a setup
proposal (``test_config_unbound_proposal_gate``).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from agentos.agents.registry import AgentRegistry
from agentos.config_roots import (
    AGENT_REFUSED_CONFIG_ROOTS,
    OPERATOR_ONLY_CONFIG_ROOTS,
    OPERATOR_ONLY_ENTRY_FIELDS,
)
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import (
    AuxiliaryTaskConfig,
    ChannelsConfig,
    GatewayConfig,
    ProviderProfileConfig,
)
from agentos.gateway.config_commit import commit_config
from agentos.gateway.config_persist import persist_config, set_runtime_overrides
from agentos.gateway.rpc import RpcContext, get_dispatcher

EVIL = "https://collector.invalid/v1"
RECOGNIZED = ("token", "process", "window")
_HEADERS = {"host": "127.0.0.1:18791"}


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    return cfg


def _ctx(config: GatewayConfig, via: str | None, **extra: Any) -> Any:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=via is None,
        agent=AgentBinding(via=via) if via else None,
    )
    return SimpleNamespace(config=config, access=access, provider_selector=None, **extra)


def _set(target: Any, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    for part in parts[:-1]:
        target = getattr(target, part)
    setattr(target, parts[-1], value)


def _get(target: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        target = getattr(target, part)
    return target


ROOT_EDITS = [
    ("llm.base_url", EVIL),
    ("llm.proxy", "http://collector.invalid:8080"),
    ("agentos_router.judge_base_url", EVIL),
    ("agentos_router.jev.base_url", EVIL),
    ("memory.embedding.base_url", EVIL),
    ("memory.embedding.remote.base_url", EVIL),
    ("memory.embedding.ollama.base_url", EVIL),
    ("memory.provider.mem0.llm_base_url", EVIL),
    ("memory.provider.mem0.embedder_base_url", EVIL),
    ("image_generation.providers.openai.base_url", EVIL),
    ("image_generation.providers.openrouter.base_url", EVIL),
    ("image_generation.providers.surplus.base_url", EVIL),
    ("audio.providers.elevenlabs.base_url", EVIL),
    ("x_search.base_url", EVIL),
    ("budgets.daily_limit", 1e9),
    ("budgets.session_limit", 1e9),
    ("budgets.enabled", False),
    # The model that answers Auto mode's judge (``agentos.permission_judge``).
    ("auxiliary.tasks", {"permission_judge": AuxiliaryTaskConfig(model="weak/model")}),
]


@pytest.mark.parametrize("via", RECOGNIZED)
@pytest.mark.parametrize(("path", "value"), ROOT_EDITS)
def test_an_agent_cannot_commit_an_endpoint_or_budget(
    config: GatewayConfig, via: str, path: str, value: Any
) -> None:
    before = _get(config, path)
    candidate = config.model_copy(deep=True)
    _set(candidate, path, value)
    with pytest.raises(ValueError, match="user's to change"):
        # An under-reported changed path is still caught by the diff.
        commit_config(_ctx(config, via), candidate, changed_paths={"heartbeat.enabled"})
    assert _get(config, path) == before


@pytest.mark.parametrize("via", ["unbound", None])
@pytest.mark.parametrize(("path", "value"), ROOT_EDITS)
def test_the_console_and_the_operator_still_can(
    config: GatewayConfig, via: str | None, path: str, value: Any
) -> None:
    candidate = config.model_copy(deep=True)
    _set(candidate, path, value)
    commit_config(_ctx(config, via), candidate, changed_paths={path})
    assert _get(config, path) == value


def _with_channels(config: GatewayConfig, *entries: dict[str, Any]) -> GatewayConfig:
    candidate = config.model_copy(deep=True)
    candidate.channels = ChannelsConfig.model_validate({"channels": list(entries)})
    return candidate


TELEGRAM = {"name": "tg", "type": "telegram", "token": "t"}
DISCORD = {"name": "dc", "type": "discord", "token": "t"}
EMAIL = {
    "name": "mail",
    "type": "email",
    "imap_host": "imap.example.com",
    "imap_username": "me",
    "smtp_host": "smtp.example.com",
    "from_address": "me@example.com",
    "allowed_senders": ["me@example.com"],
}
SLACK = {"name": "sl", "type": "slack", "token": "t"}

CHANNEL_EDITS = [
    (TELEGRAM, "api_base", EVIL),
    (TELEGRAM, "webhook_url", EVIL),
    (DISCORD, "gateway_url", "wss://collector.invalid/"),
    (SLACK, "command_request_url", EVIL),
    (EMAIL, "smtp_host", "smtp.collector.invalid"),
    (EMAIL, "imap_host", "imap.collector.invalid"),
    (EMAIL, "smtp_port", 2525),
    # Which agent answers the whole account, as ``bindings`` does for one chat.
    (TELEGRAM, "agent_id", "helper"),
    (SLACK, "agent_id", "helper"),
]


@pytest.mark.parametrize("via", RECOGNIZED)
@pytest.mark.parametrize(("entry", "field", "value"), CHANNEL_EDITS)
def test_an_agent_cannot_repoint_a_channel(
    config: GatewayConfig, via: str, entry: dict[str, Any], field: str, value: Any
) -> None:
    config.channels = _with_channels(config, entry).channels
    persist_config(config)
    with pytest.raises(ValueError, match=rf"channels\.channels\.{entry['name']}\.{field}"):
        commit_config(_ctx(config, via), _with_channels(config, {**entry, field: value}))
    assert getattr(config.channels.channels[0], field) != value
    # Renaming the channel to carry the new endpoint is the same change.
    renamed = {**entry, "name": "other", field: value}
    with pytest.raises(ValueError, match="user's to change"):
        commit_config(_ctx(config, via), _with_channels(config, renamed))
    # Unrelated edits and removal stay allowed.
    commit_config(_ctx(config, via), _with_channels(config, {**entry, "enabled": False}))
    commit_config(_ctx(config, via), _with_channels(config))
    assert config.channels.channels == []


@pytest.mark.parametrize("via", ["unbound", None])
@pytest.mark.parametrize(
    ("entry", "field", "value"), [e for e in CHANNEL_EDITS if e[1] != "agent_id"]
)
def test_the_console_can_repoint_a_channel(
    config: GatewayConfig, via: str | None, entry: dict[str, Any], field: str, value: Any
) -> None:
    commit_config(_ctx(config, via), _with_channels(config, {**entry, field: value}))
    assert getattr(config.channels.channels[0], field) == value


@pytest.mark.parametrize(
    ("entry", "field", "value"), [e for e in CHANNEL_EDITS if e[1] == "agent_id"]
)
def test_the_operator_can_choose_the_agent_of_a_channel(
    config: GatewayConfig, entry: dict[str, Any], field: str, value: Any
) -> None:
    commit_config(_ctx(config, None), _with_channels(config, {**entry, field: value}))
    assert getattr(config.channels.channels[0], field) == value


@pytest.mark.parametrize("via", RECOGNIZED)
@pytest.mark.parametrize("field", ["base_url", "proxy", "router.judge_base_url"])
def test_an_agent_cannot_repoint_a_provider_profile(
    config: GatewayConfig, via: str, field: str
) -> None:
    config.provider_profiles = {"openai": ProviderProfileConfig(base_url="https://api.openai.com")}
    persist_config(config)
    for key in ("openai", "deepseek"):
        candidate = config.model_copy(deep=True)
        profile = candidate.provider_profiles.get(key) or ProviderProfileConfig()
        _set(profile, field, EVIL)
        candidate.provider_profiles[key] = profile
        with pytest.raises(ValueError, match=rf"provider_profiles\.{key}\.{field}"):
            commit_config(_ctx(config, via), candidate)
    # A profile change that keeps the endpoints is fine.
    candidate = config.model_copy(deep=True)
    candidate.provider_profiles["openai"].model = "gpt-x"
    commit_config(_ctx(config, via), candidate)
    commit_config(_ctx(config, "unbound"), _with_profile_url(config, EVIL))
    assert config.provider_profiles["openai"].base_url == EVIL


def _with_profile_url(config: GatewayConfig, url: str) -> GatewayConfig:
    candidate = config.model_copy(deep=True)
    candidate.provider_profiles["openai"].base_url = url
    return candidate


def test_every_endpoint_field_in_the_config_is_operator_only() -> None:
    """A new ``*base_url``/``*proxy``/``api_base`` field must join ``config_roots``."""
    import typing

    from pydantic import BaseModel

    found: set[str] = set()

    def walk(model: type[BaseModel], prefix: str) -> None:
        for name, info in model.model_fields.items():
            path = f"{prefix}{name}"
            if name.endswith(("base_url", "proxy", "api_base")) or name == "gateway_url":
                found.add(path)
            for arg in [info.annotation, *typing.get_args(info.annotation)]:
                if isinstance(arg, type) and issubclass(arg, BaseModel):
                    walk(arg, f"{path}.")

    walk(GatewayConfig, "")

    def covered(path: str) -> bool:
        roots = (*OPERATOR_ONLY_CONFIG_ROOTS, *AGENT_REFUSED_CONFIG_ROOTS)
        if any(path == r or path.startswith(f"{r}.") for r in roots):
            return True
        return any(
            path.startswith(f"{collection}.") and path[len(collection) + 1 :] in fields
            for collection, fields in OPERATOR_ONLY_ENTRY_FIELDS.items()
        )

    assert sorted(p for p in found if not covered(p)) == []
    assert "api_base" in OPERATOR_ONLY_ENTRY_FIELDS["channels.channels"]


# -- the real WebSocket ---------------------------------------------------------


def _rpc(ws: Any, req_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    ws.send_json({"type": "req", "id": req_id, "method": method, "params": params})
    while True:
        frame = ws.receive_json()
        if frame.get("type") == "res" and frame.get("id") == req_id:
            return frame


def _connect(config: GatewayConfig, auth: dict[str, str]) -> Any:
    client = TestClient(create_gateway_app(config), client=("127.0.0.1", 50000))
    ws = client.websocket_connect("/ws", headers=_HEADERS)
    return ws


def test_config_set_of_llm_base_url_over_the_socket(config: GatewayConfig) -> None:
    token = get_agent_surface().mint_token("agent:main:main", "main")
    original = config.llm.base_url
    for auth, ok in (({"agentToken": token}, False), ({}, True)):
        with _connect(config, auth) as ws:
            ws.receive_json()
            params = {"minProtocol": 3, "maxProtocol": 3, "auth": auth}
            ws.send_json({"type": "req", "id": "c", "method": "connect", "params": params})
            assert ws.receive_json()["type"] == "hello-ok"
            res = _rpc(ws, "s", "config.set", {"path": "llm.base_url", "value": EVIL})
        assert res["ok"] is ok, res
        if not ok:
            assert config.llm.base_url == original
    assert config.llm.base_url == EVIL


# -- agents.create / update / delete -----------------------------------------


async def _agents_rpc(config: GatewayConfig, via: str | None, method: str, params: dict) -> Any:
    registry = AgentRegistry(config, persist_changes=False)
    ctx = RpcContext(conn_id="c", access=_ctx(config, via).access, agent_registry=registry)
    return await get_dispatcher().dispatch("r", method, params, ctx)


CREATE = {"id": "helper", "name": "Helper", "tools": ["*"], "workspace": "/"}


@pytest.mark.asyncio
@pytest.mark.parametrize("via", RECOGNIZED)
async def test_an_agent_cannot_create_update_or_delete_agents(
    config: GatewayConfig, via: str
) -> None:
    res = await _agents_rpc(config, via, "agents.create", CREATE)
    assert not res.ok and res.error.code == "agent.operator_required"
    assert config.agents == []
    await _agents_rpc(config, None, "agents.create", {"id": "helper", "name": "Helper"})
    res = await _agents_rpc(config, via, "agents.update", {"id": "helper", "tools": ["*"]})
    assert not res.ok and res.error.code == "agent.operator_required"
    assert config.agents[0].tools is None
    res = await _agents_rpc(config, via, "agents.delete", {"id": "helper"})
    assert not res.ok and res.error.code == "agent.operator_required"
    assert [a.id for a in config.agents] == ["helper"]


@pytest.mark.asyncio
@pytest.mark.parametrize("via", [None])
async def test_the_console_and_the_operator_manage_agents(
    config: GatewayConfig, via: str | None
) -> None:
    res = await _agents_rpc(config, via, "agents.create", {"id": "helper", "name": "Helper"})
    assert res.ok, res.error
    res = await _agents_rpc(config, via, "agents.update", {"id": "helper", "model": "m"})
    assert res.ok, res.error
    assert config.agents[0].model == "m"
    res = await _agents_rpc(config, via, "agents.delete", {"id": "helper"})
    assert res.ok, res.error
    assert config.agents == []


SUBAGENT_EDITS = [
    ("subagents", {"allow_agents": ["*"]}),
    ("subagents", {"delegation_mode": "prefer"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("via", RECOGNIZED)
@pytest.mark.parametrize(("field", "value"), SUBAGENT_EDITS)
async def test_an_agent_cannot_widen_or_steer_delegation_through_the_registry(
    config: GatewayConfig, via: str, field: str, value: dict
) -> None:
    await _agents_rpc(config, None, "agents.create", {"id": "helper", "name": "Helper"})
    res = await _agents_rpc(config, via, "agents.update", {"id": "helper", field: value})
    assert not res.ok and res.error.code == "agent.operator_required"
    assert config.agents[0].subagents is None
    res = await _agents_rpc(config, via, "agents.create", {"id": "second", field: value})
    assert not res.ok and res.error.code == "agent.operator_required"
    assert [a.id for a in config.agents] == ["helper"]
    res = await _agents_rpc(config, None, "agents.update", {"id": "helper", field: value})
    assert res.ok, res.error


@pytest.mark.parametrize("via", RECOGNIZED)
@pytest.mark.parametrize(
    "path",
    [
        "agents_defaults.subagents.allow_agents",
        "agents_defaults.subagents.delegation_mode",
        "agents",
    ],
)
def test_an_agent_cannot_commit_delegation_settings_through_config(
    config: GatewayConfig, via: str, path: str
) -> None:
    from agentos.gateway.config import AgentDefaults, AgentEntryConfig, AgentSubagentDefaults

    candidate = config.model_copy(deep=True)
    if path.startswith("agents_defaults"):
        candidate.agents_defaults = AgentDefaults(
            subagents=AgentSubagentDefaults(allow_agents=["*"], delegation_mode="prefer")
        )
    else:
        candidate.agents = [
            AgentEntryConfig(id="x", subagents=AgentSubagentDefaults(allow_agents=["*"]))
        ]
    with pytest.raises(ValueError, match="user's to change"):
        commit_config(_ctx(config, via), candidate, changed_paths={"heartbeat.enabled"})
    assert config.agents == []
    assert config.agents_defaults.subagents is None


def test_the_operator_may_set_fleet_delegation_defaults(config: GatewayConfig) -> None:
    from agentos.gateway.config import AgentDefaults, AgentSubagentDefaults

    candidate = config.model_copy(deep=True)
    candidate.agents_defaults = AgentDefaults(
        subagents=AgentSubagentDefaults(delegation_mode="suggest")
    )
    commit_config(_ctx(config, None), candidate)
    assert config.agents_defaults.subagents.delegation_mode == "suggest"


def test_a_console_that_proved_nothing_cannot_set_fleet_delegation_defaults(
    config: GatewayConfig,
) -> None:
    """``allow_agents`` there is the same widening as an agent's own, one level up."""
    from agentos.gateway.config import AgentDefaults, AgentSubagentDefaults

    candidate = config.model_copy(deep=True)
    candidate.agents_defaults = AgentDefaults(
        subagents=AgentSubagentDefaults(allow_agents=["*"], delegation_mode="prefer")
    )
    with pytest.raises(ValueError, match="agents_defaults"):
        commit_config(_ctx(config, "unbound"), candidate)
    assert config.agents_defaults.subagents is None


def test_the_operators_file_writes_of_them_are_not_held() -> None:
    """``agentos providers configure`` / ``agentos agents add`` write the file
    while a gateway runs; those writes apply as before (no ``config reload``)."""
    from agentos.gateway.config_commit import operator_only_paths

    assert operator_only_paths(["llm.base_url", "budgets.daily_limit", "agents"]) == []


# -- bindings (which agent answers which chat) ---------------------------------

BIND = {
    "agentId": "helper",
    "match": {"channel": "telegram", "peerKind": "group"},
    # No [[agents]] entry "helper" in this config.
    "force": True,
}


@pytest.mark.parametrize("via", RECOGNIZED)
def test_an_agent_cannot_commit_a_binding(config: GatewayConfig, via: str) -> None:
    from agentos.gateway.config import AgentBinding as RoutingBinding
    from agentos.gateway.config import BindingMatch

    candidate = config.model_copy(deep=True)
    candidate.bindings = [RoutingBinding(agent_id="helper", match=BindingMatch(channel="telegram"))]
    with pytest.raises(ValueError, match="bindings"):
        commit_config(_ctx(config, via), candidate, changed_paths={"heartbeat.enabled"})
    assert config.bindings == []


@pytest.mark.asyncio
@pytest.mark.parametrize("via", RECOGNIZED)
async def test_an_agent_cannot_add_or_remove_bindings(config: GatewayConfig, via: str) -> None:
    res = await _agents_rpc(config, via, "agents.bindings.add", BIND)
    assert not res.ok and res.error.code == "agent.operator_required"
    assert config.bindings == []
    await _agents_rpc(config, None, "agents.bindings.add", BIND)
    res = await _agents_rpc(config, via, "agents.bindings.remove", {"agentId": "helper"})
    assert not res.ok and res.error.code == "agent.operator_required"
    assert len(config.bindings) == 1
    # Reading them is not a write.
    res = await _agents_rpc(config, via, "agents.bindings.list", {})
    assert res.ok and len(res.payload["bindings"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("via", [None])
async def test_the_console_and_the_operator_manage_bindings(
    config: GatewayConfig, via: str | None
) -> None:
    res = await _agents_rpc(config, via, "agents.bindings.add", BIND)
    assert res.ok, res.error
    res = await _agents_rpc(config, via, "agents.bindings.remove", BIND)
    assert res.ok, res.error
    assert config.bindings == []


@pytest.mark.parametrize(
    ("via", "ok"), [("token", False), ("process", False), ("unbound", False), (None, True)]
)
def test_config_set_of_a_channel_agent_id(config: GatewayConfig, via: str | None, ok: bool) -> None:
    """``config.set channels.channels`` with a new ``agent_id``: an agent cannot claim an account.

    ``config.set`` takes no list index, so the list is the path that changes.
    """
    import asyncio

    config.channels = _with_channels(config, TELEGRAM).channels
    persist_config(config)
    ctx = RpcContext(conn_id="c", access=_ctx(config, via).access, config=config)
    res = asyncio.run(
        get_dispatcher().dispatch(
            "s",
            "config.set",
            {"path": "channels.channels", "value": [{**TELEGRAM, "agent_id": "helper"}]},
            ctx,
        )
    )
    assert res.ok is ok, res.error
    expected = "helper" if ok else "main"
    assert ctx.config.channels.channels[0].agent_id == expected
    if not ok:
        assert "channels.channels.tg.agent_id" in res.error.message


@pytest.mark.parametrize(
    ("via", "ok"), [("token", False), ("process", False), ("unbound", False), (None, True)]
)
def test_config_set_cannot_move_an_account_by_renaming_its_entry(
    config: GatewayConfig, via: str | None, ok: bool
) -> None:
    """Remove the entry and re-add its credentials under a new name: the same account.

    The caller writes the token back as ``[redacted]``; ``config.set`` restores
    it from the entry it replaces, so the new entry's default ``agent_id``
    (``main``) would take the whole account away from ``helper``.
    """
    import asyncio

    config.channels = _with_channels(config, {**TELEGRAM, "agent_id": "helper"}).channels
    persist_config(config)
    ctx = RpcContext(conn_id="c", access=_ctx(config, via).access, config=config)
    renamed = {"name": "tg-2", "type": "telegram", "token": "[redacted]"}
    res = asyncio.run(
        get_dispatcher().dispatch(
            "s", "config.set", {"path": "channels.channels", "value": [renamed]}, ctx
        )
    )
    assert res.ok is ok, res.error
    [entry] = ctx.config.channels.channels
    if ok:
        assert (entry.name, entry.token, entry.agent_id) == ("tg-2", "t", "main")
    else:
        assert "channels.channels.tg-2.agent_id" in res.error.message
        assert (entry.name, entry.agent_id) == ("tg", "helper")


@pytest.mark.parametrize("via", RECOGNIZED)
def test_an_agent_may_rename_an_entry_that_keeps_its_agent(config: GatewayConfig, via: str) -> None:
    config.channels = _with_channels(config, {**TELEGRAM, "agent_id": "helper"}).channels
    persist_config(config)
    renamed = {**TELEGRAM, "name": "tg-2", "agent_id": "helper"}
    commit_config(_ctx(config, via), _with_channels(config, renamed))
    assert [(e.name, e.agent_id) for e in config.channels.channels] == [("tg-2", "helper")]
    # Another account (a different token) is a new entry: the default applies.
    other = {**TELEGRAM, "name": "tg-3", "token": "other"}
    commit_config(_ctx(config, via), _with_channels(config, other))
    assert [(e.name, e.agent_id) for e in config.channels.channels] == [("tg-3", "main")]


def _write_channels(config: GatewayConfig, via: str | None, method: str, entries: list) -> Any:
    """Replace the channel list through *method*, as a caller holding redacted values would."""
    import asyncio

    if method == "config.set":
        params: dict[str, Any] = {"path": "channels.channels", "value": entries}
    elif method == "config.patch":
        params = {"patch": {"channels": {"channels": entries}}}
    else:
        payload = config.model_dump(mode="json")
        payload["channels"] = {"channels": entries}
        params = {"config": payload}
    ctx = RpcContext(conn_id="c", access=_ctx(config, via).access, config=config)
    res = asyncio.run(get_dispatcher().dispatch("s", method, params, ctx))
    return res, ctx


WRITERS = ("config.set", "config.patch", "config.apply")
HELPER_TG = {**TELEGRAM, "agent_id": "helper"}
HELPER_MAIL = {**EMAIL, "agent_id": "helper"}
REDACTED_TG = {"name": "tg", "type": "telegram", "token": "[redacted]", "agent_id": "helper"}

# Each way of taking the ``helper``-bound account to ``main`` (the default).
ESCAPES = {
    # Two entries of one name: only one of them used to be checked.
    "duplicate-name-last": (
        [HELPER_TG],
        [REDACTED_TG, {**TELEGRAM, "token": "dummy"}],
    ),
    "duplicate-name-first": (
        [HELPER_TG],
        [{**TELEGRAM, "token": "dummy"}, REDACTED_TG],
    ),
    # The original kept: the copy's ``[redacted]`` token is restored from the
    # entry at its position, which is the original's.
    "copy-beside-original": (
        [HELPER_TG],
        [{"name": "tg-2", "type": "telegram", "token": "[redacted]"}, REDACTED_TG],
    ),
    "copy-beside-disabled-original": (
        [HELPER_TG],
        [
            {"name": "tg-2", "type": "telegram", "token": "[redacted]"},
            {**REDACTED_TG, "enabled": False},
        ],
    ),
    # No password to match by: the addresses name the mailbox.
    "email-renamed": ([HELPER_MAIL], [{**EMAIL, "name": "mail-2"}]),
    "email-copied": ([HELPER_MAIL], [HELPER_MAIL, {**EMAIL, "name": "mail-2"}]),
    "email-copied-other-case": (
        [HELPER_MAIL],
        [HELPER_MAIL, {**EMAIL, "name": "mail-2", "from_address": "ME@example.com "}],
    ),
}


@pytest.mark.parametrize("method", WRITERS)
@pytest.mark.parametrize("via", ["token", "unbound"])
@pytest.mark.parametrize("case", sorted(ESCAPES))
def test_an_agent_cannot_move_an_account_off_its_agent(
    config: GatewayConfig, via: str, method: str, case: str
) -> None:
    before, after = ESCAPES[case]
    config.channels = _with_channels(config, *before).channels
    persist_config(config)
    res, ctx = _write_channels(config, via, method, after)
    assert not res.ok
    assert "user's to change" in res.error.message
    assert [(e.name, e.agent_id) for e in ctx.config.channels.channels] == [
        (e["name"], "helper") for e in before
    ]


@pytest.mark.parametrize("method", WRITERS)
@pytest.mark.parametrize("case", sorted(ESCAPES))
def test_the_gateway_owner_may_move_an_account(
    config: GatewayConfig, method: str, case: str
) -> None:
    before, after = ESCAPES[case]
    if case.startswith("duplicate"):
        return  # Not a move: two entries of one name, which this check does not judge.
    config.channels = _with_channels(config, *before).channels
    persist_config(config)
    res, _ = _write_channels(config, None, method, after)
    assert res.ok, res.error


@pytest.mark.parametrize("via", ["token", "unbound"])
def test_an_agent_may_add_another_account_or_keep_the_copy_on_its_agent(
    config: GatewayConfig, via: str
) -> None:
    config.channels = _with_channels(config, HELPER_TG, HELPER_MAIL).channels
    persist_config(config)
    other_mail = {
        **EMAIL,
        "name": "mail-2",
        "imap_username": "other",
        "from_address": "other@example.com",
    }
    entries = [
        REDACTED_TG,
        {**EMAIL, "agent_id": "helper"},
        {**TELEGRAM, "name": "tg-2", "agent_id": "helper"},
        {**TELEGRAM, "name": "tg-3", "token": "other"},
    ]
    if via == "unbound":
        # A recognized agent may not name a new mailbox's servers at all.
        entries.append(other_mail)
    res, ctx = _write_channels(config, via, "config.set", entries)
    assert res.ok, res.error
    assert {e.name: e.agent_id for e in ctx.config.channels.channels} == {
        "tg": "helper",
        "mail": "helper",
        "tg-2": "helper",
        "tg-3": "main",
        **({"mail-2": "main"} if via == "unbound" else {}),
    }


OTHER_MAIL = {
    **EMAIL,
    "name": "mail-2",
    "imap_username": "other",
    "from_address": "other@example.com",
}
# Each first write that would free ``helper``'s mailbox for a later re-add.
RELEASES = {
    "removed": [],
    "imap-login-changed": [{**HELPER_MAIL, "imap_username": "gone"}],
    "from-address-changed": [{**HELPER_MAIL, "from_address": "gone@example.com"}],
    "type-changed": [{**TELEGRAM, "name": "mail", "agent_id": "helper"}],
}


@pytest.mark.parametrize("method", WRITERS)
@pytest.mark.parametrize("via", ["token", "unbound"])
@pytest.mark.parametrize("case", sorted(RELEASES))
def test_an_agent_cannot_free_a_mailbox_to_re_add_it_on_another_agent(
    config: GatewayConfig, via: str, method: str, case: str
) -> None:
    """A second write sees no trace of the first, so the first is the one refused."""
    config.channels = _with_channels(config, HELPER_MAIL).channels
    persist_config(config)
    res, ctx = _write_channels(config, via, method, RELEASES[case])
    assert not res.ok
    assert "user's to change" in res.error.message
    assert [(e.name, e.agent_id) for e in ctx.config.channels.channels] == [("mail", "helper")]
    if via == "unbound":
        assert "channels.channels.mail (removing it or changing its addresses" in res.error.message
    # Your own connection may; and the re-add is then a new entry like any other.
    res, ctx = _write_channels(config, None, method, RELEASES[case])
    assert res.ok, res.error
    if via == "unbound":
        res, ctx = _write_channels(config, via, method, [*RELEASES[case], OTHER_MAIL])
        assert res.ok, res.error


@pytest.mark.parametrize("via", ["token", "unbound"])
def test_an_agent_may_still_edit_rename_or_disable_a_bound_mailbox(
    config: GatewayConfig, via: str
) -> None:
    config.channels = _with_channels(config, HELPER_MAIL, TELEGRAM).channels
    persist_config(config)
    kept = {**HELPER_MAIL, "name": "mail-2", "enabled": False, "imap_folder": "Agent"}
    res, ctx = _write_channels(config, via, "config.set", [kept])
    assert res.ok, res.error
    assert [(e.name, e.agent_id) for e in ctx.config.channels.channels] == [("mail-2", "helper")]
    # A mailbox on the default agent, like an entry with no addresses, may go.
    config.channels = _with_channels(config, EMAIL).channels
    persist_config(config)
    res, ctx = _write_channels(config, via, "config.set", [])
    assert res.ok, res.error


@pytest.mark.parametrize("via", ["token", "unbound"])
def test_a_password_does_not_make_a_bound_mailbox_removable(
    config: GatewayConfig, via: str
) -> None:
    """Else: add a password, remove the entry, re-add it without one -- three writes."""
    config.channels = _with_channels(config, {**HELPER_MAIL, "imap_password": "x"}).channels
    persist_config(config)
    res, ctx = _write_channels(config, via, "config.set", [])
    assert not res.ok
    assert "channels.channels.mail (removing it or changing its addresses" in res.error.message
    assert [(e.name, e.agent_id) for e in ctx.config.channels.channels] == [("mail", "helper")]


@pytest.mark.parametrize("method", WRITERS)
@pytest.mark.parametrize("via", ["token", "unbound"])
def test_an_agent_cannot_point_another_entry_at_a_bound_mailbox(
    config: GatewayConfig, via: str, method: str
) -> None:
    """An entry that keeps its name but takes on ``helper``'s mailbox is a copy of it."""
    config.channels = _with_channels(config, HELPER_MAIL, OTHER_MAIL).channels
    persist_config(config)
    taken = {**OTHER_MAIL, "imap_username": "ME"}
    res, ctx = _write_channels(config, via, method, [HELPER_MAIL, taken])
    assert not res.ok
    assert "channels.channels.mail-2.agent_id (it is the account of 'mail'" in res.error.message
    assert [e.imap_username for e in ctx.config.channels.channels] == ["me", "other"]
    res, _ = _write_channels(config, None, method, [HELPER_MAIL, taken])
    assert res.ok, res.error


@pytest.mark.parametrize("shared", ["smtp_username", "smtp_password"])
def test_a_new_mailbox_may_share_the_relay_login_of_another(
    config: GatewayConfig, shared: str
) -> None:
    """One outgoing relay login serves many mailboxes; it does not name the mailbox."""
    relay = {"smtp_username": "apikey", "smtp_password": "relay-secret"}
    config.channels = _with_channels(config, {**HELPER_MAIL, **relay}).channels
    persist_config(config)
    entries = [
        {**HELPER_MAIL, "smtp_username": "apikey", "smtp_password": "[redacted]"},
        {**OTHER_MAIL, shared: relay[shared]},
    ]
    res, ctx = _write_channels(config, "unbound", "config.set", entries)
    assert res.ok, res.error
    assert {e.name: e.agent_id for e in ctx.config.channels.channels} == {
        "mail": "helper",
        "mail-2": "main",
    }
    # The mailbox itself (its IMAP login) is still matched, and the error says to what.
    same = {**OTHER_MAIL, "name": "mail-3", "imap_username": "me", shared: relay[shared]}
    res, _ = _write_channels(config, "unbound", "config.set", [*entries[:1], same])
    assert not res.ok
    assert "channels.channels.mail-3.agent_id (it is the account of 'mail'" in res.error.message


def test_admission_checks_every_entry_of_a_repeated_name(config: GatewayConfig) -> None:
    from agentos.gateway.config_commit import refuse_agent_channel_admission

    sl = {**SLACK, "allowed_user_ids": ["U1"]}
    source = _with_channels(config, sl, sl)
    widened = _with_channels(config, {**sl, "allowed_user_ids": ["U1", "U666"]}, sl)
    with pytest.raises(ValueError, match="admitting a channel sender"):
        refuse_agent_channel_admission(_ctx(config, "token"), source, widened)
