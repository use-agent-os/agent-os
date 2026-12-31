"""The files copied out for a harness session go with it, whatever removes it (#4427).

``acp.attachments`` keeps them under ``<media>/acp-attachments/<session_id>``.
Only ``sessions.delete`` used to clean them; the manager's delete, prune and
cap, and the cron reaper left them behind for good.
"""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from acp_s_harness import acp_rig

import agentos.gateway.rpc_sessions  # noqa: F401 - registers sessions.*
from agentos.acp import attachments as acp_att
from agentos.gateway import acp_dispatch
from agentos.gateway.acp_wiring import remove_copies_with_sessions
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.paths import media_root_from_config
from agentos.scheduler.reaper import SessionReaper
from agentos.session.manager import SessionManager
from agentos.session.models import SessionIntent, SessionNode
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import sessions as sessions_tool

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
#: Expired by every maintenance rule (epoch ms).
_LONG_AGO = 1_000
_GONE = "cron:job-1:run:gone"  # a key the reaper takes too
_KEPT = "agent:main:acp:kept"
_HARNESS = "agent:main:acp:child"


class _Gateway:
    def __init__(self, tmp_path: Path, storage: SessionStorage) -> None:
        self.media = tmp_path / "media"
        self.config = GatewayConfig.model_validate({"attachments": {"media_root": str(self.media)}})
        self.storage = storage
        self.sessions = SessionManager(storage, inject_time_prefix=False)

    def copy_for(self, session_id: str) -> Path:
        """A named copy, made as a harness turn makes it."""
        pdf = base64.b64encode(b"%PDF-1").decode()
        [item] = acp_att.acp_attachments(
            [{"type": "application/pdf", "name": "spec.pdf", "data": pdf}],
            media_root=self.media,
            session_id=session_id,
        )
        path = Path(item["path"])
        assert path.is_file()
        return path

    async def add(self, key: str, *, updated_at: int | None = None) -> Path:
        node = await self.sessions.create(key, origin={"kind": "acp", "agent_id": "claude"})
        if updated_at is not None:
            assert await self.storage.touch_session(key, updated_at=updated_at)
        return self.copy_for(node.session_id)

    async def rpc(self, method: str, **params: Any) -> Any:
        ctx = RpcContext(conn_id="test", config=self.config, session_manager=self.sessions)
        return await get_dispatcher().dispatch("r", method, params, ctx)


@pytest_asyncio.fixture
async def gateway(tmp_path: Path) -> AsyncIterator[_Gateway]:
    storage = await SessionStorage.open(":memory:")
    gateway = _Gateway(tmp_path, storage)
    remove_copies_with_sessions(gateway.config, storage)
    yield gateway
    await storage.close()


async def _rpc_delete(gateway: _Gateway) -> None:
    res = await gateway.rpc("sessions.delete", key=_GONE)
    assert res.ok and res.payload == {"deleted": [_GONE], "errors": []}


_REMOVALS: dict[str, Callable[[_Gateway], Awaitable[Any]]] = {
    "sessions.delete": _rpc_delete,
    "manager.delete": lambda g: g.sessions.delete(_GONE),
    "manager.prune_stale": lambda g: g.sessions.prune_stale(60_000),
    "manager.cap_entries": lambda g: g.sessions.cap_entries(1),
    "storage.prune_stale_sessions": lambda g: g.storage.prune_stale_sessions(_LONG_AGO + 1),
    "reaper": lambda g: SessionReaper(g.storage)._do_reap(),
}


@pytest.mark.parametrize("removal", _REMOVALS)
async def test_every_removal_deletes_the_copies_of_that_session_only(
    gateway: _Gateway, removal: str
) -> None:
    gone = await gateway.add(_GONE, updated_at=_LONG_AGO)
    kept = await gateway.add(_KEPT)

    await _REMOVALS[removal](gateway)

    assert await gateway.storage.get_session(_GONE) is None
    assert not gone.parents[1].exists()
    assert await gateway.storage.get_session(_KEPT) is not None
    assert kept.is_file()


async def test_a_cleanup_that_fails_does_not_fail_the_removal(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_args: Any) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(acp_att, "remove_session_copies", refuse)
    remove_copies_with_sessions(gateway.config, gateway.storage)
    await gateway.add(_GONE, updated_at=_LONG_AGO)
    other = "agent:main:acp:also-stale"
    await gateway.add(other, updated_at=_LONG_AGO)

    assert await gateway.sessions.prune_stale(60_000) == 2

    assert await gateway.storage.count_sessions() == 0
    assert "in use" in caplog.text


