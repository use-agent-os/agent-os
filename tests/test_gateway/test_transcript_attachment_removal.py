"""A session's stored attachments go with it, unless something may need them (#4427).

They are kept under ``<media>/transcripts/<session_id>/<sha256>``, and no
removal used to delete them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

import agentos.gateway.rpc_sessions  # noqa: F401 - registers sessions.*
from agentos import attachment_refs
from agentos.acp import attachments as acp_att
from agentos.attachment_refs import transcript_material_dir, write_transcript_material
from agentos.gateway.acp_wiring import remove_copies_with_sessions
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.scheduler.reaper import SessionReaper
from agentos.session.manager import SessionManager
from agentos.session.models import SessionIntent
from agentos.session.storage import SessionStorage

_LONG_AGO = 1_000  # expired by every maintenance rule (epoch ms)
_GONE = "cron:job-1:run:gone"  # a key the reaper takes too
_KEPT = "agent:main:webchat:direct:kept"


class _Gateway:
    def __init__(self, tmp_path: Path, storage: SessionStorage) -> None:
        self.media = tmp_path / "media"
        self.config = GatewayConfig.model_validate({"attachments": {"media_root": str(self.media)}})
        self.storage = storage
        self.sessions = SessionManager(storage, inject_time_prefix=False)

    def store(self, scope: str) -> Path:
        _sha, path, _wrote = write_transcript_material(
            media_root=self.media, session_id=scope, payload=b"%PDF-1"
        )
        return path

    async def add(self, key: str, **fields: Any) -> Path:
        """A session with one stored attachment; the attachment's path."""
        node = await self.sessions.create(key, **fields)
        return self.store(node.session_id)

    async def delete_rpc(self) -> None:
        ctx = RpcContext(conn_id="test", config=self.config, session_manager=self.sessions)
        res = await get_dispatcher().dispatch("r", "sessions.delete", {"key": _GONE}, ctx)
        assert res.ok and res.payload == {"deleted": [_GONE], "errors": []}


@pytest_asyncio.fixture
async def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Gateway]:
    monkeypatch.setenv("AGENTOS_SESSION_ARCHIVE_DIR", str(tmp_path / "archive"))
    storage = await SessionStorage.open(":memory:")
    gateway = _Gateway(tmp_path, storage)
    remove_copies_with_sessions(gateway.config, storage)
    yield gateway
    await storage.close()


_REMOVALS: dict[str, Callable[[_Gateway], Awaitable[Any]]] = {
    "sessions.delete": lambda g: g.delete_rpc(),
    "manager.delete": lambda g: g.sessions.delete(_GONE),
    "manager.prune_stale": lambda g: g.sessions.prune_stale(60_000),
    "manager.cap_entries": lambda g: g.sessions.cap_entries(1),
    "storage.prune_stale_sessions": lambda g: g.storage.prune_stale_sessions(_LONG_AGO + 1),
    "reaper": lambda g: SessionReaper(g.storage)._do_reap(),
}


@pytest.mark.parametrize("removal", _REMOVALS)
async def test_every_removal_deletes_the_attachments_of_that_session_only(
    gateway: _Gateway, removal: str
) -> None:
    gone = await gateway.add(_GONE)
    assert await gateway.storage.touch_session(_GONE, updated_at=_LONG_AGO)
    kept = await gateway.add(_KEPT)

    await _REMOVALS[removal](gateway)

    assert await gateway.storage.get_session(_GONE) is None
    assert not gone.parent.exists()
    assert kept.is_file()


async def test_a_fork_or_a_spawned_session_that_remains_keeps_them(gateway: _Gateway) -> None:
    forked = await gateway.add("agent:main:webchat:direct:forked")
    await gateway.sessions.append_message(
        "agent:main:webchat:direct:forked", role="user", content="see the file"
    )
    await gateway.sessions.branch(
        "agent:main:webchat:direct:forked", "agent:main:fork:1", fork_transcript=True
    )
    spawner = await gateway.add("agent:main:webchat:direct:spawner")
    await gateway.sessions.create(
        "agent:main:subagent:1", spawned_by="agent:main:webchat:direct:spawner"
    )

    await gateway.sessions.delete("agent:main:webchat:direct:forked")
    await gateway.sessions.delete("agent:main:webchat:direct:spawner")

    assert forked.is_file()
    assert spawner.is_file()


