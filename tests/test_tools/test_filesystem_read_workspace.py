from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.attachment_refs import write_transcript_material
from agentos.engine.types import ToolCall
from agentos.sandbox import sensitive_paths
from agentos.tools.builtin import filesystem as fs
from agentos.tools.dispatch import build_tool_handler
from agentos.tools.registry import get_default_registry
from agentos.tools.types import CallerKind, ToolContext, ToolError, current_tool_context


@contextmanager
def tool_context(
    workspace: Path,
    *,
    strict: bool = True,
    artifact_media_root: Path | None = None,
    artifact_session_id: str | None = None,
) -> Iterator[None]:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.CLI,
            channel_kind="cli",
            channel_id="cli:test",
            workspace_dir=str(workspace),
            workspace_strict=strict,
            artifact_media_root=str(artifact_media_root) if artifact_media_root else None,
            artifact_session_id=artifact_session_id,
        )
    )
    try:
        yield
    finally:
        current_tool_context.reset(token)


@pytest.mark.asyncio
async def test_read_file_offset_limit_does_not_call_read_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "big.log"
    target.write_text("".join(f"line {i}\n" for i in range(1, 1001)), encoding="utf-8")

    def fail_read_bytes(self: Path) -> bytes:  # pragma: no cover - must not be called
        raise AssertionError("read_bytes should not be used for bounded read_file")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)

    output = await fs.read_file(str(target), offset=500, limit=2)

    assert "500\tline 500" in output
    assert "501\tline 501" in output
    assert "499\tline 499" not in output
    assert "502\tline 502" not in output


@pytest.mark.asyncio
async def test_read_file_binary_detection_samples_first_8192_bytes(tmp_path: Path) -> None:
    first_sample = tmp_path / "first.txt"
    first_sample.write_bytes(b"abc\x00def")
    with pytest.raises(ToolError, match="NUL"):
        await fs.read_file(str(first_sample), limit=1)

    later_nul = tmp_path / "later.txt"
    later_nul.write_bytes(("ok\n" * 4100).encode("utf-8") + b"\x00tail\n")
    output = await fs.read_file(str(later_nul), offset=1, limit=1)
    assert output == "1\tok\n(Showing lines 1-1 of 4101. Use offset=2 to continue.)"


@pytest.mark.asyncio
async def test_read_file_invalid_utf8_before_selected_window_errors(tmp_path: Path) -> None:
    target = tmp_path / "invalid.txt"
    target.write_bytes(b"ok\n\xff\nlater\n")
    with pytest.raises(ToolError, match="not valid UTF-8"):
        await fs.read_file(str(target), offset=3, limit=1)


@pytest.mark.asyncio
async def test_workspace_strict_allows_inside_workspace(tmp_path: Path) -> None:
    text_file = tmp_path / "inside.txt"
    text_file.write_text("needle\n", encoding="utf-8")
    csv_file = tmp_path / "inside.csv"
    csv_file.write_text("a,b\n1,2\n", encoding="utf-8")

    with tool_context(tmp_path):
        assert "1\tneedle" in await fs.read_file(str(text_file))
        assert "inside.csv" in await fs.read_spreadsheet(str(csv_file))
        assert "inside.txt" in await fs.list_dir(str(tmp_path))
        assert "inside.txt" in await fs.glob_search("*.txt", path=str(tmp_path))
        assert "needle" in await fs.grep_search("needle", path=str(tmp_path))


