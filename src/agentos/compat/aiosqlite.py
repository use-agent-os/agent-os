"""Compatibility wrapper around aiosqlite for Python 3.13 runtime reliability.

On environments where ``aiosqlite.connect`` blocks at startup, this module
falls back to ``sqlite3`` executed in ``asyncio.to_thread`` while keeping the
async API shape used by project call sites.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterable
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol, cast

_timeout_raw = os.getenv("AGENTOS_AIOSQLITE_CONNECT_TIMEOUT_SEC", "1.0")
try:
    _AIOSQLITE_TIMEOUT_SECONDS = float(_timeout_raw)
except ValueError:
    _AIOSQLITE_TIMEOUT_SECONDS = 1.0
_FORCE_SQLITE3_FALLBACK = os.getenv("AGENTOS_FORCE_SQLITE3_BACKEND", "").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

_native_aiosqlite: Any | None = None
try:
    _native_aiosqlite = importlib.import_module("aiosqlite")
except Exception:
    _native_aiosqlite = None


Row = sqlite3.Row
OperationalError: type[BaseException] = sqlite3.OperationalError
ProgrammingError: type[BaseException] = sqlite3.ProgrammingError
IntegrityError: type[BaseException] = sqlite3.IntegrityError
DatabaseError: type[BaseException] = sqlite3.DatabaseError
Error: type[BaseException] = sqlite3.Error


class Cursor(AbstractAsyncContextManager["Cursor"], Protocol):
    @property
    def rowcount(self) -> int: ...

    @property
    def lastrowid(self) -> int | None: ...

    async def execute(self, sql: str, params: Iterable[Any] = ()) -> Cursor: ...

    async def executemany(
        self, sql: str, seq_of_params: Iterable[Iterable[Any]]
    ) -> Cursor: ...

    async def fetchone(self) -> Any: ...

    async def fetchall(self) -> list[Any]: ...

    async def fetchmany(self, size: int | None = None) -> list[Any]: ...

    async def close(self) -> None: ...

    def __aiter__(self) -> AsyncIterator[Any]: ...


class CursorContext(Awaitable[Cursor], AbstractAsyncContextManager[Cursor], Protocol):
    pass


class Connection(AbstractAsyncContextManager["Connection"], Protocol):
    @property
    def row_factory(self) -> Any: ...

    @row_factory.setter
    def row_factory(self, value: Any) -> None: ...

    @property
    def in_transaction(self) -> bool: ...

    def execute(self, sql: str, params: Iterable[Any] = ()) -> CursorContext: ...

    def executemany(
        self, sql: str, seq_of_params: Iterable[Iterable[Any]]
    ) -> CursorContext: ...

    async def execute_fetchall(
        self, sql: str, parameters: Iterable[Any] | None = None
    ) -> list[Any]: ...

    async def executescript(self, script: str) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def close(self) -> None: ...

    async def cursor(self) -> Cursor: ...

    def iterdump(self) -> AsyncIterator[str]: ...

    async def enable_load_extension(self, enabled: bool) -> None: ...

    async def load_extension(self, path: str) -> None: ...


_native_available = _native_aiosqlite is not None
_prefer_native: bool | None = None


async def _run_in_order[**P, R](
    lock: asyncio.Lock, call: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run *call* on a pool thread, one at a time and in the order asked for.

    A thread cannot be cancelled, so a cancelled caller leaves its call behind.
    The call keeps *lock* until it really ends: were the lock let go with the
    caller, the next call (the rollback of that very statement, say) could reach
    the connection first. The native backend's queue behaves the same way.
    """

    async def run() -> R:
        async with lock:
            return await asyncio.to_thread(call, *args, **kwargs)

    task = asyncio.ensure_future(run())
    try:
        # Unlike awaiting the task, this does not cancel it with the caller.
        await asyncio.wait({task})
    except asyncio.CancelledError:
        task.add_done_callback(_retrieve_error)
        raise
    return task.result()


def _retrieve_error(task: asyncio.Task[Any]) -> None:
    """Take the error of a call nobody waits for, so asyncio does not report it."""
    if not task.cancelled():
        task.exception()


