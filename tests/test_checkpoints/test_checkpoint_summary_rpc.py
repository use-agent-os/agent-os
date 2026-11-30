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
