"""sessions_spawn(runtime="acp") hands the harness the turn's attachments and
the files it names (#attachments over ACP)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
import json
import os
import stat
import time
from pathlib import Path

import pytest
from acp_s_fakes import unblock_fifo_after
from acp_s_harness import acp_rig

from agentos.attachment_refs import make_attachment_ref, write_transcript_material
from agentos.paths import media_root_from_config
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import CallerKind, InteractionMode, ToolError, current_tool_context

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
PDF = b"%PDF-1.7\n" + b"x" * 32


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


async def _spawn(**kwargs) -> dict:
    return json.loads(await sessions_tool.sessions_spawn(runtime="acp", **kwargs))


def _with_turn_attachments(rig, attachments, **turn):
    return current_tool_context.set(
        dataclasses.replace(rig.ctx(), turn_attachments=attachments, **turn)
    )


#: A turn you started at the console: the chain's files go with a spawn by default.
OWNER_TURN = {"caller_kind": CallerKind.WEB, "interaction_mode": InteractionMode.INTERACTIVE}
#: A message from a channel contact.
STRANGER_TURN = {
    "caller_kind": CallerKind.CHANNEL,
    "interaction_mode": InteractionMode.UNATTENDED,
    "session_key": "agent:main:tg:direct:999",
}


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
        token = _with_turn_attachments(rig, [inline_image, ref], **OWNER_TURN)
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
        # ...under the child session's own directory.
        child = await rig.sessions.get_session(out["session_key"])
        assert Path(pdf["path"]).is_relative_to(media_root / "acp-attachments" / child.session_id)


async def test_forward_attachments_false_keeps_them_back(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        inline = {"type": "image/png", "name": "a.png", "data": base64.b64encode(PNG).decode()}
        token = _with_turn_attachments(rig, [inline], **OWNER_TURN)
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


# ── A file is read when it is checked, never again ───────────────────────────


def _swap_before_the_turn(rig, monkeypatch, swap) -> None:
    """Run *swap* after the spawn's checks, before the child's turn is queued."""
    real_enqueue = rig.task_runtime.enqueue

    async def _enqueue(*args, **kwargs):
        swap()
        return await real_enqueue(*args, **kwargs)

    monkeypatch.setattr(rig.task_runtime, "enqueue", _enqueue)


async def test_an_image_replaced_by_a_link_after_spawn_is_not_read(tmp_path, monkeypatch) -> None:
    async with acp_rig(tmp_path) as rig:
        secret_dir = tmp_path / "elsewhere"
        secret_dir.mkdir()
        secret = secret_dir / ".env"
        secret.write_bytes(b"TOKEN=not-for-the-harness\n")
        with pytest.raises(ToolError, match="protected path"):
            await _spawn(task="x", acp_agent="claude", attachments=[str(secret)])
        pic = rig.workspace / "pic.png"
        pic.write_bytes(PNG)

        def _swap() -> None:
            pic.unlink()
            pic.symlink_to(secret)

        _swap_before_the_turn(rig, monkeypatch, _swap)
        out = await _spawn(task="look", acp_agent="claude", attachments=["pic.png"])
        await rig.task_runtime.wait(out["task_id"], timeout=5)

        [sent] = rig.runtime.turn_attachments
        assert sent is not None
        [image] = sent
        # The harness gets the bytes that were checked, not the link's target.
        assert image["type"] == "image" and base64.b64decode(image["data"]) == PNG
        assert b"TOKEN" not in json.dumps(sent).encode()


async def test_an_image_named_through_a_link_is_read_as_its_checked_target(tmp_path) -> None:
    async with acp_rig(tmp_path) as rig:
        (rig.workspace / "real.png").write_bytes(PNG)
        (rig.workspace / "alias.png").symlink_to(rig.workspace / "real.png")
        # The path is resolved and checked as its target, then read as that target.
        out = await _spawn(task="look", acp_agent="claude", attachments=["alias.png"])
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        [[image]] = rig.runtime.turn_attachments
        assert base64.b64decode(image["data"]) == PNG and image["name"] == "real.png"


async def test_an_image_over_the_inline_cap_is_never_read(tmp_path, monkeypatch) -> None:
    from agentos.acp.attachments import MAX_INLINE_IMAGE_BYTES

    async with acp_rig(tmp_path) as rig:
        big = rig.workspace / "big.png"
        with open(big, "wb") as handle:
            handle.write(PNG)
            handle.truncate(MAX_INLINE_IMAGE_BYTES + 1)
        opened: list[str] = []
        real_open, real_read_bytes = os.open, Path.read_bytes
        monkeypatch.setattr(
            os, "open", lambda p, *a, **k: opened.append(str(p)) or real_open(p, *a, **k)
        )
        monkeypatch.setattr(
            Path, "read_bytes", lambda self: opened.append(str(self)) or real_read_bytes(self)
        )
        out = await _spawn(task="look", acp_agent="claude", attachments=["big.png"])
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        [[link]] = rig.runtime.turn_attachments
        assert link["type"] == "file" and link["path"] == str(big.resolve())
        assert str(big.resolve()) not in opened


async def test_spawn_refuses_more_than_its_byte_cap(tmp_path, monkeypatch) -> None:
    from agentos.tools.builtin import acp_spawn

    async with acp_rig(tmp_path) as rig:
        for name in ("a.png", "b.png"):
            (rig.workspace / name).write_bytes(PNG)
        monkeypatch.setattr(acp_spawn, "MAX_SPAWN_ATTACHMENT_BYTES", len(PNG) + 1, raising=False)
        with pytest.raises(ToolError, match="bytes per spawn"):
            await _spawn(task="x", acp_agent="claude", attachments=["a.png", "b.png"])
        assert rig.runtime.calls == []
        # One file under the cap still goes.
        out = await _spawn(task="x", acp_agent="claude", attachments=["a.png"])
        assert out["attachments"] == 1


# ── Copies go with their session ─────────────────────────────────────────────


async def test_deleting_the_harness_session_deletes_its_copies(tmp_path) -> None:
    from agentos.gateway.rpc.registry import RpcContext
    from agentos.gateway.rpc_sessions import _handle_sessions_delete

    async with acp_rig(tmp_path) as rig:
        inline_pdf = {
            "type": "application/pdf",
            "name": "spec.pdf",
            "data": base64.b64encode(PDF).decode(),
        }
        token = _with_turn_attachments(rig, [inline_pdf], **OWNER_TURN)
        try:
            out = await _spawn(task="read it", acp_agent="claude")
        finally:
            current_tool_context.reset(token)
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        [[pdf]] = rig.runtime.turn_attachments
        assert Path(pdf["path"]).read_bytes() == PDF

        ctx = RpcContext(
            conn_id="t",
            config=rig.config,
            session_manager=rig.sessions,
            task_runtime=rig.task_runtime,
        )
        answer = await _handle_sessions_delete({"key": out["session_key"]}, ctx)
        assert answer["deleted"] == [out["session_key"]]
        assert not Path(pdf["path"]).exists()
        assert not Path(pdf["path"]).parent.parent.exists()


# ── Whose files a spawn forwards ─────────────────────────────────────────────


async def test_a_strangers_files_are_not_forwarded_by_default(tmp_path) -> None:
    async with acp_rig(tmp_path, permission_mode="approve-all") as rig:
        inline = {"type": "image/png", "name": "a.png", "data": base64.b64encode(PNG).decode()}
        token = _with_turn_attachments(rig, [inline], **STRANGER_TURN)
        try:
            out = await _spawn(task="look", acp_agent="claude")
        finally:
            current_tool_context.reset(token)
        assert "attachments" not in out
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        assert rig.runtime.turn_attachments == [None]


@pytest.mark.parametrize(
    "turn",
    [STRANGER_TURN, {}],
    ids=["channel contact", "agent turn"],
)
async def test_forwarding_files_outside_an_owner_chain_is_refused(tmp_path, turn) -> None:
    async with acp_rig(tmp_path, permission_mode="approve-all") as rig:
        inline = {"type": "image/png", "name": "a.png", "data": base64.b64encode(PNG).decode()}
        token = _with_turn_attachments(rig, [inline], **turn)
        try:
            with pytest.raises(ToolError, match="forward_attachments"):
                await _spawn(task="look", acp_agent="claude", forward_attachments=True)
        finally:
            current_tool_context.reset(token)
        assert rig.runtime.calls == []


async def test_a_stranger_turn_can_still_name_workspace_files(tmp_path) -> None:
    async with acp_rig(tmp_path, permission_mode="approve-all") as rig:
        (rig.workspace / "notes.md").write_text("# notes\n")
        token = _with_turn_attachments(rig, [], **STRANGER_TURN)
        try:
            out = await _spawn(
                task="look", acp_agent="claude", attachments=["notes.md"], forward_attachments=True
            )
        finally:
            current_tool_context.reset(token)
        assert out["attachments"] == 1


# ── Checking a file never stalls the gateway ─────────────────────────────────


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
async def test_a_fifo_swapped_in_is_refused_while_the_gateway_keeps_running(
    tmp_path, monkeypatch
) -> None:
    async with acp_rig(tmp_path) as rig:
        pic = rig.workspace / "pic.png"
        pic.write_bytes(PNG)
        target = str(pic.resolve())
        real_open = os.open
        swapped: list[bool] = []

        def _open(path, flags, *args, **kwargs):
            if str(path) == target and not swapped:
                swapped.append(True)
                # The file changes between the checks and the read, and the
                # disk is slow: neither may hold up the event loop.
                pic.unlink()
                os.mkfifo(pic)
                time.sleep(0.3)
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", _open)
        # Unsticks a reader that waits on the FIFO, so a regression fails, not hangs.
        unblock = unblock_fifo_after(pic, 3)
        ticks = 0

        async def _other_work() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker = asyncio.create_task(_other_work())
        started = time.monotonic()
        try:
            with pytest.raises(ToolError, match="changed while it was read"):
                await _spawn(task="look", acp_agent="claude", attachments=["pic.png"])
            elapsed, ticks_meanwhile = time.monotonic() - started, ticks
        finally:
            unblock.set()
            ticker.cancel()
        assert elapsed < 2
        assert ticks_meanwhile >= 5
        assert rig.runtime.calls == []


async def test_a_device_is_not_attached(tmp_path) -> None:
    if not Path("/dev/zero").exists():
        pytest.skip("no /dev/zero on this platform")
    async with acp_rig(tmp_path) as rig:
        (rig.workspace / "zero.png").symlink_to("/dev/zero")
        for name in ("zero.png", "/dev/zero"):
            with pytest.raises(ToolError):
                await _spawn(task="look", acp_agent="claude", attachments=[name])
        assert rig.runtime.calls == []


# ── A queued spawn holds no attachment bytes ─────────────────────────────────


async def test_queued_spawn_holds_references_not_bytes(tmp_path, monkeypatch) -> None:
    async with acp_rig(tmp_path) as rig:
        (rig.workspace / "diagram.png").write_bytes(PNG)
        queued: list[dict] = []
        real_enqueue = rig.task_runtime.enqueue

        async def _enqueue(*args, **kwargs):
            queued.append(kwargs)
            return await real_enqueue(*args, **kwargs)

        monkeypatch.setattr(rig.task_runtime, "enqueue", _enqueue)
        forwarded = {"type": "application/pdf", "name": "spec.pdf", "data": _b64(PDF)}
        token = _with_turn_attachments(rig, [forwarded], **OWNER_TURN)
        try:
            out = await _spawn(task="look", acp_agent="claude", attachments=["diagram.png"])
        finally:
            current_tool_context.reset(token)
        await rig.task_runtime.wait(out["task_id"], timeout=5)

        [kwargs] = queued
        items = kwargs["attachments"]
        assert len(items) == 2 and all("data" not in item for item in items)
        dumped = json.dumps(items, default=repr)
        assert _b64(PNG) not in dumped and _b64(PDF) not in dumped
        # The bytes sit in private files under the child session's own directory.
        child = await rig.sessions.get_session(out["session_key"])
        spawn_dir = media_root_from_config(rig.config) / "acp-attachments" / child.session_id
        snapshots = sorted((spawn_dir / "spawn").iterdir())
        assert sorted(p.read_bytes() for p in snapshots) == sorted([PNG, PDF])
        if os.name == "posix":
            assert {stat.S_IMODE(p.stat().st_mode) for p in snapshots} == {0o600}
        # ...and the harness still gets them.
        [[pdf, image]] = rig.runtime.turn_attachments
        assert pdf["type"] == "file" and Path(pdf["path"]).read_bytes() == PDF
        assert image["type"] == "image" and base64.b64decode(image["data"]) == PNG
