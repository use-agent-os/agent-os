"""What a client gets when it saves an MCP server and connects it again."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import agentos.gateway.rpc_config  # noqa: F401 - registers config.*
from agentos.gateway.boot import _discover_configured_mcp_servers
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.mcp import discovery, supervisor
from agentos.mcp.client import MCPClient
from agentos.mcp.types import MCPServerConfig, MCPToolDef
from agentos.tools.registry import ToolRegistry

_SECRETS = ("path-secret", "query-secret", "header-secret", "pass-word")
_DOCS = {
    "name": "docs",
    "transport": "streamable_http",
    "url": "https://user:pass-word@mcp.example.com/path-secret/mcp?key=query-secret",
    "headers": {"Authorization": "Bearer header-secret"},
}


class _Client(MCPClient):
    """A server with three tools, or one that answers with *fails*."""

    fails: Exception | None = None

    async def connect(self) -> None:
        if self.fails is not None:
            raise self.fails

    async def close(self) -> None:
        return None

    async def list_tools(self) -> list[MCPToolDef]:
        names = ("search", "read", "delete_all")
        return [MCPToolDef(name=n, description=n, input_schema={"type": "object"}) for n in names]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        raise AssertionError("no tool is called")


@pytest.fixture
async def ctx(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(discovery, "create_client", _Client)
    monkeypatch.setattr(_Client, "fails", None)
    monkeypatch.setattr(supervisor, "_supervisor", None)
    config = GatewayConfig(
        config_path=str(tmp_path / "agentos.toml"),
        state_dir=str(tmp_path),
        mcp={"enabled": True, "servers": [_DOCS]},
    )
    context = RpcContext(conn_id="test", config=config, tool_registry=ToolRegistry())
    yield context
    await discovery.disconnect_and_unregister("docs", context.tool_registry)


async def _call(ctx: RpcContext, method: str, **params: Any) -> Any:
    result = await get_dispatcher().dispatch("r", method, params, ctx)
    assert result.error is None, result.error
    return result.payload


async def test_a_tool_that_was_excluded_is_gone_after_the_reconnect(ctx: RpcContext) -> None:
    """As the desktop app and the web console save: the whole list, masked values and all."""
    await _call(ctx, "mcp.connect", name="docs")
    assert ctx.tool_registry.get("mcp_delete_all") is not None
    snapshot = await _call(ctx, "config.snapshot")
    [server] = snapshot["config"]["mcp"]["servers"]
    assert "header-secret" not in str(snapshot)
    server["tool_filter"] = {"include": [], "exclude": ["delete_*"]}

    await _call(
        ctx,
        "config.patch",
        patches={"mcp.servers": [server]},
        expectedRevision=snapshot["revision"],
    )
    await _call(ctx, "mcp.disconnect", name="docs")
    connected = await _call(ctx, "mcp.connect", name="docs")

    assert connected["tools"] == ["mcp_search", "mcp_read"]
    assert ctx.tool_registry.get("mcp_delete_all") is None
    [row] = (await _call(ctx, "mcp.status"))["servers"]
    assert row["toolMap"] == {"mcp_search": "search", "mcp_read": "read"}
    assert ctx.config.mcp.servers[0].headers == _DOCS["headers"]


async def test_a_stale_save_leaves_the_servers_and_their_connection_alone(ctx: RpcContext) -> None:
    await _call(ctx, "mcp.connect", name="docs")
    stale = await _call(ctx, "config.snapshot")
    [server] = stale["config"]["mcp"]["servers"]
    newer = {**server, "tool_filter": {"include": [], "exclude": ["delete_*"]}}
    await _call(
        ctx,
        "config.patch",
        patches={"mcp.servers": [newer]},
        expectedRevision=stale["revision"],
    )

    refused = await get_dispatcher().dispatch(
        "r",
        "config.patch",
        {"patches": {"mcp.servers": []}, "expectedRevision": stale["revision"]},
        ctx,
    )

    assert refused.error is not None and "revision mismatch" in refused.error.message
    [kept] = ctx.config.mcp.servers
    assert kept.tool_filter.exclude == ["delete_*"]
    [row] = (await _call(ctx, "mcp.status"))["servers"]
    assert row["connected"] is True


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (
            RuntimeError(f"Client error '403 Forbidden' for url '{_DOCS['url']}': header-secret"),
            "Client error '403 Forbidden' for url 'https://mcp.example.com/…': [redacted]",
        ),
        (TimeoutError(), "timed out"),
    ],
)
async def test_a_failed_connection_is_said_without_its_secrets(
    ctx: RpcContext, monkeypatch: pytest.MonkeyPatch, error: Exception, said: str
) -> None:
    monkeypatch.setattr(_Client, "fails", error)

    result = await get_dispatcher().dispatch("r", "mcp.connect", {"name": "docs"}, ctx)

    assert result.error is not None
    assert result.error.message == said


async def test_a_failed_sign_in_is_said_without_its_secrets(
    ctx: RpcContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_mcp

    class _Refuses(_Client):
        fails = RuntimeError(f"Token exchange failed for url '{_DOCS['url']}': header-secret")

        def __init__(self, config: MCPServerConfig, **_handlers: Any) -> None:
            super().__init__(config)

    monkeypatch.setattr(rpc_mcp, "MCPStreamableHTTPClient", _Refuses)
    monkeypatch.setattr(ctx.config.mcp.servers[0], "oauth", True)
    params = {"name": "docs", "redirectUri": "http://127.0.0.1/control/mcp/oauth/callback"}

    result = await get_dispatcher().dispatch("r", "mcp.oauth.start", params, ctx)

    assert result.error is not None
    assert result.error.message.startswith("Token exchange failed for url")
    assert not [secret for secret in _SECRETS if secret in result.error.message]


async def test_the_log_of_a_failed_connection_has_no_secrets(
    ctx: RpcContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    import structlog
    from structlog.testing import capture_logs

    from agentos.gateway import boot

    # An earlier test may have left these bound to the settings of its time.
    monkeypatch.setattr(boot, "log", structlog.get_logger())
    monkeypatch.setattr(supervisor, "log", structlog.get_logger())
    error = RuntimeError(f"Client error '403 Forbidden' for url '{_DOCS['url']}'")
    monkeypatch.setattr(_Client, "fails", error)
    tried_again = asyncio.Event()
    waits = 0

    async def _sleep(_delay: float) -> None:
        nonlocal waits
        waits += 1
        if waits == 2:  # the first retry failed as well
            tried_again.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(
        supervisor,
        "_supervisor",
        supervisor.MCPSupervisor(ctx.tool_registry, default_connect_timeout=30.0, sleep=_sleep),
    )
    with capture_logs() as logs:
        await _discover_configured_mcp_servers(ctx.config, ctx.tool_registry)
        await asyncio.wait_for(tried_again.wait(), 60)
    await supervisor.shutdown_supervisor()

    said = {entry["event"]: entry["error"] for entry in logs if "error" in entry}
    assert set(said) == {"build_services.mcp_server_failed", "mcp.reconnect_failed"}
    assert set(said.values()) == {
        "Client error '403 Forbidden' for url 'https://mcp.example.com/…'"
    }
