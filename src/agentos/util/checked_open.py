"""Opening, writing or deleting the file whose resolved path was checked, and no other."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path

_FILE_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)
_WRITE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)
#: Enough to pass through a directory. ``O_RDONLY`` would also ask for the right
#: to list it, which a path needs of no directory on it (``/home`` with 0711).
_DIR_FLAGS = (
    getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY))
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)
_HAS_DIR_FD = {os.open, os.mkdir, os.unlink, os.rmdir} <= os.supports_dir_fd and hasattr(
    os, "O_NOFOLLOW"
)


class PathChangedError(OSError):
    """The path no longer leads to the file that was checked."""

    def __init__(self, path: Path) -> None:
        super().__init__(errno.ELOOP, "the path changed after it was checked", str(path))


def open_checked(path: Path) -> int:
    """A descriptor of the regular file at *path*, reached through no link.

    *path* is absolute and already resolved (``Path.resolve``), and the checks
    were made on it, so a link anywhere on it was put there since:
    :class:`PathChangedError`. Each directory is opened from the one before,
    so none can be swapped on the way. A directory at *path* fails as it does
    with ``open``.

    Without descriptor-relative opens (Windows) the file is opened by path and
    compared with what the path, still without a link, names afterwards. A
    directory swapped more than once within that moment is not caught.
    """
    fd = _open_by_walk(path) if _HAS_DIR_FD else _open_and_compare(path)
    try:
        mode = os.fstat(fd).st_mode
        if stat.S_ISDIR(mode):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
        if not stat.S_ISREG(mode):
            raise PathChangedError(path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def write_checked(path: Path, data: bytes, *, parents: bool = False, append: bool = False) -> None:
    """Make *data* the content of the file at *path*, reached through no link.

    The file is written in place, or created, as ``open(path, "wb")`` does, and
    *parents* also creates the directories that are missing. With *append* the
    data goes to the end of what is there, as with ``"ab"``. *path* and what is
    refused are as for :func:`open_checked`; nothing is written then. Where the
    file is opened by path (Windows), a directory swapped within that moment can
    be left with an empty file or directory, never with *data*.
    """
    try:
        if not _HAS_DIR_FD:
            _write_and_compare(path, data, parents, append)
            return
        with _parent_by_walk(path, create=parents) as directory:
            flags = _WRITE_FLAGS | (os.O_APPEND if append else os.O_TRUNC)
            with os.fdopen(os.open(path.name, flags, 0o666, dir_fd=directory), "wb") as handle:
                handle.write(data)
    except PathChangedError as exc:
        cause = exc.__cause__
        if isinstance(cause, NotADirectoryError) and os.path.realpath(path) == str(path):
            # No link: a file is where a directory should be.
            raise NotADirectoryError(cause.errno, cause.strerror, str(path)) from exc
        raise


def remove_checked(path: Path, *, directory: bool = False, link: bool = False) -> None:
    """Delete the file (or the empty *directory*) at *path*, reached through no link.

    As :func:`open_checked`, but on Windows the path is only compared before the
    delete, so a directory swapped right after that is not caught. With *link*
    the name itself was a link when it was checked: the link is deleted, never
    what it leads to.
    """
    remove = os.rmdir if directory else os.unlink
    if _HAS_DIR_FD:
        with _parent_by_walk(path) as parent:
            remove(path.name, dir_fd=parent)
        return
    _refuse_links(path, last=not link)
    remove(path)


def remove_tree_checked(path: Path) -> None:
    """Delete the directory at *path* and all in it, reached through no link.

    As :func:`remove_checked`. A link in the tree is deleted, not followed.
    """
    if _HAS_DIR_FD and shutil.rmtree.avoids_symlink_attacks:
        with _parent_by_walk(path) as parent:
            _remove_tree(path, dir_fd=parent)
        return
    _refuse_links(path)
    _remove_tree(path)


def _remove_tree(path: Path, dir_fd: int | None = None) -> None:
    try:
        shutil.rmtree(path if dir_fd is None else path.name, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno is None:  # how rmtree refuses a link
            raise PathChangedError(path) from exc
        raise


def _open_by_walk(path: Path) -> int:
    with _parent_by_walk(path) as directory:
        return os.open(path.name, _FILE_FLAGS, dir_fd=directory)


@contextlib.contextmanager
def _parent_by_walk(path: Path, *, create: bool = False) -> Iterator[int]:
    """A descriptor of the directory *path* is in; errors name *path*."""
    directory: int | None = None
    try:
        directory = os.open(path.anchor, _DIR_FLAGS)
        for part in path.parts[1:-1]:
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=directory)
            except FileNotFoundError:
                if not create:
                    raise
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=directory)
                child = os.open(part, _DIR_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    except OSError as exc:
        # What a link gives, by system and by place on the path.
        if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR):
            raise PathChangedError(path) from exc
        raise OSError(exc.errno, exc.strerror, str(path)) from exc
    finally:
        if directory is not None:
            os.close(directory)


def _open_and_compare(path: Path) -> int:
    fd = os.open(path, _FILE_FLAGS)
    try:
        again = os.open(path, _FILE_FLAGS)
        try:
            same = os.path.sameopenfile(fd, again)
        finally:
            os.close(again)
        if not same or os.path.realpath(path) != str(path):
            raise PathChangedError(path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _refuse_links(path: Path, *, last: bool = True) -> None:
    # A directory made since may be spelled in another case than *path*.
    parent = os.path.normcase(path.parent)
    if (last and path.is_symlink()) or os.path.normcase(os.path.realpath(path.parent)) != parent:
        raise PathChangedError(path)


def _write_and_compare(path: Path, data: bytes, parents: bool, append: bool) -> None:
    _refuse_links(path)
    if parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    # Not cut before it is known to be the right file.
    flags = _WRITE_FLAGS | (os.O_APPEND if append else 0)
    with os.fdopen(os.open(path, flags, 0o666), "wb") as handle:
        again = os.open(path, _WRITE_FLAGS, 0o666)
        try:
            same = os.path.sameopenfile(handle.fileno(), again)
        finally:
            os.close(again)
        if not same:
            raise PathChangedError(path)
        _refuse_links(path)
        if not append:
            handle.truncate(0)
        handle.write(data)