class _AsyncCursor:
    def __init__(self, cursor: sqlite3.Cursor, lock: asyncio.Lock) -> None:
        self._cursor = cursor
        self._lock = lock

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def lastrowid(self) -> int | None:
        return self._cursor.lastrowid

    async def execute(self, sql: str, params: Iterable[Any] = ()) -> _AsyncCursor:
        self._cursor = await _run_in_order(self._lock, self._cursor.execute, sql, tuple(params))
        return self

    async def executemany(
        self, sql: str, seq_of_params: Iterable[Iterable[Any]]
    ) -> _AsyncCursor:
        self._cursor = await _run_in_order(
            self._lock,
            self._cursor.executemany,
            sql,
            cast(Any, seq_of_params),
        )
        return self

    async def fetchone(self) -> Any:
        return await _run_in_order(self._lock, self._cursor.fetchone)

    async def fetchall(self) -> list[Any]:
        return await _run_in_order(self._lock, self._cursor.fetchall)

    async def fetchmany(self, size: int | None = None) -> list[Any]:
        if size is None:
            return await _run_in_order(self._lock, self._cursor.fetchmany)
        return await _run_in_order(self._lock, self._cursor.fetchmany, size)

    async def close(self) -> None:
        await _run_in_order(self._lock, self._cursor.close)

    async def __aenter__(self) -> _AsyncCursor:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def __aiter__(self) -> _AsyncCursor:
        return self

    async def __anext__(self) -> Any:
        row = await self.fetchone()
        if row is None:
            raise StopAsyncIteration
        return row


class _CursorProxy:
    def __init__(self, cursor_awaitable: Awaitable[_AsyncCursor]) -> None:
        self._cursor_awaitable = cursor_awaitable
        self._cursor: _AsyncCursor | None = None

    def __await__(self) -> Generator[Any, None, _AsyncCursor]:
        return self._cursor_awaitable.__await__()

    async def __aenter__(self) -> _AsyncCursor:
        self._cursor = await self._cursor_awaitable
        return self._cursor

    async def __aexit__(self, *_: object) -> None:
        if self._cursor is not None:
            await self._cursor.close()


class _AsyncConnection:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._locked = asyncio.Lock()

    @property
    def row_factory(self) -> Any:
        return self._conn.row_factory

    @row_factory.setter
    def row_factory(self, value: Any) -> None:
        self._conn.row_factory = value

    @property
    def in_transaction(self) -> bool:
        return self._conn.in_transaction

    async def _execute(self, sql: str, params: Iterable[Any] = ()) -> _AsyncCursor:
        cursor = await _run_in_order(self._locked, self._conn.execute, sql, tuple(params))
        return _AsyncCursor(cursor, self._locked)

    def execute(self, sql: str, params: Iterable[Any] = ()) -> _CursorProxy:
        return _CursorProxy(self._execute(sql, params))

    async def _executemany(
        self, sql: str, seq_of_params: Iterable[Iterable[Any]]
    ) -> _AsyncCursor:
        cursor = await _run_in_order(
            self._locked,
            self._conn.executemany,
            sql,
            cast(Any, seq_of_params),
        )
        return _AsyncCursor(cursor, self._locked)

    def executemany(self, sql: str, seq_of_params: Iterable[Iterable[Any]]) -> _CursorProxy:
        return _CursorProxy(self._executemany(sql, seq_of_params))

    async def execute_fetchall(
        self, sql: str, parameters: Iterable[Any] | None = None
    ) -> list[Any]:
        # Mirror aiosqlite.Connection.execute_fetchall: run the query and
        # return every row, closing the cursor afterwards. The native backend
        # exposes this helper, so the sqlite3 fallback must too (the protocol
        # declares it) or callers that use it break on the fallback.
        async with self.execute(sql, tuple(parameters) if parameters is not None else ()) as cur:
            return await cur.fetchall()

    async def executescript(self, script: str) -> None:
        await _run_in_order(self._locked, self._conn.executescript, script)

    async def commit(self) -> None:
        await _run_in_order(self._locked, self._conn.commit)

    async def rollback(self) -> None:
        await _run_in_order(self._locked, self._conn.rollback)

    async def close(self) -> None:
        await _run_in_order(self._locked, self._conn.close)

    async def cursor(self) -> _AsyncCursor:
        cur = await _run_in_order(self._locked, self._conn.cursor)
        return _AsyncCursor(cur, self._locked)

    async def iterdump(self) -> AsyncIterator[str]:
        """The database as SQL text, line by line, as ``aiosqlite`` gives it."""
        lines = await _run_in_order(self._locked, lambda: list(self._conn.iterdump()))
        for line in lines:
            yield line

    async def enable_load_extension(self, enabled: bool) -> None:
        await _run_in_order(self._locked, self._conn.enable_load_extension, enabled)

    async def load_extension(self, path: str) -> None:
        await _run_in_order(self._locked, self._conn.load_extension, path)

    async def __aenter__(self) -> _AsyncConnection:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