@pytest.mark.asyncio
async def test_workspace_strict_allows_current_session_material_read(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    media_root = tmp_path / "media"
    sha, material_path, _wrote = write_transcript_material(
        media_root=media_root,
        session_id="s1",
        payload=b"material body\n",
    )
    assert sha

    with tool_context(
        workspace,
        artifact_media_root=media_root,
        artifact_session_id="s1",
    ):
        output = await fs.read_file(str(material_path))

    assert "1\tmaterial body" in output


@pytest.mark.asyncio
async def test_workspace_strict_blocks_other_session_material_read(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    media_root = tmp_path / "media"
    _sha, other_material_path, _wrote = write_transcript_material(
        media_root=media_root,
        session_id="s2",
        payload=b"other material\n",
    )

    with tool_context(
        workspace,
        artifact_media_root=media_root,
        artifact_session_id="s1",
    ):
        with pytest.raises(ToolError, match="outside active read roots"):
            await fs.read_file(str(other_material_path))


@pytest.mark.asyncio
async def test_workspace_inside_sensitive_parent_allows_normal_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(sensitive_paths, "_SENSITIVE_PREFIXES", (str(tmp_path),))
    monkeypatch.setattr(
        sensitive_paths,
        "_WORKSPACE_PARENT_EXCEPTION_MARKERS",
        (str(tmp_path),),
    )
    target = workspace / "notes" / "plan.md"
    target.parent.mkdir()
    target.write_text("hello\n", encoding="utf-8")

    with tool_context(workspace):
        write_gate = await fs._gate_out_of_workspace_write(
            "write_file",
            target.resolve(),
            "notes/plan.md",
            None,
        )
        read_result = await fs.read_file("notes/plan.md")
        listed = await fs.list_dir("notes")
        globbed = await fs.glob_search("*.md", path="notes")
        grepped = await fs.grep_search("hello", path="notes")

    assert write_gate is None
    assert "1\thello" in read_result
    assert "plan.md" in listed
    assert "plan.md" in globbed
    assert "plan.md:1: hello" in grepped


@pytest.mark.asyncio
async def test_workspace_inside_sensitive_parent_keeps_leaf_secret_blocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(sensitive_paths, "_SENSITIVE_PREFIXES", (str(tmp_path),))
    monkeypatch.setattr(
        sensitive_paths,
        "_WORKSPACE_PARENT_EXCEPTION_MARKERS",
        (str(tmp_path),),
    )

    with tool_context(workspace):
        payload = await fs._gate_out_of_workspace_write(
            "write_file",
            (workspace / ".env").resolve(),
            ".env",
            None,
        )

    assert payload is not None
    assert payload["status"] == "blocked"
    assert payload["reason"] == "sensitive_path"
    assert not (workspace / ".env").exists()


def test_resolve_path_rejects_foreign_posix_absolute_path_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fs, "os", SimpleNamespace(name="nt"), raising=False)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with tool_context(workspace):
        with pytest.raises(ToolError) as exc_info:
            fs._resolve_path("/Users/a1/Desktop/report.pptx")

    message = str(exc_info.value)
    assert "foreign_host_path" in message
    assert "/Users/a1/Desktop/report.pptx" in message
    assert "workspace-relative" in message
    assert "D:\\Users" not in message


@pytest.mark.asyncio
async def test_workspace_strict_blocks_outside_base_path(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "outside.txt"
    outside_file.write_text("secret\n", encoding="utf-8")
    outside_csv = outside / "outside.csv"
    outside_csv.write_text("a,b\n1,2\n", encoding="utf-8")

    with tool_context(workspace):
        for call in (
            lambda: fs.read_file(str(outside_file)),
            lambda: fs.read_spreadsheet(str(outside_csv)),
            lambda: fs.list_dir(str(outside)),
            lambda: fs.glob_search("*.txt", path=str(outside)),
            lambda: fs.grep_search("secret", path=str(outside)),
        ):
            with pytest.raises(ToolError, match="outside active read roots"):
                await call()


@pytest.mark.asyncio
async def test_workspace_strict_block_is_actionable_in_tool_failure_envelope(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    handler = build_tool_handler(get_default_registry())

    with tool_context(workspace):
        result = await handler(
            ToolCall(
                tool_use_id="tc-glob-outside",
                tool_name="glob_search",
                arguments={"pattern": "*.txt", "path": str(outside)},
            )
        )

    envelope = json.loads(result.content)

    assert result.is_error is True
    assert envelope["status"] == "error"
    assert envelope["tool"] == "glob_search"
    assert "outside active read roots" in envelope["user_message"]
    assert "internal error" not in envelope["user_message"]
    assert envelope["retry_allowed"] is False


@pytest.mark.asyncio
async def test_workspace_strict_blocks_nonexistent_outside_before_not_found(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside_missing = tmp_path / "outside" / "missing.txt"
    outside_missing_dir = tmp_path / "outside" / "missing-dir"

    with tool_context(workspace):
        for call in (
            lambda: fs.read_file(str(outside_missing)),
            lambda: fs.list_dir(str(outside_missing_dir)),
            lambda: fs.glob_search("*.txt", path=str(outside_missing_dir)),
            lambda: fs.grep_search("needle", path=str(outside_missing_dir)),
        ):
            with pytest.raises(ToolError, match="outside active read roots"):
                await call()


@pytest.mark.asyncio
async def test_workspace_strict_disabled_allows_outside_read_when_not_sensitive(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")

    with tool_context(workspace, strict=False):
        assert "outside" in await fs.read_file(str(outside))


def _make_symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink unsupported/unavailable: {exc}")


@pytest.mark.asyncio
async def test_workspace_strict_blocks_read_file_symlink_escape(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    link = workspace / "link.txt"
    _make_symlink(link, outside)

    with tool_context(workspace):
        with pytest.raises(ToolError, match="outside active read roots"):
            await fs.read_file(str(link))


@pytest.mark.asyncio
async def test_workspace_strict_surfaces_list_dir_symlink_escape(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    link = workspace / "link.txt"
    _make_symlink(link, outside)

    with tool_context(workspace):
        output = await fs.list_dir(str(workspace))

    assert "[blocked]" in output
    assert "outside active read roots" in output


@pytest.mark.asyncio
async def test_workspace_strict_surfaces_glob_and_grep_symlink_escape(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("needle\n", encoding="utf-8")
    link = workspace / "link.txt"
    _make_symlink(link, outside)

    with tool_context(workspace):
        globbed = await fs.glob_search("*.txt", path=str(workspace))
        grepped = await fs.grep_search("needle", path=str(workspace))

    assert "[blocked]" in globbed
    assert "outside active read roots" in globbed
    assert "[blocked]" in grepped
    assert "outside active read roots" in grepped


@pytest.mark.asyncio
async def test_sensitive_path_priority_over_workspace_strict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "secret"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("secret\n", encoding="utf-8")

    monkeypatch.setattr(
        "agentos.sandbox.sensitive_paths.is_sensitive_path",
        lambda path: "/secret" if "secret" in path else None,
    )

    with tool_context(workspace):
        file_result = json.loads(await fs.read_file(str(outside_file)))
        dir_result = json.loads(await fs.list_dir(str(outside)))

    assert file_result["reason"] == "sensitive_path"
    assert dir_result["reason"] == "sensitive_path"
    assert "workspace_strict" not in file_result.get("message", "")
    assert "workspace_strict" not in dir_result.get("message", "")


@pytest.mark.asyncio
async def test_read_file_blocks_the_windows_gh_token_under_appdata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#3078: the new AppData entry is enforced by the file tool itself."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    appdata = tmp_path / "Roaming"
    hosts = appdata / "GitHub CLI" / "hosts.yml"
    hosts.parent.mkdir(parents=True)
    hosts.write_text("github.com:\n    oauth_token: not-a-real-token\n", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(appdata))

    with tool_context(workspace, strict=False):
        payload = json.loads(await fs.read_file(str(hosts)))

    assert payload["reason"] == "sensitive_path"
    assert payload["sensitive_path"] == "~/AppData/Roaming/GitHub CLI"


@pytest.mark.asyncio
async def test_read_file_allows_a_workspace_hosts_yml(tmp_path: Path) -> None:
    """#3078: ``hosts.yml`` is an Ansible inventory too, so its name alone
    must not trip the sensitive-path block."""
    workspace = tmp_path / "workspace"
    inventory = workspace / "inventory" / "hosts.yml"
    inventory.parent.mkdir(parents=True)
    inventory.write_text("all:\n  hosts:\n    web1:\n", encoding="utf-8")

    with tool_context(workspace):
        result = await fs.read_file("inventory/hosts.yml")

    assert "web1" in result


@pytest.mark.asyncio
async def test_list_dir_broken_symlink_does_not_crash(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "valid.txt").write_text("hello", encoding="utf-8")
    missing_target = workspace / "nonexistent.txt"
    broken_link = workspace / "broken_link.txt"
    _make_symlink(broken_link, missing_target)

    with tool_context(workspace, strict=False):
        output = await fs.list_dir(str(workspace))

    assert "[file] valid.txt" in output
    assert "broken_link.txt" in output


@pytest.mark.asyncio
async def test_write_file_records_workspace_write_on_both_create_and_overwrite(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = ToolContext(workspace_dir=str(workspace))
    token = current_tool_context.set(ctx)
    raw_write_file = fs.write_file.__wrapped__.__wrapped__
    target = workspace / "report.html"
    try:
        # First write: file is created
        await raw_write_file(str(target), "<h1>Initial</h1>")
        assert len(ctx.workspace_file_writes) == 1
        assert ctx.workspace_file_writes[0]["name"] == "report.html"

        # Second write: file already exists and is overwritten
        await raw_write_file(str(target), "<h1>Updated</h1>")
        assert len(ctx.workspace_file_writes) == 2
        assert ctx.workspace_file_writes[1]["name"] == "report.html"
    finally:
        current_tool_context.reset(token)


@pytest.mark.asyncio
async def test_edit_file_records_workspace_write(tmp_path: Path) -> None:
    """An in-place edit is a workspace write too (#1689).

    ``auto_publish_omitted_workspace_artifacts`` reads ``ctx.workspace_file_writes``
    to find deliverables the turn touched; ``edit_file`` used to skip the record,
    so a report edited in place was never auto-published.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "report.md"
    target.write_text("initial report draft", encoding="utf-8")
    ctx = ToolContext(workspace_dir=str(workspace))
    token = current_tool_context.set(ctx)
    raw_edit_file = fs.edit_file.__wrapped__.__wrapped__
    try:
        result = await raw_edit_file(str(target), "draft", "final")
        assert result.startswith("Edited ")
        assert target.read_text(encoding="utf-8") == "initial report final"
        assert len(ctx.workspace_file_writes) == 1
        record = ctx.workspace_file_writes[0]
        assert record["name"] == "report.md"
        assert record["relative_path"] == "report.md"
        assert record["suffix"] == ".md"
        assert Path(record["path"]) == target.resolve()
    finally:
        current_tool_context.reset(token)


@pytest.mark.asyncio
async def test_edit_file_gated_outside_workspace_records_nothing(tmp_path: Path) -> None:
    """An edit that never wrote (out-of-workspace approval gate) leaves no record."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("alpha beta", encoding="utf-8")
    ctx = ToolContext(workspace_dir=str(workspace))
    token = current_tool_context.set(ctx)
    raw_edit_file = fs.edit_file.__wrapped__.__wrapped__
    try:
        result = await raw_edit_file(str(outside), "beta", "gamma")
        assert not result.startswith("Edited ")
        assert outside.read_text(encoding="utf-8") == "alpha beta"
        assert ctx.workspace_file_writes == []
    finally:
        current_tool_context.reset(token)


def _parent_and_nested_agent_workspace(tmp_path: Path) -> tuple[Path, Path]:
    parent = tmp_path / "home" / ".agentos" / "workspace"
    agent = parent / "agents" / "coder"
    (agent / "projects").mkdir(parents=True)
    (agent / "projects" / "own.json").write_text("{}", encoding="utf-8")
    (parent / "projects" / "app").mkdir(parents=True)
    (parent / "projects" / "app" / "main.py").write_text("print('parent')\n", encoding="utf-8")
    return parent, agent


@pytest.mark.asyncio
async def test_file_tools_reach_a_real_workspace_dir_outside_the_agent_workspace(
    tmp_path: Path,
) -> None:
    # An agent whose workspace sits inside another one asked for the outer
    # ``projects/app`` and was answered from its own ``projects/``: the path
    # has a ``workspace`` segment, so it was taken for an alias of the active
    # workspace. A directory that exists is not an alias.
    parent, agent = _parent_and_nested_agent_workspace(tmp_path)

    with tool_context(agent, strict=False):
        listed = await fs.list_dir(str(parent / "projects" / "app"))
        top = await fs.list_dir(str(parent))
        text = await fs.read_file(str(parent / "projects" / "app" / "main.py"))
        found = await fs.glob_search("*.py", path=str(parent / "projects" / "app"))

    assert "main.py" in listed
    assert "agents/" in top and "own.json" not in top
    assert "print('parent')" in text
    assert "main.py" in found


@pytest.mark.asyncio
async def test_strict_read_still_refuses_a_real_workspace_dir_outside_the_agent_workspace(
    tmp_path: Path,
) -> None:
    parent, agent = _parent_and_nested_agent_workspace(tmp_path)

    with tool_context(agent, strict=True):
        with pytest.raises(ToolError, match="outside active read roots"):
            await fs.read_file(str(parent / "projects" / "app" / "main.py"))


def test_resolve_path_keeps_the_sandbox_alias_inside_a_nested_agent_workspace(
    tmp_path: Path,
) -> None:
    _parent, agent = _parent_and_nested_agent_workspace(tmp_path)

    with tool_context(agent, strict=False):
        assert fs._resolve_path("/workspace/projects/own.json") == (
            agent / "projects" / "own.json"
        ).resolve(strict=False)
