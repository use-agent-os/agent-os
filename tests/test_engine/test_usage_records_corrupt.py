"""A corrupt ``usage.db`` is moved aside once and a new history started (#4163)."""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import date, timezone
from pathlib import Path
from typing import Any

import pytest
import structlog

from agentos.engine import usage as usage_module
from agentos.engine.usage import (
    UsageTracker,
    _CorruptDbRecovery,
    _is_corrupt_db_error,
    _UsageRecordWriter,
)

SESSION = "agent:main:webchat:peer"
GARBAGE = b"this is not a sqlite file\x00\xff" * 64
MOVED = "usage_tracker.corrupt_db_moved_aside"
MOVE_FAILED = "usage_tracker.corrupt_db_move_failed"
INSERT_FAILED = "usage_tracker.insert_usage_record_failed"
UTC_ZONE = timezone.utc  # noqa: UP017 - a plain tzinfo, as the RPC handler passes
DAY = date(2026, 12, 1)


def _add(tracker: UsageTracker) -> None:
    tracker.add(
        SESSION,
        input_tokens=100,
        output_tokens=10,
        model_id="test-model",
        billed_cost=0.5,
        provider_id="test",
    )


def _count(db: Path) -> int:
    conn = sqlite3.connect(db)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM usage_records").fetchone()[0])
    finally:
        conn.close()


def _moved(tmp_path: Path) -> list[Path]:
    """The moved-aside main files (their ``-wal``/``-shm`` companions excluded)."""
    return sorted(
        p
        for p in tmp_path.iterdir()
        if p.name.startswith("usage.db.corrupt-") and not p.name.endswith(("-wal", "-shm"))
    )


def _events(captured: list[dict[str, Any]], event: str) -> list[dict[str, Any]]:
    return [entry for entry in captured if entry["event"] == event]


def _seed(db: Path, rows: int = 2000) -> UsageTracker:
    """A tracker over a history big enough to span many pages."""
    tracker = UsageTracker(db_path=str(db))
    conn = sqlite3.connect(db)
    with conn:
        conn.executemany(
            "INSERT INTO usage_records (session_key, agent_id, model, provider, created_at)"
            " VALUES (?, 'main', 'm', 'p', ?)",
            [("agent:main:webchat:" + "x" * 200, 1_000 + i) for i in range(rows)],
        )
    conn.close()
    return tracker


def _real_error(tmp_path: Path, kind: str) -> sqlite3.Error:
    """An error SQLite itself raises for ``kind``, with no waiting."""
    db = tmp_path / f"{kind}.db"
    conn = sqlite3.connect(db, timeout=0)
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    holder: sqlite3.Connection | None = None
    try:
        if kind == "locked":
            holder = sqlite3.connect(db, timeout=0)
            holder.execute("BEGIN EXCLUSIVE")
            conn.execute("INSERT INTO t VALUES (1)")
        elif kind == "readonly":
            conn.close()
            conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
            conn.execute("INSERT INTO t VALUES (1)")
        elif kind == "no_table":
            conn.execute("SELECT * FROM usage_records")
        elif kind == "cannot_open":
            target = tmp_path / "a-directory.db"
            target.mkdir()
            sqlite3.connect(target).close()
    except sqlite3.Error as exc:
        return exc
    finally:
        if holder is not None:
            holder.rollback()
            holder.close()
        conn.close()
    raise AssertionError(f"{kind} raised nothing")


def test_a_garbage_file_at_open_is_moved_aside_and_a_new_history_started(
    tmp_path: Path,
) -> None:
    db = tmp_path / "usage.db"
    db.write_bytes(GARBAGE)

    with structlog.testing.capture_logs() as captured:
        tracker = UsageTracker(db_path=str(db))
        _add(tracker)
        assert tracker.flush_records()
        _add(tracker)
        assert tracker.flush_records()
        daily = tracker.daily_usage(start=DAY, end=DAY, tz=UTC_ZONE)
    tracker.close()

    (moved,) = _moved(tmp_path)
    assert moved.read_bytes() == GARBAGE
    assert _count(db) == 2
    assert daily is not None and daily["recordedSince"] is not None
    warnings = [entry for entry in captured if entry["log_level"] == "warning"]
    assert [entry["event"] for entry in warnings] == [MOVED]
    assert warnings[0]["moved_to"] == str(moved)
    assert warnings[0]["path"] == str(db)


