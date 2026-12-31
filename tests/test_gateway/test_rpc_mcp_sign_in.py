"""An MCP sign-in the user refuses or never finishes must not stay on the gateway."""

from __future__ import annotations

import asyncio

import pytest

from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.tools.registry import ToolRegistry


def _ctx(tmp_path) -> RpcContext:
    servers = [
        {
            "name": name,
            "transport": "streamable_http",
            "url": f"https://{name}.example.com/mcp",
            "oauth": True,
        }
        for name in ("docs", "other")
    ]
    config = GatewayConfig(state_dir=str(tmp_path), mcp={"enabled": True, "servers": servers})
    return RpcContext(conn_id="test", config=config, tool_registry=ToolRegistry())


class _WaitingOAuthClient:
    """Sends the browser away, then waits for it, as the real client does."""

    closed: list[str] = []
    #: Set to hold the client between sending the browser away and waiting for it.
    before_wait: asyncio.Event | None = None

    def __init__(self, config, *, redirect_handler, callback_handler) -> None:
        self.name = config.name
        self.redirect_handler = redirect_handler
        self.callback_handler = callback_handler

    async def connect(self) -> None:
        await self.redirect_handler(f"https://example.test/authorize?state=state-{self.name}")
        if self.before_wait is not None:
            await self.before_wait.wait()
        await self.callback_handler()

    async def close(self) -> None:
        self.closed.append(self.name)


async def _start_waiting_flow(ctx: RpcContext, monkeypatch: pytest.MonkeyPatch, name: str):
    from agentos.gateway import rpc_mcp

    monkeypatch.setattr(rpc_mcp, "MCPStreamableHTTPClient", _WaitingOAuthClient)
    monkeypatch.setattr(_WaitingOAuthClient, "closed", [])
    started = await get_dispatcher().dispatch(
        "r1",
        "mcp.oauth.start",
        {"name": name, "redirectUri": "http://127.0.0.1/control/mcp/oauth/callback"},
        ctx,
    )
    assert started.error is None
    assert started.payload["state"] == f"state-{name}"
    return rpc_mcp._pending_by_server[name]


@pytest.mark.asyncio
async def test_oauth_flow_ends_when_the_browser_never_comes_back(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_mcp

    assert rpc_mcp.OAUTH_CALLBACK_TIMEOUT_SECONDS == 600
    monkeypatch.setattr(rpc_mcp, "OAUTH_CALLBACK_TIMEOUT_SECONDS", 0.01)
    started = asyncio.Event()
    monkeypatch.setattr(_WaitingOAuthClient, "before_wait", started)

    flow = await _start_waiting_flow(_ctx(tmp_path), monkeypatch, "docs")
    started.set()
    await asyncio.wait({flow.task}, timeout=5)

    assert flow.task.done()
    assert _WaitingOAuthClient.closed == ["docs"]
    assert rpc_mcp._pending_by_state == {}
    assert rpc_mcp._pending_by_server == {}


@pytest.mark.asyncio
async def test_oauth_complete_with_an_error_ends_only_the_flow_of_that_state(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_mcp

    async def complete(**params: str):
        return await get_dispatcher().dispatch("r2", "mcp.oauth.complete", params, ctx)

    ctx = _ctx(tmp_path)
    refused = await _start_waiting_flow(ctx, monkeypatch, "docs")
    waiting = await _start_waiting_flow(ctx, monkeypatch, "other")

    for params in (
        {"state": "unknown", "error": "access_denied"},
        {"error": "access_denied"},
        {"state": "state-other"},
    ):
        result = await complete(**params)
        assert result.error is not None
        assert not refused.task.done() and not waiting.task.done()

    result = await complete(state="state-docs", error="access_denied")

    assert result.error is None
    assert result.payload == {"connected": False, "authorizationRequired": True, "tools": []}
    assert refused.task.done()
    assert _WaitingOAuthClient.closed == ["docs"]
    assert rpc_mcp._pending_by_state == {"state-other": waiting}
    assert rpc_mcp._pending_by_server == {"other": waiting}

    # Once a code has arrived, a late error does not undo the sign-in.
    waiting.callback.set_result(("code", "state-other"))
    late = await complete(state="state-other", error="access_denied")
    assert late.error is not None
    waiting.task.cancel()
    await asyncio.wait({waiting.task})
