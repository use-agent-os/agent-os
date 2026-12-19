"""Has this session seen the file it is about to change, as it is now?

``edit_file`` and ``write_file`` act on what the model believes a file holds.
Two cheap ways for that belief to be wrong:

* the model never read the file -- it is editing from a search hit, a guess at
  a conventional layout, or a summary of an earlier conversation;
* the file changed after the model read it -- the user saved it in an editor, a
  formatter or another agent rewrote it -- so the edit lands on text the model
  has not seen, and an overwrite silently discards the newer content.

This module keeps, per session, the ``(mtime, size)`` each file had when the
session last read or wrote it, and answers whether a file is ``"unread"`` or
``"changed"`` since. It is memory only: after a restart a session re-reads a
file once, which is the safe direction to fail in.

A call with no session (a library caller, most unit tests) is never tracked and
never refused.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path
from typing import Literal

from agentos.tools.types import current_tool_context

# Far above any realistic number of live sessions or files touched in one.
_MAX_SESSIONS = 512
_MAX_PATHS_PER_SESSION = 4096

_Stamp = tuple[int, int]
_SessionKey = tuple[str, str]

_lock = threading.Lock()
_seen: OrderedDict[_SessionKey, OrderedDict[str, _Stamp]] = OrderedDict()

Staleness = Literal["unread", "changed"]


def _session() -> _SessionKey | None:
    ctx = current_tool_context.get()
    if ctx is None or not ctx.session_key:
        return None
    return (ctx.agent_id, ctx.session_key)


def _stamp(path: Path) -> _Stamp | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def record_file_seen(path: Path) -> None:
    """Note that the session has just read or written *path* as it is on disk."""
    session = _session()
    if session is None:
        return
    stamp = _stamp(path)
    if stamp is None:
        return
    key = str(path.resolve(strict=False))
    with _lock:
        files = _seen.get(session)
        if files is None:
            files = _seen[session] = OrderedDict()
            while len(_seen) > _MAX_SESSIONS:
                _seen.popitem(last=False)
        else:
            _seen.move_to_end(session)
        files[key] = stamp
        files.move_to_end(key)
        while len(files) > _MAX_PATHS_PER_SESSION:
            files.popitem(last=False)


def staleness(path: Path) -> Staleness | None:
    """``"unread"`` / ``"changed"`` when the session should read *path* first.

    ``None`` when the session's view is current, when there is no session to
    track, or when the file does not exist (nothing to be stale about).
    """
    session = _session()
    if session is None:
        return None
    current = _stamp(path)
    if current is None:
        return None
    key = str(path.resolve(strict=False))
    with _lock:
        files = _seen.get(session)
        recorded = files.get(key) if files is not None else None
    if recorded is None:
        return "unread"
    return None if recorded == current else "changed"


def reset_read_tracking() -> None:
    """Forget everything. For tests."""
    with _lock:
        _seen.clear()
