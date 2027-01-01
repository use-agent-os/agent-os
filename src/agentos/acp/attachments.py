"""Turn gateway attachments into the shapes an ACP prompt carries.

The gateway hands a turn its attachments as material refs (``kind:
attachment_ref``, the bytes on disk under the media root) or inline payloads
(``type`` is the MIME type, ``data`` base64). The ACP runtime builds prompt
blocks from a smaller vocabulary (:func:`agentos.acp.runtime._attachment_blocks`):

- ``{"type": "image", "data": <b64>, "mime_type": ...}`` -> an image block;
- ``{"type": "file", "path": ..., "name": ..., "mime_type": ...}`` -> a
  ``resource_link`` to a file the harness can read;
- ``{"type": "text", "text": ...}`` -> a text block.

Images every harness takes inline. Any other file is written out under
``<media_root>/acp-attachments/<session_id>/<sha256>/<name>`` -- its own name
and extension, so the harness's file tools know what it is (a material ref is
stored under its hash alone) -- and linked. The copies belong to the harness
session: whatever removes the session removes them with it
(:func:`remove_session_copies`); a reset does not, because the harness goes on
with a conversation that links to them. An item already in the ACP vocabulary passes
through. An image named only by ``path`` is never read here: the bytes a
harness gets inline are the ones checked and read when the item was made
(``acp_spawn._attachment_from_path``), so such an item goes as a file link the
harness opens with its own permissions.

A spawn does not queue those bytes: it writes them to a snapshot file under
the child session's own directory (:func:`write_snapshot`) and the queued item
names only that file (``_snapshot``), which is read back here from inside that
directory and nowhere else. A snapshot is read once: the turn that reads it
deletes it, and a queued turn that ends without reading it (cancelled,
refused) deletes it then (:func:`discard_snapshots`). The bytes all snapshots
waiting for their turn hold across the gateway are capped
(:data:`MAX_HELD_SNAPSHOT_BYTES`); the snapshots a previous gateway process
left behind are deleted at boot (:func:`sweep_spawn_snapshots`). Every file is opened through
:func:`read_regular_file`, and the conversion runs off the event loop.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import mimetypes
import os
import re
import shutil
import socket
import stat
import threading
import uuid
from pathlib import Path
from typing import Any

import structlog

from agentos.attachment_refs import (
    is_attachment_ref,
    transcript_material_path,
    truncate_filename,
)
from agentos.util.checked_open import open_checked

_log = structlog.get_logger("agentos.acp.attachments")

#: Image types the ACP image block is meant for (and every harness reads).
INLINE_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
#: An image bigger than this goes as a file link instead of inline base64.
MAX_INLINE_IMAGE_BYTES = 10 * 1024 * 1024
#: Directory under the media root that holds the named copies.
ACP_ATTACHMENT_DIR = "acp-attachments"
#: Most bytes one turn's attachments are read and copied for; past it an item
#: becomes a note (the gateway's per-message cap,
#: ``agentos.contracts.attachments.MAX_TOTAL_ATTACHMENT_BYTES``).
MAX_TURN_ATTACHMENT_BYTES = 60 * 1024 * 1024
#: Copies made without a session to charge them to.
_UNSCOPED_DIR = "_unscoped"
_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
#: Subdirectory of a session's copy directory that holds spawn snapshots.
_SNAPSHOT_DIR = "spawn"
#: Key of a queued item naming its snapshot file (only the gateway writes it:
#: ``validate_attachments`` drops ``_``-prefixed keys from client items).
SNAPSHOT_KEY = "_snapshot"
_SNAPSHOT_NAME = re.compile(r"^[0-9a-f]{32}$")
#: How much of a snapshot's name says whose it is (:func:`snapshot_owner`).
_OWNER_CHARS = 12
#: Most bytes the snapshots of spawns that have not run yet may hold on disk,
#: across the whole gateway (counted in memory). A spawn that would go past it
#: is refused; one that loses a race for the last room starts without the image.
MAX_HELD_SNAPSHOT_BYTES = 256 * 1024 * 1024
_ACP_KINDS = frozenset({"image", "text", "file", "resource_link", "link"})
_MAX_NAME = 120
_UNSAFE_NAME = re.compile(r"[^\w.\- ()\[\]+@,]")


def _mime_of(att: dict[str, Any]) -> str | None:
    for key in ("mime_type", "mimeType", "mime", "media_type", "type"):
        value = att.get(key)
        if isinstance(value, str) and "/" in value:
            return value.lower()
    return None


def _safe_name(name: Any, mime: str | None) -> str:
    raw = Path(str(name)).name if isinstance(name, str) and name.strip() else ""
    cleaned = _UNSAFE_NAME.sub("_", raw).strip(" .")
    if not cleaned:
        ext = (mimetypes.guess_extension(mime) if mime else None) or ""
        cleaned = f"attachment{ext}"
    return truncate_filename(cleaned, _MAX_NAME)


def read_regular_file(
    path: str | os.PathLike[str], limit: int, *, checked: bool = False
) -> bytes | None:
    """The bytes of the regular file at *path*, or ``None``.

    A link in the last place is not followed, and the open does not wait (a
    FIFO or device opens at once and is then refused, never read). The type
    and size are read from the open file before any byte is: anything but a
    regular file, or a file over *limit* (or one that grows past it), is never
    read in. *checked*: the path was resolved and checked, so a link anywhere
    on it is refused too (``util.checked_open``). Blocking file IO: call it off
    the event loop.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = open_checked(Path(path)) if checked else os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
    except OSError:
        os.close(fd)
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as handle:
        payload = handle.read(limit + 1)
    return payload if len(payload) <= limit else None


