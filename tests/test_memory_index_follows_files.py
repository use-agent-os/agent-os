"""The memory index follows the note files, also when no newer file shows the change.

Search answered from a note that was deleted while the gateway was stopped, for
as long as the index lived, and kept the old text of a note that was replaced by
a file with an older time (a restored backup).
"""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from agentos.memory.embedding import NullEmbeddingProvider
from agentos.memory.retrieval import MemoryRetriever
from agentos.memory.store import LongTermMemoryStore
from agentos.memory.sync_manager import MemorySyncManager
from agentos.memory.types import MemorySource


@asynccontextmanager
async def _gateway(
    workspace: Path,
) -> AsyncIterator[tuple[LongTermMemoryStore, MemorySyncManager, MemoryRetriever]]:
    """One gateway run on *workspace*: its index file outlives it."""
    store = LongTermMemoryStore(workspace.parent / "memory.db", NullEmbeddingProvider())
    await store.initialize()
    # The watcher's own rounds stay out of the way: a test syncs when it wants to.
    sync = MemorySyncManager(store, workspace, workspace / "memory", poll_interval=3600)
    await sync.start()
    try:
        yield store, sync, MemoryRetriever(store, sync_manager=sync)
    finally:
        await sync.stop()
        await store.close()


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "memory").mkdir(parents=True)
    (workspace / "MEMORY.md").write_text("Likes tea.\n", encoding="utf-8")
    (workspace / "memory" / "door.md").write_text("The door code is 4711.\n", encoding="utf-8")
    (workspace / "memory" / "trip.md").write_text("The trip starts in Porto.\n", encoding="utf-8")
    return workspace


async def _found(retriever: MemoryRetriever, query: str) -> list[str]:
    return sorted({result.path for result in await retriever.search(query)})


async def test_note_deleted_while_stopped_is_not_found_after_the_start(tmp_path) -> None:
    workspace = _workspace(tmp_path)
    async with _gateway(workspace) as (_store, _sync, retriever):
        assert await _found(retriever, "door code") == ["memory/door.md"]

    (workspace / "memory" / "door.md").unlink()

    async with _gateway(workspace) as (store, _sync, retriever):
        assert await _found(retriever, "door code") == []
        assert await store.list_paths(MemorySource.memory) == ["MEMORY.md", "memory/trip.md"]
        assert await _found(retriever, "Porto") == ["memory/trip.md"]


async def test_note_moved_while_stopped_is_found_once(tmp_path) -> None:
    workspace = _workspace(tmp_path)
    async with _gateway(workspace):
        pass

    (workspace / "memory" / "home").mkdir()
    (workspace / "memory" / "door.md").rename(workspace / "memory" / "home" / "door.md")

    async with _gateway(workspace) as (_store, _sync, retriever):
        assert await _found(retriever, "door code") == ["memory/home/door.md"]


async def test_start_keeps_documents_and_sessions_that_have_no_file(tmp_path) -> None:
    """A session's document is made from its transcript, and a document that an
    older version ingested was never copied into the workspace."""
    workspace = _workspace(tmp_path)
    async with _gateway(workspace) as (store, _sync, _retriever):
        await store.index_file(
            "knowledge_base/manual.pdf", "Press reset.", source=MemorySource.knowledge_base
        )
        await store.index_file("sessions/a/b.md", "Hello.", source=MemorySource.sessions)

    async with _gateway(workspace) as (store, _sync, _retriever):
        assert await store.list_paths(MemorySource.knowledge_base) == ["knowledge_base/manual.pdf"]
        assert await store.list_paths(MemorySource.sessions) == ["sessions/a/b.md"]


async def test_failed_removal_at_the_start_is_tried_again(tmp_path, monkeypatch) -> None:
    workspace = _workspace(tmp_path)
    async with _gateway(workspace):
        pass
    (workspace / "memory" / "door.md").unlink()

    remove = LongTermMemoryStore.remove_file
    failures = ["memory/door.md"]

    async def _remove(self: LongTermMemoryStore, path: str) -> None:
        if path in failures:
            failures.remove(path)
            raise RuntimeError("database is locked")
        await remove(self, path)

    monkeypatch.setattr(LongTermMemoryStore, "remove_file", _remove)
    async with _gateway(workspace) as (store, sync, _retriever):
        assert not failures
        await sync.sync(reason="watch")
        assert "memory/door.md" not in await store.list_paths()


async def test_note_replaced_by_an_older_file_is_indexed_again(tmp_path) -> None:
    workspace = _workspace(tmp_path)
    note = workspace / "memory" / "door.md"
    backup = tmp_path / "door.bak"
    backup.write_text("The gate code is 1234.\n", encoding="utf-8")
    os.utime(backup, (note.stat().st_mtime - 86400,) * 2)
    async with _gateway(workspace) as (_store, sync, retriever):
        shutil.copy2(backup, note)  # keeps the backup's time, as `cp -p` does
        await sync.sync(reason="manual")
        assert await _found(retriever, "gate") == ["memory/door.md"]
        assert await _found(retriever, "4711") == []


async def test_watcher_sees_a_note_replaced_by_an_older_file(tmp_path) -> None:
    workspace = _workspace(tmp_path)
    note = workspace / "memory" / "door.md"
    async with _gateway(workspace) as (store, _sync, retriever):
        watcher = MemorySyncManager(
            store, workspace, workspace / "memory", poll_interval=0.01, debounce_seconds=0.0
        )
        await watcher.start()
        try:
            backup = tmp_path / "door.bak"
            backup.write_text("The gate code is 1234.\n", encoding="utf-8")
            os.utime(backup, (note.stat().st_mtime - 86400,) * 2)
            os.replace(backup, note)
            for _ in range(1000):
                if await _found(retriever, "gate"):
                    break
                await asyncio.sleep(0.01)
            assert await _found(retriever, "gate") == ["memory/door.md"]
        finally:
            await watcher.stop()