@pytest.mark.parametrize("separator", ["/", "\\", "\\\\"])
async def test_a_conversation_that_names_the_directory_keeps_them(
    gateway: _Gateway, separator: str
) -> None:
    path = await gateway.add(_GONE)
    await gateway.sessions.create(_KEPT)
    named = separator.join(["", "media", "transcripts", path.parent.name, path.name])
    await gateway.sessions.append_message(_KEPT, role="user", content=f"read {named}")

    await gateway.sessions.delete(_GONE)

    assert path.is_file()


async def test_a_conversation_that_only_names_the_session_does_not(gateway: _Gateway) -> None:
    path = await gateway.add(_GONE)
    await gateway.sessions.create(_KEPT)
    await gateway.sessions.append_message(_KEPT, role="user", content=f"id {path.parent.name}")

    await gateway.sessions.delete(_GONE)

    assert not path.parent.exists()


@pytest.mark.parametrize("reset", ["destructive", "archive_only"])
async def test_what_a_reset_archived_stays(gateway: _Gateway, reset: str) -> None:
    before = await gateway.add(_GONE)
    await gateway.sessions.append_message(_GONE, role="user", content="read it")
    if reset == "destructive":
        await gateway.sessions.apply_intent(_GONE, SessionIntent.RESET_SAME_KEY)
    else:
        await gateway.sessions.rotate_session_id_archive_only(_GONE)
    node = await gateway.storage.get_session(_GONE)
    assert node is not None
    after = gateway.store(node.session_id)
    assert before.is_file() and before != after

    await gateway.sessions.delete(_GONE)

    assert before.is_file()  # the archive refers to it
    assert not after.parent.exists()


async def test_a_directory_named_by_the_key_is_shared_and_stays(gateway: _Gateway) -> None:
    """Channel turns store under the key's last part, which other sessions share."""
    await gateway.sessions.create("agent:main:main")
    shared = gateway.store("main")

    await gateway.sessions.delete("agent:main:main")

    assert shared.is_file()


@pytest.mark.parametrize("scope", ["main", "..", "", None, "a/b"])
def test_only_a_session_uuid_names_a_directory_to_delete(tmp_path: Path, scope: Any) -> None:
    (tmp_path / "transcripts" / "main").mkdir(parents=True)
    assert attachment_refs.session_material_dir(tmp_path, scope) is None


async def test_a_linked_directory_is_not_followed(gateway: _Gateway, tmp_path: Path) -> None:
    node = await gateway.sessions.create(_GONE)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    link = transcript_material_dir(gateway.media, node.session_id)
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("no symlinks here")

    await gateway.sessions.delete(_GONE)

    assert (outside / "keep").is_file()


@pytest.mark.parametrize("fails", ["check", "delete"])
async def test_a_cleanup_that_fails_keeps_the_files_and_not_the_session(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    def refuse(*_args: Any) -> Any:
        raise OSError("in use")

    path = await gateway.add(_GONE)
    if fails == "check":
        monkeypatch.setattr(gateway.storage, "removed_session_in_use", refuse)
    else:
        monkeypatch.setattr(attachment_refs, "remove_session_material", refuse)

    await gateway.sessions.delete(_GONE)

    assert await gateway.storage.get_session(_GONE) is None
    assert path.is_file()


async def test_harness_copies_that_fail_do_not_keep_the_attachments(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(acp_att, "remove_session_copies", refuse)
    path = await gateway.add(_GONE)

    await gateway.sessions.delete(_GONE)

    assert not path.parent.exists()


async def test_a_removal_that_fails_keeps_the_attachments(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = await gateway.add(_GONE)
    execute = gateway.storage.conn.execute

    def broken(sql: str, *args: Any) -> Any:
        if sql.startswith("DELETE FROM sessions "):
            raise OSError("disk full")
        return execute(sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(gateway.storage.conn, "execute", broken)
        with pytest.raises(OSError, match="disk full"):
            await gateway.sessions.delete(_GONE)

    assert path.is_file()