def session_copy_dir(media_root: Path, session_id: str | None) -> Path:
    """Where the named copies for the harness session *session_id* live."""
    scope = session_id if isinstance(session_id, str) else ""
    if not _SAFE_SESSION_ID.match(scope):
        scope = _UNSCOPED_DIR
    return Path(media_root) / ACP_ATTACHMENT_DIR / scope


def remove_session_copies(media_root: Path, session_id: str | None) -> None:
    """Delete the files kept for *session_id* (with its session).

    A snapshot a queued spawn still waits to read stays: the end of that spawn's
    turn deletes it (:func:`discard_snapshots`), and the last one takes the
    folder along. What cannot be deleted is logged and left. Blocking file IO:
    call it off the event loop.
    """
    if not isinstance(session_id, str) or not _SAFE_SESSION_ID.match(session_id):
        return
    folder = session_copy_dir(media_root, session_id)
    snapshots = folder / _SNAPSHOT_DIR
    if _held.any_in(snapshots):
        with contextlib.suppress(OSError):
            for entry in list(folder.iterdir()):
                if entry != snapshots:
                    shutil.rmtree(entry, ignore_errors=True)
        # Asked again: the last one may have ended while the rest was deleted.
        if _held.remove_after_last(snapshots):
            return
    _remove_copy_dir(folder)