async def _probe_native() -> bool:
    native = _native_aiosqlite
    if _FORCE_SQLITE3_FALLBACK or native is None:
        return False
    try:
        conn = await asyncio.wait_for(
            native.connect(":memory:"),
            timeout=_AIOSQLITE_TIMEOUT_SECONDS,
        )
        await conn.close()
        return True
    except Exception:
        return False


async def _get_backend_decision() -> bool:
    global _prefer_native
    if _FORCE_SQLITE3_FALLBACK or not _native_available:
        return False
    if _prefer_native is None:
        _prefer_native = await _probe_native()
    return bool(_prefer_native)


async def _connect_sqlite3(
    db_path: str,
    *,
    timeout: float = 5.0,
    check_same_thread: bool = False,
    detect_types: int = 0,
    isolation_level: str | None = "",
    factory: type[sqlite3.Connection] = sqlite3.Connection,
    uri: bool = False,
    cached_statements: int = 128,
    **kwargs: Any,
) -> _AsyncConnection:
    # Aiosqlite-only kwargs are intentionally ignored for compatibility.
    kwargs.pop("iter_chunk_size", None)
    kwargs.pop("loop", None)
    kwargs.pop("executor", None)
    if kwargs:
        # Keep this layer permissive: unsupported kwargs are ignored.
        kwargs.clear()
    def _open_sqlite3_connection() -> sqlite3.Connection:
        return sqlite3.connect(
            db_path,
            timeout=timeout,
            detect_types=detect_types,
            isolation_level=cast(Any, isolation_level),
            check_same_thread=check_same_thread,
            factory=factory,
            uri=uri,
            cached_statements=cached_statements,
        )

    conn = await asyncio.to_thread(_open_sqlite3_connection)
    conn.row_factory = sqlite3.Row
    return _AsyncConnection(conn)


class _ConnectProxy:
    """Awaitable + async-context-manager wrapper matching aiosqlite.connect."""

    def __init__(self, db_path: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        self._db_path = db_path
        self._args = args
        self._kwargs = kwargs
        self._conn: Connection | None = None

    def __await__(self) -> Generator[Any, None, Connection]:
        return _connect_impl(self._db_path, *self._args, **self._kwargs).__await__()

    async def __aenter__(self) -> Connection:
        self._conn = await _connect_impl(self._db_path, *self._args, **self._kwargs)
        return self._conn

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._conn is None:
            return
        await self._conn.close()


async def _connect_impl(db_path: str, *args: Any, **kwargs: Any) -> Connection:
    """Return an async sqlite connection, with fallback when aiosqlite is unreliable."""
    global _prefer_native  # noqa: PLW0603
    if args:
        raise TypeError("connect() only accepts keyword parameters in this compatibility layer")

    use_native = await _get_backend_decision()
    if use_native:
        native = _native_aiosqlite
        try:
            if native is None:
                raise RuntimeError("native aiosqlite is unavailable")
            return await asyncio.wait_for(
                native.connect(db_path, **kwargs),
                timeout=_AIOSQLITE_TIMEOUT_SECONDS,
            )
        except sqlite3.Error:
            # SQLite's own answer about this file (it cannot be opened, say):
            # it says nothing about aiosqlite, and the fallback would get it too.
            raise
        except Exception:
            _prefer_native = False
    return await _connect_sqlite3(db_path, **kwargs)


async def run_to_end(conn: Connection, sql: str, params: Iterable[Any] = ()) -> list[Any]:
    """Run one statement to its end, close its cursor, and return its rows.

    For a statement that answers with a row its caller has no use for, such
    as ``PRAGMA journal_mode=WAL``. SQLite counts that one as a write, and a
    write whose row was never read is still running: the next ``COMMIT`` on
    the connection is refused ("cannot commit transaction - SQL statements in
    progress"), and in autocommit mode later writes stay uncommitted behind
    it. It ends only when its cursor is closed or freed, and when a cursor
    nobody kept is freed is not ours to say: on the ``sqlite3`` fallback the
    pool thread that ran the statement still holds it until that thread next
    runs, which on a busy machine can be after the connection's first commit.
    """
    async with conn.execute(sql, params) as cursor:
        return list(await cursor.fetchall())


def connect(db_path: str, *args: Any, **kwargs: Any) -> _ConnectProxy:
    """Return an object usable as either ``await connect()`` or ``async with connect()``."""
    return _ConnectProxy(db_path, args, kwargs)