def test_corruption_first_hit_by_a_write_batch_is_recovered_once(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    db.write_bytes(GARBAGE)

    with structlog.testing.capture_logs() as captured:
        for _ in range(3):
            _add(tracker)
            assert tracker.flush_records()
    tracker.close()

    (moved,) = _moved(tmp_path)
    assert moved.read_bytes() == GARBAGE
    # The batch that met the corruption is written to the new file, not dropped.
    assert _count(db) == 3
    assert [entry["event"] for entry in captured] == [MOVED]


@pytest.mark.parametrize("reader", ["daily_usage", "recorded_since", "query_usage"])
def test_corruption_first_hit_by_a_read_answers_like_a_new_history(
    tmp_path: Path, reader: str
) -> None:
    db = tmp_path / "usage.db"
    tracker = _seed(db, rows=5)
    assert tracker.recorded_since() == 1_000
    db.write_bytes(GARBAGE)

    with structlog.testing.capture_logs() as captured:
        if reader == "daily_usage":
            daily = tracker.daily_usage(start=DAY, end=DAY, tz=UTC_ZONE)
            assert daily is not None
            assert daily["recordedSince"] is None
            assert daily["models"] == [] and daily["agents"] == []
            assert [d["modelCalls"] for d in daily["days"]] == [0]
        elif reader == "recorded_since":
            assert tracker.recorded_since() is None
        else:
            assert tracker.query_usage() == []
        # The other readers and a later write see the new file, with no second move.
        assert tracker.recorded_since() is None
        assert tracker.query_usage() == []
        _add(tracker)
        assert tracker.flush_records()
    tracker.close()

    (moved,) = _moved(tmp_path)
    assert moved.read_bytes() == GARBAGE
    assert _count(db) == 1
    assert [entry["event"] for entry in captured] == [MOVED]


def test_a_truncated_file_is_recovered_with_its_bytes_kept(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = _seed(db)
    tracker.close()
    whole = db.read_bytes()
    truncated = whole[: len(whole) // 2]
    db.write_bytes(truncated)

    with structlog.testing.capture_logs() as captured:
        reopened = UsageTracker(db_path=str(db))
        assert reopened.recorded_since() is None
    reopened.close()

    (moved,) = _moved(tmp_path)
    assert moved.read_bytes() == truncated
    assert [entry["event"] for entry in captured] == [MOVED]


def _not_a_database() -> sqlite3.DatabaseError:
    error = sqlite3.DatabaseError("file is not a database")
    error.sqlite_errorcode = sqlite3.SQLITE_NOTADB  # type: ignore[misc]
    return error


def test_the_wal_and_shm_files_are_moved_with_the_database(tmp_path: Path) -> None:
    # SQLite removes a stray journal itself when it can; these are the ones it
    # left, so no connection touches the file before the move here.
    db = tmp_path / "usage.db"
    db.write_bytes(GARBAGE)
    (tmp_path / "usage.db-wal").write_bytes(b"stale wal")
    (tmp_path / "usage.db-shm").write_bytes(b"stale shm")

    assert _CorruptDbRecovery(str(db)).recover(_not_a_database(), 0)

    (moved,) = _moved(tmp_path)
    assert moved.read_bytes() == GARBAGE
    assert Path(f"{moved}-wal").read_bytes() == b"stale wal"
    assert Path(f"{moved}-shm").read_bytes() == b"stale shm"
    assert not (tmp_path / "usage.db-wal").exists()
    assert not (tmp_path / "usage.db-shm").exists()
    # The new history is empty: it never replays the old journal.
    assert _count(db) == 0


def test_the_moved_file_is_not_a_state_database_to_the_upgrade_check(tmp_path: Path) -> None:
    from agentos.compat.upgrade_snapshot import _is_db

    db = tmp_path / "usage.db"
    db.write_bytes(GARBAGE)
    UsageTracker(db_path=str(db)).close()

    (moved,) = _moved(tmp_path)
    assert not _is_db(moved)


@pytest.mark.parametrize("kind", ["locked", "readonly", "no_table", "cannot_open"])
def test_only_a_corrupt_file_is_moved(tmp_path: Path, kind: str) -> None:
    error = _real_error(tmp_path, kind)
    assert not _is_corrupt_db_error(error)

    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    writer = tracker._records
    assert writer is not None
    writer._insert = lambda batch: error  # type: ignore[method-assign]

    with structlog.testing.capture_logs() as captured:
        _add(tracker)
        assert tracker.flush_records()
    tracker.close()

    assert _moved(tmp_path) == []
    assert db.exists()
    assert [entry["event"] for entry in captured] == [INSERT_FAILED]


def test_plain_python_errors_are_not_corruption() -> None:
    assert not _is_corrupt_db_error(OSError("disk full"))
    assert not _is_corrupt_db_error(PermissionError("denied"))
    assert not _is_corrupt_db_error(sqlite3.OperationalError("database is locked"))


def test_a_missing_file_is_not_treated_as_corrupt(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    db.unlink()

    with structlog.testing.capture_logs() as captured:
        with pytest.raises(sqlite3.OperationalError):
            tracker.recorded_since()
        _add(tracker)
        assert tracker.flush_records()
    tracker.close()

    assert _moved(tmp_path) == []
    assert _events(captured, MOVED) == []
    assert [entry["event"] for entry in captured] == [INSERT_FAILED]


def test_a_failed_move_degrades_without_looping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    db.write_bytes(GARBAGE)
    attempts: list[str] = []

    def refuse(source: Any, target: Any) -> None:
        attempts.append(str(source))
        raise PermissionError(13, "the file is in use")

    monkeypatch.setattr(usage_module.os, "rename", refuse)

    with structlog.testing.capture_logs() as captured:
        tracker = UsageTracker(db_path=str(db))
        for _ in range(6):
            _add(tracker)
            assert tracker.flush_records()
        with pytest.raises(sqlite3.DatabaseError):
            tracker.recorded_since()
        with pytest.raises(sqlite3.DatabaseError):
            tracker.daily_usage(start=DAY, end=DAY, tz=UTC_ZONE)
    tracker.close()

    # The file is left exactly where and as it was, and the moves stop.
    assert db.read_bytes() == GARBAGE
    assert _moved(tmp_path) == []
    assert 1 <= len(attempts) <= 3
    assert len(_events(captured, MOVE_FAILED)) == 1
    assert _events(captured, MOVED) == []
    # Today's behaviour: each batch still reports its dropped rows.
    assert len(_events(captured, INSERT_FAILED)) == 6


def test_a_sidecar_that_cannot_move_puts_the_database_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "usage.db"
    db.write_bytes(GARBAGE)
    (tmp_path / "usage.db-wal").write_bytes(b"stale wal")
    real_rename = os.rename

    def refuse_wal(source: Any, target: Any) -> None:
        if str(source).endswith("-wal"):
            raise PermissionError(13, "the file is in use")
        real_rename(source, target)

    monkeypatch.setattr(usage_module.os, "rename", refuse_wal)

    with structlog.testing.capture_logs() as captured:
        assert not _CorruptDbRecovery(str(db)).recover(_not_a_database(), 0)

    # A new database must never be started beside the old one's journal.
    assert db.read_bytes() == GARBAGE
    assert (tmp_path / "usage.db-wal").read_bytes() == b"stale wal"
    assert _moved(tmp_path) == []
    assert [entry["event"] for entry in captured] == [MOVE_FAILED]


def test_two_threads_meeting_the_corruption_move_the_file_once(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))
    db.write_bytes(GARBAGE)
    recovery = tracker._records_recovery
    assert recovery is not None
    generation = recovery.generation
    error = _not_a_database()
    barrier = threading.Barrier(4)
    answers: list[bool] = []

    def meet() -> None:
        barrier.wait(10)
        answers.append(recovery.recover(error, generation))

    with structlog.testing.capture_logs() as captured:
        threads = [threading.Thread(target=meet) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    tracker.close()

    # Everyone is told to retry on the new file; only one of them moved it.
    assert answers == [True] * 4
    (moved,) = _moved(tmp_path)
    assert moved.read_bytes() == GARBAGE
    assert len(_events(captured, MOVED)) == 1
    assert _count(db) == 0


def test_a_file_that_keeps_going_bad_is_not_moved_forever(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    tracker = UsageTracker(db_path=str(db))

    with structlog.testing.capture_logs() as captured:
        for _ in range(6):
            db.write_bytes(GARBAGE)
            _add(tracker)
            assert tracker.flush_records()
    tracker.close()

    moved = _moved(tmp_path)
    assert len(moved) == 3
    assert all(path.read_bytes() == GARBAGE for path in moved)
    assert len(_events(captured, MOVED)) == 3
    assert len(_events(captured, INSERT_FAILED)) == 3


def test_a_writer_on_its_own_recovers_too(tmp_path: Path) -> None:
    db = tmp_path / "usage.db"
    UsageTracker(db_path=str(db)).close()
    db.write_bytes(GARBAGE)
    writer = _UsageRecordWriter(str(db))

    with structlog.testing.capture_logs() as captured:
        writer.submit((SESSION, "main", "webchat", None, None, "m", "p", 1, 1, 0, 0, 0.0, 0.0, 1))
        assert writer.flush()
    writer.close()

    assert len(_moved(tmp_path)) == 1
    assert _count(db) == 1
    assert [entry["event"] for entry in captured] == [MOVED]
