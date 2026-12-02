"""Config, slash-command registry, gateway RPC and the ``agentos checkpoints`` CLI."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from agentos.checkpoints.store import CheckpointPolicy, CheckpointStore
from agentos.cli import gateway_rpc
from agentos.cli.main import app
from agentos.engine.commands import DEFAULT_REGISTRY, Surface
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import CheckpointsConfig, GatewayConfig
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.gateway.rpc_checkpoints import _handle_checkpoints_rollback

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def test_config_defaults_and_policy_conversion() -> None:
    cfg = GatewayConfig().checkpoints
    assert cfg.enabled is True
    policy = cfg.policy()
    assert policy == CheckpointPolicy()
    custom = CheckpointsConfig(enabled=False, max_files=5, max_total_mb=2, max_file_mb=1)
    assert custom.policy().max_total_bytes == 2 * 1024 * 1024
    assert custom.policy().max_file_bytes == 1024 * 1024
    assert custom.policy().enabled is False


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_CHECKPOINTS_ENABLED", "false")
    monkeypatch.setenv("AGENTOS_CHECKPOINTS_MAX_FILES", "7")
    cfg = CheckpointsConfig()
    assert cfg.enabled is False and cfg.max_files == 7


def test_rollback_is_registered_on_cli_and_channel_surfaces() -> None:
    cmd = DEFAULT_REGISTRY.find("/rollback")
    assert cmd is not None
    assert {Surface.CLI_GATEWAY, Surface.CLI_STANDALONE, Surface.CHANNEL} <= cmd.surfaces
    channel = cmd.execution_for(Surface.CHANNEL)
    assert channel is not None and channel.rpc_method == "checkpoints.rollback"
    assert channel.rpc_params is not None
    params = channel.rpc_params(SimpleNamespace(session_key="k"), " diff 2 ")
    assert params == {"key": "k", "args": "diff 2"}


def _ctx(surface: ConnectionSurface, config: object | None = None) -> RpcContext:
    access = AccessContext(surface=surface, admitted=True, credential_verified=False)
    return RpcContext(conn_id="c", access=access, config=config)


def _seed(workspace: Path, session: str) -> None:
    (workspace / "a.txt").write_text("v1")
    CheckpointStore(workspace).snapshot(session=session, turn=1, tool="write_file", files=["a.txt"])
    (workspace / "a.txt").write_text("v2")


@needs_git
@pytest.mark.asyncio
async def test_rpc_lists_and_restores_for_the_control_surface(workspace: Path) -> None:
    key = "agent:main:rpc"
    _seed(workspace, key)
    config = GatewayConfig()

    listed = await _handle_checkpoints_rollback(
        {"key": key, "args": ""}, _ctx(ConnectionSurface.CONTROL, config)
    )
    assert listed["ok"] and "write_file" in listed["text"]

    done = await _handle_checkpoints_rollback(
        {"key": key, "args": "1 --yes"}, _ctx(ConnectionSurface.CONTROL, config)
    )
    assert done["text"].startswith("Restored checkpoint")
    assert (workspace / "a.txt").read_text() == "v1"


@needs_git
@pytest.mark.asyncio
async def test_rpc_refuses_restore_from_a_channel_but_allows_list_and_diff(workspace: Path) -> None:
    key = "agent:main:chan"
    _seed(workspace, key)
    channel = _ctx(ConnectionSurface.CHANNEL)

    with pytest.raises(RpcHandlerError):
        await _handle_checkpoints_rollback({"key": key, "args": "1 --yes"}, channel)
    assert (workspace / "a.txt").read_text() == "v2"

    listed = await _handle_checkpoints_rollback({"key": key, "args": "list"}, channel)
    diff = await _handle_checkpoints_rollback({"key": key, "args": "diff 1"}, channel)
    preview = await _handle_checkpoints_rollback({"key": key, "args": "1"}, channel)
    assert "write_file" in listed["text"] and "-v1" in diff["text"] and "--yes" in preview["text"]


@pytest.mark.asyncio
async def test_rpc_requires_a_session_key() -> None:
    with pytest.raises(ValueError):
        await _handle_checkpoints_rollback({"args": ""}, _ctx(ConnectionSurface.CONTROL))


@needs_git
def test_cli_list_diff_restore_prune(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    _seed(workspace, "cli-session")

    listing = runner.invoke(app, ["checkpoints", "list", "--json", "--session", "cli-session"])
    assert listing.exit_code == 0, listing.output
    rows = json.loads(listing.output)
    assert (
        rows[0]["number"] == 1 and rows[0]["tool"] == "write_file" and rows[0]["files"] == ["a.txt"]
    )

    text = runner.invoke(app, ["checkpoints", "list", "--workspace", str(workspace)])
    assert "write_file" in text.output

    diff = runner.invoke(app, ["checkpoints", "diff", "1", "--session", "cli-session"])
    assert diff.exit_code == 0 and "-v1" in diff.output and "+v2" in diff.output

    # Off a terminal a piped answer is not read: exit 2, nothing restored.
    piped = runner.invoke(
        app, ["checkpoints", "restore", "1", "--session", "cli-session"], input="y\n"
    )
    assert piped.exit_code == 2 and "--yes" in piped.output
    assert (workspace / "a.txt").read_text() == "v2"

    monkeypatch.setattr(gateway_rpc, "_stdin_isatty", lambda: True)  # someone at a terminal
    declined = runner.invoke(
        app, ["checkpoints", "restore", "1", "--session", "cli-session"], input="n\n"
    )
    assert declined.exit_code == 1
    assert (workspace / "a.txt").read_text() == "v2"

    restored = runner.invoke(
        app, ["checkpoints", "restore", "1", "--session", "cli-session", "--yes"]
    )
    assert restored.exit_code == 0, restored.output
    assert (workspace / "a.txt").read_text() == "v1"

    pruned = runner.invoke(app, ["checkpoints", "prune"])
    assert pruned.exit_code == 0 and "Pruned 0" in pruned.output

    missing = runner.invoke(app, ["checkpoints", "restore", "99", "--yes"])
    assert missing.exit_code == 1
