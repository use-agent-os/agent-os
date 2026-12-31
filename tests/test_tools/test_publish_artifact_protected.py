"""``publish_artifact`` refuses the protected files the other file tools refuse."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentos.tools.builtin.artifacts import publish_artifact, publish_inline_artifacts
from agentos.tools.types import CallerKind, ToolContext, ToolError, current_tool_context


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ToolContext]:
    workspace = tmp_path / "workspace"
    home = workspace / "home"
    (home / "wallets").mkdir(parents=True)
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(home))
    (home / "wallets" / "vault.json").write_text("{}")
    (home / "config.toml").write_text("a = 1\n")
    (workspace / ".env").write_text("A=1\n")
    (workspace / ".env.example").write_text("A=\n")
    (workspace / "report.txt").write_text("ready\n")
    os.link(home / "wallets" / "vault.json", workspace / "notes.txt")
    context = ToolContext(
        caller_kind=CallerKind.CHANNEL,
        workspace_dir=str(workspace),
        artifact_media_root=str(tmp_path / "media"),
        artifact_session_id="s",
        session_key="agent:main:telegram:s",
    )
    token = current_tool_context.set(context)
    yield context
    current_tool_context.reset(token)


@pytest.mark.parametrize("elevated", [None, "on", "bypass", "full"])
@pytest.mark.parametrize(
    "path", [".env", "notes.txt", "home/wallets/vault.json", "home/config.toml"]
)
async def test_a_protected_file_is_published_only_where_read_file_reads_it_unasked(
    ctx: ToolContext, elevated: str | None, path: str
) -> None:
    from agentos.permission_modes import Verdict
    from agentos.tools.builtin.filesystem import _protected_path

    ctx.elevated = elevated
    verdict = _protected_path((Path(str(ctx.workspace_dir)) / path).resolve())[2]
    # Only the full bypass opens a secret; AgentOS's own files stay shut there too.
    assert (verdict is Verdict.ALLOW) == (elevated == "full" and path == ".env")
    if verdict is Verdict.ALLOW:
        assert json.loads(await publish_artifact(path))["status"] == "published"
        return
    with pytest.raises(ToolError):
        await publish_artifact(path)
    assert ctx.published_artifacts == []


async def test_ordinary_files_are_still_published(ctx: ToolContext) -> None:
    for path in ("report.txt", ".env.example"):
        assert json.loads(await publish_artifact(path))["status"] == "published"


async def test_a_marker_naming_a_protected_file_publishes_nothing(ctx: ToolContext) -> None:
    marker = "publish_artifact path=.env mime=application/vnd.agentos.cards+json nonce=n"
    out = await publish_inline_artifacts(f"ok\n{marker}", nonce="n")
    assert "[inline artifact not published:" in out
    assert ctx.published_artifacts == []
