"""A search finds a Chinese word that stands inside a longer one.

``jieba`` keeps a long dictionary word whole, and the keyword index matches
whole tokens: a note about ``北京大学`` was not found by ``北京``. Without
``jieba`` the same search worked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from agentos.memory import store as store_module
from agentos.memory.embedding import NullEmbeddingProvider
from agentos.memory.store import LongTermMemoryStore

_UNIVERSITY = "他在北京大学学习计算机科学。"
_AIRPORT = "会议在上海浦东国际机场举行"


@asynccontextmanager
async def _store(path: Path) -> AsyncIterator[LongTermMemoryStore]:
    store = LongTermMemoryStore(path, NullEmbeddingProvider())
    await store.initialize()
    try:
        yield store
    finally:
        await store.close()


async def _found(store: LongTermMemoryStore, query: str) -> list[str]:
    results, _mode = await store.search(query)
    return sorted(result.path for result in results)


async def _add_notes(store: LongTermMemoryStore) -> None:
    await store.index_file("memory/university.md", _UNIVERSITY)
    await store.index_file("memory/airport.md", _AIRPORT)
    await store.index_file("memory/tea.md", "Likes green tea, version 2.1.")


@pytest.mark.parametrize(
    ("query", "path"),
    [
        ("北京", "memory/university.md"),
        ("大学", "memory/university.md"),
        ("计算机", "memory/university.md"),
        ("机场", "memory/airport.md"),
        ("浦东", "memory/airport.md"),
        # The long words, and text that is not CJK, are found as before.
        ("北京大学", "memory/university.md"),
        ("上海浦东国际机场", "memory/airport.md"),
        ("green tea", "memory/tea.md"),
    ],
)
async def test_word_inside_a_longer_word_is_found(tmp_path, query: str, path: str) -> None:
    pytest.importorskip("jieba")
    async with _store(tmp_path / "memory.db") as store:
        await _add_notes(store)
        assert await _found(store, query) == [path]


async def test_index_made_by_an_older_version_is_split_again_once(tmp_path, monkeypatch) -> None:
    jieba = pytest.importorskip("jieba")
    path = tmp_path / "memory.db"
    async with _store(path) as store:
        await _add_notes(store)
        # As the older version left it: long words whole, and no mark.
        for stem, text in (("university", _UNIVERSITY), ("airport", _AIRPORT)):
            await store._db.execute(
                "UPDATE chunks_fts SET text = ? WHERE path = ?",
                (" ".join(jieba.cut(text)), f"memory/{stem}.md"),
            )
        await store._db.execute("DELETE FROM meta WHERE key = ?", ("memory_fts_segmentation_v1",))
        await store._db.commit()
        assert await _found(store, "北京") == []

    async with _store(path) as store:
        assert await _found(store, "北京") == ["memory/university.md"]
        assert await _found(store, "机场") == ["memory/airport.md"]
        assert await _found(store, "green tea") == ["memory/tea.md"]
        assert await store.chunk_count() == 3

    def _again(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("the index was split a second time")

    monkeypatch.setattr(store_module, "_segment_for_fts", _again)
    async with _store(path) as store:
        assert await store.chunk_count() == 3
