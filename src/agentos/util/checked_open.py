"""Opening a file whose resolved path was checked, and no other file."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

_FILE_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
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
_HAS_DIR_FD = os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW")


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


def _open_by_walk(path: Path) -> int:
    directory: int | None = None
    try:
        directory = os.open(path.anchor, _DIR_FLAGS)
        for part in path.parts[1:-1]:
            child = os.open(part, _DIR_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
        return os.open(path.name, _FILE_FLAGS, dir_fd=directory)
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
