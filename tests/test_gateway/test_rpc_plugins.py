"""Installed metadata is untrusted. Discovery must never load the entry point."""

from importlib import metadata
from pathlib import Path

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError
from agentos.gateway.rpc_plugins import _plugins_list

# Nothing is enabled, so nothing was loaded.
_IDLE = {"enabled": False, "loaded": False, "tools": []}


def _ctx(via: str | None) -> RpcContext:
    return RpcContext(
        conn_id="control",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via=via,
        ),
    )


async def test_manifest_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "demo-1.dist-info"
    path.mkdir()
    (path / "METADATA").write_text("Name: demo\nVersion: 1\n")
    (path / "RECORD").write_text("demo/agentos.plugin.toml,,\n")
    (path / "entry_points.txt").write_text(
        "[agentos.plugins]\ndemo = demo:main\nother = demo:main\n"
    )
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "agentos.plugin.toml").write_text('name = "demo"')
    entries = metadata.Distribution.at(path).entry_points
    monkeypatch.setattr(metadata, "entry_points", lambda *, group: entries.select(group=group))
    assert await _plugins_list(None, _ctx("device")) == {
        "plugins": [
            {"name": "demo", "status": "discovered", **_IDLE},
            {"name": "other", "status": "invalid", **_IDLE},
        ]
    }
    monkeypatch.setattr(
        metadata, "entry_points", lambda *, group: [entries["demo"], entries["demo"]]
    )
    assert await _plugins_list(None, _ctx("device")) == {
        "plugins": [{"name": "demo", "status": "duplicate", **_IDLE}]
    }


async def test_inventory_requires_operator() -> None:
    with pytest.raises(RpcHandlerError, match="owner"):
        await _plugins_list({}, _ctx(None))
