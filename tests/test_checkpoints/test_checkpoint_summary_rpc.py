"""``checkpoints.summary`` / ``checkpoints.diff`` over the RPC dispatcher."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from agentos.checkpoints.store import CheckpointStore
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import CheckpointsConfig, GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.gateway.rpc_checkpoints import _handle_checkpoints_diff, _handle_checkpoints_summary

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

KEY = "agent:main:webchat:rpc"


def _ctx(
    surface: ConnectionSurface = ConnectionSurface.CONTROL, config: object = None
) -> RpcContext:
    access = AccessContext(surface=surface, admitted=True, credential_verified=False)
    return RpcContext(conn_id="c", access=access, config=config or GatewayConfig())


async def _call(method: str, params: dict, ctx: RpcContext | None = None):
    return await get_dispatcher().dispatch("1", method, params, ctx or _ctx())


def _seed(workspace: Path) -> None:
    (workspace / "a.txt").write_text("v1\n")
    CheckpointStore(workspace).snapshot(session=KEY, turn=1, tool="write_file", files=["a.txt"])
    (workspace / "a.txt").write_text("v2\nmore\n")


def test_methods_are_registered_control_only() -> None:
    dispatcher = get_dispatcher()
    for name in ("checkpoints.summary", "checkpoints.diff"):
        entry = dispatcher.get_entry(name)
        assert entry is not None and entry.audiences == frozenset({ConnectionSurface.CONTROL})


@needs_git
@pytest.mark.asyncio
async def test_summary_and_diff_round_trip(workspace: Path) -> None:
    _seed(workspace)
    res = await _call("checkpoints.summary", {"key": KEY})
    assert res.ok, res.error
    summary = res.payload
    assert summary["available"] is True and (summary["added"], summary["removed"]) == (2, 1)
    [entry] = summary["files"]
    assert entry["path"] == "a.txt" and entry["status"] == "modified"

    diff = await _call("checkpoints.diff", {"key": KEY, "path": entry["path"]})
    assert diff.ok, diff.error
    assert "-v1" in diff.payload["text"] and "+more" in diff.payload["text"]
    assert diff.payload["truncated"] is False

    whole = await _call("checkpoints.diff", {"key": KEY})
    assert whole.ok and "a.txt" in whole.payload["text"]


@pytest.mark.asyncio
async def test_no_checkpoints_and_disabled_config_answer_ok_and_unavailable() -> None:
    res = await _call("checkpoints.summary", {"key": KEY})
    assert res.ok and res.payload["available"] is False
    assert res.payload["reason"] in {"no_checkpoints", "git_missing"}
    off = GatewayConfig(checkpoints=CheckpointsConfig(enabled=False))
    res = await _call("checkpoints.summary", {"key": KEY}, _ctx(config=off))
    assert res.ok and res.payload["reason"] == "disabled" and res.payload["files"] == []
    diff = await _call("checkpoints.diff", {"key": KEY, "path": "a.txt"}, _ctx(config=off))
    assert diff.ok and diff.payload["available"] is False and diff.payload["text"] == ""


@needs_git
@pytest.mark.asyncio
async def test_diff_errors_unknown_path_and_bad_params(workspace: Path) -> None:
    _seed(workspace)
    missing = await _call("checkpoints.diff", {"key": KEY, "path": "nope.txt"})
    assert not missing.ok and missing.error.code == "NOT_FOUND"
    assert missing.error.details == {"code": "checkpoints.unknown_path"}
    for params in (
        {"key": KEY, "path": "/etc/passwd"},
        {"key": KEY, "path": "../x"},
        {"key": KEY, "maxBytes": 0},
        {"key": KEY, "maxBytes": True},
        {"key": KEY, "path": 3},
        {"path": "a.txt"},
    ):
        res = await _call("checkpoints.diff", params)
        assert not res.ok and res.error.code == "INVALID_REQUEST", params
    for params in ({"key": KEY, "limit": 0}, {"key": KEY, "limit": "5"}, {}):
        res = await _call("checkpoints.summary", params)
        assert not res.ok and res.error.code == "INVALID_REQUEST", params


@needs_git
@pytest.mark.asyncio
async def test_limit_and_max_bytes_are_clamped(workspace: Path) -> None:
    _seed(workspace)
    res = await _call("checkpoints.summary", {"key": KEY, "limit": 10_000, "refresh": True})
    assert res.ok and res.payload["files_changed"] == 1
    res = await _call("checkpoints.diff", {"key": KEY, "path": "a.txt", "maxBytes": 10**9})
    assert res.ok and res.payload["truncated"] is False


@pytest.mark.asyncio
async def test_channel_and_node_callers_are_refused() -> None:
    for surface in (ConnectionSurface.CHANNEL, ConnectionSurface.NODE):
        for method in ("checkpoints.summary", "checkpoints.diff"):
            res = await _call(method, {"key": KEY}, _ctx(surface))
            assert not res.ok and res.error.code == "UNAUTHORIZED", (surface, method)
    # The handler holds the line too when reached without the dispatcher.
    for handler in (_handle_checkpoints_summary, _handle_checkpoints_diff):
        with pytest.raises(RpcHandlerError) as caught:
            await handler({"key": KEY}, _ctx(ConnectionSurface.CHANNEL))
        assert caught.value.code == "FORBIDDEN"
        assert caught.value.details["code"] == "session.read_forbidden"


CHILD = "agent:main:subagent:kid1"
STRANGER = "agent:main:webchat:stranger"


GRANDCHILD = "agent:main:subagent:kid2"
SIBLING = "agent:main:subagent:kid3"
OTHER_AGENT_CHILD = "agent:writer:subagent:kid4"
# Rows from before spawned_by existed: only parent_session_key links them.
LEGACY_CHILD = "agent:main:subagent:old1"
LEGACY_OTHER_AGENT_CHILD = "agent:writer:subagent:old2"
LEGACY_GRANDCHILD = "agent:main:subagent:old3"


def _agent_ctx(bound: str | None, via: str = "token", config: object = None) -> RpcContext:
    from types import SimpleNamespace

    from agentos.gateway.agent_surface import AgentBinding

    parents = {CHILD: KEY, GRANDCHILD: CHILD, SIBLING: STRANGER, OTHER_AGENT_CHILD: KEY}

    legacy_parents = {
        LEGACY_CHILD: KEY,
        LEGACY_OTHER_AGENT_CHILD: KEY,
        LEGACY_GRANDCHILD: LEGACY_CHILD,
    }

    async def _get_session(key: str) -> object:
        return SimpleNamespace(
            session_key=key,
            spawned_by=parents.get(key),
            parent_session_key=legacy_parents.get(key),
        )

    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=False,
        agent=AgentBinding(via=via, session_key=bound),
    )
    manager = SimpleNamespace(storage=SimpleNamespace(get_session=_get_session))
    return RpcContext(
        conn_id="c", access=access, config=config or GatewayConfig(), session_manager=manager
    )


@pytest.mark.asyncio
async def test_agent_callers_read_only_their_own_session_and_its_children() -> None:
    for method in ("checkpoints.summary", "checkpoints.diff"):
        # Own session, and a session it spawned: allowed.
        for key in (KEY, CHILD):
            res = await _call(method, {"key": key}, _agent_ctx(KEY))
            assert res.ok, (method, key, res.error)
        # Its parent, a stranger, or anything from a binding without a session: refused.
        for bound, key in ((CHILD, KEY), (KEY, STRANGER), (None, KEY)):
            res = await _call(method, {"key": key}, _agent_ctx(bound))
            assert not res.ok and res.error.code == "FORBIDDEN", (method, bound, key)
            assert res.error.details["code"] == "session.read_forbidden"
            assert res.error.details["reason"] == "agent_scope"
        # An unbound connection (the operator's own console on loopback) is the operator.
        res = await _call(method, {"key": STRANGER}, _agent_ctx(None, via="unbound"))
        assert res.ok, res.error


@pytest.mark.asyncio
@pytest.mark.parametrize("visibility", ["all", "agent", "tree", "self"])
async def test_agent_reads_follow_session_visibility(visibility: str) -> None:
    from agentos.gateway.config import SessionAccessConfig

    config = GatewayConfig(session_access=SessionAccessConfig(visibility=visibility))
    for method in ("checkpoints.summary", "checkpoints.diff"):
        res = await _call(method, {"key": KEY}, _agent_ctx(KEY, config=config))
        assert res.ok, (method, visibility, res.error)
        # A session it spawned, also another agent's, also a legacy row linked
        # only by parent_session_key: every mode but `self`.
        for key in (CHILD, OTHER_AGENT_CHILD, LEGACY_CHILD, LEGACY_OTHER_AGENT_CHILD):
            res = await _call(method, {"key": key}, _agent_ctx(KEY, config=config))
            if visibility == "self":
                assert not res.ok and res.error.code == "FORBIDDEN", (method, key)
                assert res.error.details["code"] == "session.read_forbidden"
                assert res.error.details["reason"] == "session_access"
                assert "visibility is 'self'" in res.error.message
            else:
                assert res.ok, (method, visibility, key, res.error)
        # A grandchild, a sibling or a stranger: never, whatever the mode allows a tool.
        for key in (GRANDCHILD, LEGACY_GRANDCHILD, SIBLING, STRANGER):
            res = await _call(method, {"key": key}, _agent_ctx(KEY, config=config))
            assert not res.ok and res.error.code == "FORBIDDEN", (method, visibility, key)
            assert res.error.details["reason"] == "agent_scope"
        # The gateway owner's own console reads any session in every mode.
        for key in (STRANGER, CHILD, SIBLING):
            res = await _call(method, {"key": key}, _agent_ctx(None, "unbound", config))
            assert res.ok, (method, visibility, key, res.error)


@pytest.mark.asyncio
async def test_agent_pair_rules_do_not_hide_the_sessions_it_spawned() -> None:
    from agentos.gateway.config import SessionAccessConfig

    for access in (
        SessionAccessConfig(agent_to_agent=False),
        SessionAccessConfig(allow_pairs=[["main", "main"]]),
    ):
        config = GatewayConfig(session_access=access)
        for key in (OTHER_AGENT_CHILD, LEGACY_OTHER_AGENT_CHILD):
            res = await _call("checkpoints.summary", {"key": key}, _agent_ctx(KEY, config=config))
            assert res.ok, (access, key, res.error)


@needs_git
@pytest.mark.asyncio
async def test_diff_restages_once_when_the_cached_tree_is_gone(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.checkpoints.store import CheckpointError

    _seed(workspace)
    assert (await _call("checkpoints.summary", {"key": KEY})).ok
    staged: list[int] = []
    real_tree, real_patch = CheckpointStore.current_tree, CheckpointStore.patch

    def _tree(self: CheckpointStore) -> str:
        staged.append(1)
        return real_tree(self)

    def _patch_once(self: CheckpointStore, *args: object, **kwargs: object):
        monkeypatch.setattr(CheckpointStore, "patch", real_patch)
        raise CheckpointError("fatal: bad object")  # the tree was pruned away

    monkeypatch.setattr(CheckpointStore, "current_tree", _tree)
    monkeypatch.setattr(CheckpointStore, "patch", _patch_once)
    res = await _call("checkpoints.diff", {"key": KEY, "path": "a.txt"})
    assert res.ok, res.error
    assert "+more" in res.payload["text"] and staged == [1]
    assert res.payload["root_label"] == workspace.name
    assert res.payload["total_bytes"] == len(res.payload["text"].encode())