def _remove_copy_dir(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    if os.path.lexists(folder):
        _log.warning("acp.attachments.copies_not_removed", session_id=folder.name)


def _delete_snapshot(path: Path) -> None:
    """Delete the snapshot at *path*, which is no longer held.

    With it goes the session's folder if the session was removed meanwhile.
    The folder of any other session stays: a turn may be writing to it.
    """
    with contextlib.suppress(OSError):
        path.unlink()
    if _held.was_last_of_removed(path.parent):
        _remove_copy_dir(path.parent.parent)


class SnapshotsFullError(Exception):
    """The snapshots waiting for their turn already hold :data:`MAX_HELD_SNAPSHOT_BYTES`."""


class _HeldSnapshots:
    """The snapshot files written and not yet read or discarded, and their bytes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: dict[str, tuple[Path, int]] = {}
        self._removed: set[Path] = set()  # snapshot folders whose session is gone
        self.bytes = 0

    def reserve(self, size: int) -> bool:
        with self._lock:
            if self.bytes + size > MAX_HELD_SNAPSHOT_BYTES:
                return False
            self.bytes += size
            return True

    def unreserve(self, size: int) -> None:
        with self._lock:
            self.bytes -= size

    def add(self, name: str, path: Path, size: int) -> None:
        with self._lock:
            self._files[name] = (path, size)

    def any_in(self, folder: Path) -> bool:
        with self._lock:
            return self._any_in(folder)

    def _any_in(self, folder: Path) -> bool:
        return any(path.parent == folder for path, _size in self._files.values())

    def remove_after_last(self, folder: Path) -> bool:
        """Note that *folder* goes with its last snapshot; False if it holds none."""
        with self._lock:
            if not self._any_in(folder):
                return False
            self._removed.add(folder)
            return True

    def was_last_of_removed(self, folder: Path) -> bool:
        """Whether *folder* is due to go now (:meth:`remove_after_last`); True only once."""
        with self._lock:
            if folder not in self._removed or self._any_in(folder):
                return False
            self._removed.remove(folder)
            return True

    def pop(self, name: str, path: Path | None = None) -> Path | None:
        """Forget *name* (only if it is the file at *path*, when given)."""
        with self._lock:
            held = self._files.get(name)
            if held is None or (path is not None and held[0] != path):
                return None
            del self._files[name]
            self.bytes -= held[1]
            return held[0]


_held = _HeldSnapshots()


def held_snapshot_bytes() -> int:
    """The bytes spawn snapshots hold on disk now, waiting for their turn."""
    return _held.bytes


def snapshot_room() -> int:
    """How many more bytes spawn snapshots may hold (:data:`MAX_HELD_SNAPSHOT_BYTES`)."""
    return max(0, MAX_HELD_SNAPSHOT_BYTES - _held.bytes)


def snapshot_owner(state_dir: Path) -> str:
    """What the names of this gateway's snapshots start with.

    Gateways can share a media root, and each deletes at boot only the snapshots
    of its own earlier process. *state_dir* is the folder one gateway at a time
    holds the lock of; the host tells apart two machines (or containers) that
    use the same path. A gateway whose folder or host was renamed no longer
    knows its old ones: they go with their session.
    """
    place = f"{socket.gethostname()}\0{os.path.normcase(os.path.realpath(state_dir))}"
    return hashlib.sha256(place.encode("utf-8", "surrogateescape")).hexdigest()[:_OWNER_CHARS]


def write_snapshot(
    media_root: Path, session_id: str | None, payload: bytes, *, owner: str = ""
) -> str:
    """Write *payload* under *session_id*'s copy directory; return its name.

    The name is the gateway's own (*owner*, then random hex), the file is created
    new and private (``0600``), and it goes with the session. Raises
    :class:`SnapshotsFullError`, writing nothing, when the snapshots not yet
    read would hold more than :data:`MAX_HELD_SNAPSHOT_BYTES`.
    """
    if not _held.reserve(len(payload)):
        raise SnapshotsFullError
    try:
        folder = session_copy_dir(media_root, session_id) / _SNAPSHOT_DIR
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = owner + uuid.uuid4().hex[len(owner) :]
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        path = folder / name
        fd = os.open(path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    except BaseException:
        _held.unreserve(len(payload))
        raise
    _held.add(name, path, len(payload))
    return name


def discard_snapshots(items: list[Any] | None) -> None:
    """Delete the snapshots *items* name that no turn has read yet.

    For a queued spawn that ends before its turn reads them (cancelled,
    refused, never queued). Only files :func:`write_snapshot` wrote and
    nothing has read are touched. Blocking file IO: call it off the event loop.
    """
    for att in items or []:
        name = att.get(SNAPSHOT_KEY) if isinstance(att, dict) else None
        path = _held.pop(name) if isinstance(name, str) else None
        if path is not None:
            _delete_snapshot(path)


def sweep_spawn_snapshots(media_root: Path, *, owner: str = "") -> int:
    """Delete the spawn snapshots an earlier gateway process left; return how many.

    No queued spawn outlives the process that queued it (turn recovery carries
    no attachments), so at boot every snapshot an earlier process left under
    ``acp-attachments/*/spawn/`` is a leftover of a crash that the in-memory
    cap no longer counts. Only names matching the snapshot pattern
    (:data:`_SNAPSHOT_NAME`, the random hex token :func:`write_snapshot`
    mints) are deleted: anything else in the folder is not the gateway's to
    remove and is left alone. Only real directories under *media_root* are
    walked and no link is followed (a link with a snapshot name is removed
    as itself). Two gateways sharing one explicit media root therefore
    clean each other's queued snapshots at boot; give each gateway its own
    media root. Blocking file IO: call it off the event loop, before any
    spawn can write.
    """
    root = Path(media_root) / ACP_ATTACHMENT_DIR
    if root.is_symlink() or not root.is_dir():
        return 0
    removed = 0
    for session_dir in _real_subdirs(root):
        folder = session_dir / _SNAPSHOT_DIR
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            with os.scandir(folder) as entries:
                leftovers = [
                    Path(e.path)
                    for e in entries
                    if _SNAPSHOT_NAME.match(e.name) and not e.is_dir(follow_symlinks=False)
                ]
        except OSError:
            continue
        for path in leftovers:
            if not path.name.startswith(owner):
                continue  # another gateway's (snapshot_owner): its spawn may be queued
            with contextlib.suppress(OSError):
                path.unlink()
                removed += 1
        with contextlib.suppress(OSError):
            folder.rmdir()
    return removed


def _real_subdirs(folder: Path) -> list[Path]:
    try:
        with os.scandir(folder) as entries:
            return [Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def names_snapshots(items: list[Any] | None) -> bool:
    """Whether any of *items* names a spawn snapshot."""
    return any(isinstance(att, dict) and SNAPSHOT_KEY in att for att in items or [])


def _snapshot_bytes(att: dict[str, Any], copy_dir: Path | None, limit: int) -> bytes | None:
    """The bytes of the spawn snapshot *att* names, read only from *copy_dir*."""
    name = att.get(SNAPSHOT_KEY)
    if copy_dir is None or not isinstance(name, str) or not _SNAPSHOT_NAME.match(name):
        return None
    folder = copy_dir / _SNAPSHOT_DIR
    path = folder / name
    if not path.resolve().is_relative_to(folder.resolve()):
        return None
    try:
        return read_regular_file(path, limit)
    finally:
        # Read once: the bytes now go to the harness (or a note does).
        _held.pop(name, path)
        _delete_snapshot(path)


def _named_copy(copy_dir: Path, payload: bytes, name: str) -> Path:
    sha = hashlib.sha256(payload).hexdigest()
    target = copy_dir / sha / name
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_bytes(payload)
        tmp.replace(target)
    return target


def _image(payload: bytes, mime: str, name: str) -> dict[str, Any]:
    return {
        "type": "image",
        "data": base64.b64encode(payload).decode("ascii"),
        "mime_type": mime,
        "name": name,
    }


def _from_bytes(
    payload: bytes, mime: str | None, name: str, copy_dir: Path | None
) -> dict[str, Any] | None:
    if mime in INLINE_IMAGE_TYPES and len(payload) <= MAX_INLINE_IMAGE_BYTES:
        return _image(payload, mime, name)
    if copy_dir is None:
        return None
    path = _named_copy(copy_dir, payload, name)
    return {"type": "file", "path": str(path), "name": name, "mime_type": mime}


def _material_bytes(att: dict[str, Any], media_root: Path | None, limit: int) -> bytes | None:
    path = att.get("_material_path")
    if not (isinstance(path, str) and path):
        scope = att.get("scope")
        sha = att.get("sha256") or att.get("material_id")
        if media_root is None or not isinstance(scope, str) or not isinstance(sha, str):
            return None
        try:
            path = str(transcript_material_path(media_root, scope, sha))
        except ValueError:
            return None
    return read_regular_file(path, limit)


def _unavailable(name: str) -> dict[str, Any]:
    return {"type": "text", "text": f"[attachment unavailable: {name}]"}


class _Budget:
    """What is left of one turn's :data:`MAX_TURN_ATTACHMENT_BYTES`.

    A file is read with what is left as its limit; inline data the turn
    already holds is checked against it here.
    """

    def __init__(self) -> None:
        self.left = MAX_TURN_ATTACHMENT_BYTES

    def take(self, size: int) -> bool:
        if size > self.left:
            return False
        self.left -= size
        return True


def _convert(
    att: dict[str, Any], media_root: Path | None, copy_dir: Path | None, budget: _Budget
) -> dict[str, Any] | None:
    mime = _mime_of(att)
    name = _safe_name(att.get("name") or att.get("filename"), mime)
    kind = str(att.get("type") or "").lower()

    if SNAPSHOT_KEY in att:
        payload = _snapshot_bytes(att, copy_dir, budget.left)
        if payload is None or not budget.take(len(payload)):
            _log.warning("acp.attachments.snapshot_missing", name=name)
            return _unavailable(name)
        return _from_bytes(payload, mime, name, copy_dir) or _unavailable(name)

    if is_attachment_ref(att):
        payload = _material_bytes(att, media_root, budget.left)
        if payload is None or not budget.take(len(payload)):
            _log.warning("acp.attachments.material_missing", name=name)
            return _unavailable(name)
        return _from_bytes(payload, mime, name, copy_dir) or _unavailable(name)

    if kind in _ACP_KINDS:
        if kind == "image" and not att.get("data") and att.get("path"):
            # Never read: nothing here re-checks a path, and the file may not be
            # the one checked when the item was made. The harness opens the link
            # with its own permissions, as it does any other file link.
            path = Path(str(att["path"])).expanduser()
            image_mime = mime or mimetypes.guess_type(path.name)[0]
            return {"type": "file", "path": str(path), "name": path.name, "mime_type": image_mime}
        if kind == "image" and isinstance(att.get("data"), str):
            if not budget.take(len(att["data"]) * 3 // 4):
                return _unavailable(name)
        return att

    data = att.get("data")
    if isinstance(data, (bytes, bytearray)):
        payload = bytes(data)
    elif isinstance(data, str) and data:
        try:
            payload = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            _log.warning("acp.attachments.bad_base64", name=name)
            return _unavailable(name)
    else:
        file_path = att.get("path")
        if isinstance(file_path, str) and file_path:
            return {"type": "file", "path": file_path, "name": name, "mime_type": mime}
        return None
    if not budget.take(len(payload)):
        return _unavailable(name)
    return _from_bytes(payload, mime, name, copy_dir) or _unavailable(name)


def acp_attachments(
    attachments: list[dict[str, Any]] | None,
    *,
    media_root: Path | None,
    session_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return *attachments* in the ACP runtime's vocabulary (see the module doc).

    Named copies go under the harness session *session_id*'s own directory
    (:func:`session_copy_dir`). An item that cannot be read, or that would take
    the turn past :data:`MAX_TURN_ATTACHMENT_BYTES`, becomes a short text note,
    so the harness learns a file was meant for it instead of the attachment
    vanishing. Blocking file IO: call it off the event loop.
    """
    copy_dir = session_copy_dir(media_root, session_id) if media_root is not None else None
    budget = _Budget()
    out: list[dict[str, Any]] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        try:
            converted = _convert(att, media_root, copy_dir, budget)
        except OSError:
            _log.warning("acp.attachments.write_failed", exc_info=True)
            converted = _unavailable(_safe_name(att.get("name"), _mime_of(att)))
        if converted is not None:
            out.append(converted)
    return out