async def test_a_removal_that_fails_keeps_the_copies(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = await gateway.add(_GONE)
    execute = gateway.storage.conn.execute

    def broken(sql: str, *args: Any) -> Any:
        if sql.startswith("DELETE FROM sessions "):
            raise OSError("disk full")
        return execute(sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(gateway.storage.conn, "execute", broken)
        with pytest.raises(OSError, match="disk full"):
            await gateway.sessions.delete(_GONE)

    assert await gateway.storage.get_session(_GONE) is not None
    assert copy.is_file()


@pytest.mark.parametrize("reset", ["destructive", "archive_only", "sessions.reset"])
async def test_a_reset_keeps_the_copies_until_the_session_is_removed(
    gateway: _Gateway, reset: str
) -> None:
    """The harness goes on with its conversation, which links to the files."""
    copies = [await gateway.add(_HARNESS)]
    await gateway.sessions.update(
        _HARNESS, origin={"kind": "acp", "agent_id": "claude", "acp_session_id": "harness-1"}
    )

    for _ in range(2):
        await gateway.sessions.append_message(_HARNESS, role="user", content="read it")
        if reset == "destructive":
            await gateway.sessions.apply_intent(_HARNESS, SessionIntent.RESET_SAME_KEY)
        elif reset == "archive_only":
            await gateway.sessions.rotate_session_id_archive_only(_HARNESS)
        else:
            res = await gateway.rpc("sessions.reset", key=_HARNESS)
            assert res.ok, res.error
        node = await gateway.storage.get_session(_HARNESS)
        assert node is not None
        # Why they stay: the next turn resumes this very conversation.
        assert node.origin is not None and node.origin["acp_session_id"] == "harness-1"
        assert all(copy.is_file() for copy in copies)
        copies.append(gateway.copy_for(node.session_id))

    assert len({copy.parents[1] for copy in copies}) == 3
    await gateway.sessions.delete(_HARNESS)
    assert not any(copy.parents[1].exists() for copy in copies)


async def test_a_reset_chat_keeps_no_list_of_ids(gateway: _Gateway) -> None:
    """Only harness sessions have copies; a chat's row is left as it was."""
    await gateway.sessions.create("agent:main:webchat:direct:u1")
    await gateway.sessions.rotate_session_id_archive_only("agent:main:webchat:direct:u1")
    node = await gateway.storage.get_session("agent:main:webchat:direct:u1")
    assert node is not None and node.origin is None


def test_a_snapshot_a_queued_spawn_waits_for_is_never_removed(tmp_path: Path) -> None:
    name = acp_att.write_snapshot(tmp_path, "sid-1", PNG)
    snapshot = tmp_path / "acp-attachments" / "sid-1" / "spawn" / name
    named = snapshot.parents[1] / ("a" * 64) / "spec.pdf"
    named.parent.mkdir()
    named.write_bytes(b"%PDF")

    acp_att.remove_session_copies(tmp_path, "sid-1")
    assert snapshot.read_bytes() == PNG
    assert not named.parent.exists()

    # Its turn ended without reading it: now nothing waits for it.
    acp_att.discard_snapshots([{acp_att.SNAPSHOT_KEY: name}])
    acp_att.remove_session_copies(tmp_path, "sid-1")
    assert not snapshot.parents[1].exists()


async def test_removing_a_queued_spawns_session_frees_its_snapshot_and_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with acp_rig(tmp_path) as rig:
        rig.sessions.attach_task_runtime(rig.task_runtime)
        (rig.workspace / "diagram.png").write_bytes(PNG)
        gate = asyncio.Event()

        async def held_back(*_args: Any, **_kwargs: Any) -> Any:
            await gate.wait()  # the turn waits, its attachments unread
            return await setup(*_args, **_kwargs)

        setup = acp_dispatch.run_pending_worktree_setup
        monkeypatch.setattr(acp_dispatch, "run_pending_worktree_setup", held_back)
        held_before = acp_att.held_snapshot_bytes()
        removed, queued = [
            json.loads(
                await sessions_tool.sessions_spawn(
                    runtime="acp", task="look", acp_agent="claude", attachments=["diagram.png"]
                )
            )
            for _ in range(2)
        ]
        dirs: list[Path] = []
        for out in (removed, queued):
            node: SessionNode = await rig.sessions.get_session(out["session_key"])
            media = media_root_from_config(rig.config)
            dirs.append(media / "acp-attachments" / node.session_id / "spawn")

        await rig.sessions.delete(removed["session_key"])

        assert not dirs[0].parent.exists()
        assert len(list(dirs[1].iterdir())) == 1
        assert acp_att.held_snapshot_bytes() == held_before + len(PNG)
        gate.set()
        # The removed turn logs that its row is gone, twice and with a traceback:
        # on a slow runner that alone takes seconds.
        await rig.task_runtime.wait(queued["task_id"], timeout=60)
        [[image]] = rig.runtime.turn_attachments
        assert base64.b64decode(image["data"]) == PNG


def test_copies_that_cannot_be_deleted_are_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows a file the harness has open stays; that must leave a trace."""
    (tmp_path / "acp-attachments" / "sid-1").mkdir(parents=True)
    logged: list[str] = []
    monkeypatch.setattr(shutil, "rmtree", lambda *_a, **_k: None)
    monkeypatch.setattr(acp_att._log, "warning", lambda event, **_kw: logged.append(event))
    acp_att.remove_session_copies(tmp_path, "sid-1")
    assert logged == ["acp.attachments.copies_not_removed"]


async def test_the_gateway_wires_the_cleanup_at_boot(tmp_path: Path) -> None:
    from agentos.gateway.boot import build_services

    config = GatewayConfig.model_validate({"state_dir": str(tmp_path / "state")})
    svc = await build_services(config=config, start_scheduler=False)
    try:
        node = await svc.session_manager.create(_HARNESS, origin={"kind": "acp"})
        copies = tmp_path / "media" / "acp-attachments" / node.session_id
        (copies / "sha").mkdir(parents=True)
        await svc.session_manager.delete(_HARNESS)
        assert not copies.exists()
    finally:
        await svc.close()
