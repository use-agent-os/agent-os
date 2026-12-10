"""sessions_spawn(runtime="acp") hands the harness the turn's attachments and
the files it names (#attachments over ACP)."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
from pathlib import Path

import pytest
from acp_s_harness import acp_rig

from agentos.attachment_refs import make_attachment_ref, write_transcript_material
from agentos.paths import media_root_from_config
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import ToolError, current_tool_context

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
PDF = b"%PDF-1.7\n" + b"x" * 32


async def _spawn(**kwargs) -> dict:
    return json.loads(await sessions_tool.sessions_spawn(runtime="acp", **kwargs))


def _with_turn_attachments(rig, attachments):
    return current_tool_context.set(dataclasses.replace(rig.ctx(), turn_attachments=attachments))


async def test_spawn_forwards_turn_attachments_to_the_harness(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        media_root = media_root_from_config(rig.config)
        sha, _path, _ = write_transcript_material(
            media_root=media_root, session_id="parent-sid", payload=PDF
        )
        ref = make_attachment_ref(
            sha256=sha,
            name="spec.pdf",
            mime="application/pdf",
            size=len(PDF),
            session_id="parent-sid",
            source="upload",
        )
        inline_image = {
            "type": "image/png",
            "name": "shot.png",
            "data": base64.b64encode(PNG).decode(),
        }
        token = _with_turn_attachments(rig, [inline_image, ref])
        try:
            out = await _spawn(task="read the attached spec", acp_agent="claude")
        finally:
            current_tool_context.reset(token)
        assert out["attachments"] == 2
        await rig.task_runtime.wait(out["task_id"], timeout=5)

        [sent] = rig.runtime.turn_attachments
        assert sent is not None and len(sent) == 2
        image, pdf = sent
        assert image["type"] == "image" and image["mime_type"] == "image/png"
        assert base64.b64decode(image["data"]) == PNG
        assert pdf["type"] == "file" and pdf["name"] == "spec.pdf"
        # A named copy the harness can open by its extension.
        assert Path(pdf["path"]).name == "spec.pdf"
        assert open(pdf["path"], "rb").read() == PDF
        assert hashlib.sha256(PDF).hexdigest() in pdf["path"]


async def test_forward_attachments_false_keeps_them_back(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        inline = {"type": "image/png", "name": "a.png", "data": base64.b64encode(PNG).decode()}
        token = _with_turn_attachments(rig, [inline])
        try:
            out = await _spawn(task="no files", acp_agent="claude", forward_attachments=False)
        finally:
            current_tool_context.reset(token)
        assert "attachments" not in out
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        assert rig.runtime.turn_attachments == [None]


async def test_spawn_attaches_named_workspace_files(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        (rig.workspace / "diagram.png").write_bytes(PNG)
        (rig.workspace / "notes.md").write_text("# notes\n")
        out = await _spawn(task="look", acp_agent="claude", attachments=["diagram.png", "notes.md"])
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        [sent] = rig.runtime.turn_attachments
        assert sent is not None
        image, notes = sent
        assert image["type"] == "image" and base64.b64decode(image["data"]) == PNG
        assert notes == {
            "type": "file",
            "path": str((rig.workspace / "notes.md").resolve()),
            "name": "notes.md",
            "mime_type": "text/markdown",
        }


async def test_spawn_refuses_a_missing_attachment_before_creating_the_child(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        with pytest.raises(ToolError, match="file not found"):
            await _spawn(task="x", acp_agent="claude", attachments=["nope.txt"])
        assert rig.runtime.calls == []
        children = [s for s in await rig.sessions.list_sessions() if ":acp:" in s["session_key"]]
        assert children == []


async def test_attachments_param_is_acp_only(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        (rig.workspace / "a.txt").write_text("a")
        with pytest.raises(ToolError, match="runtime='acp'"):
            await sessions_tool.sessions_spawn(task="x", attachments=["a.txt"])
