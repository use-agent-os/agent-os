"""What ``grep_search`` and ``glob_search`` do on disk, in a process of their own.

``agentos.tools.search_process`` runs this file as a script: one request on
standard input, then results as JSON lines on standard output.

A regular expression holds the interpreter until it has an answer, and the
wrong one takes longer than anybody waits. The patterns are not ours: the model
writes one, and the ``.gitignore`` files of whatever is searched bring more. In
the gateway one such pattern stopped every session; here it stops a search. A
line break goes out every few moments, from a thread that needs the interpreter
to send it, so silence means exactly that, and the gateway ends this process.

Only the standard library and two modules loaded by path: importing
``agentos.tools`` registers every tool and takes thirty times as long as this
process needs to start.
"""

from __future__ import annotations

import faulthandler
import fnmatch
import importlib.util
import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path, PurePath
from types import ModuleType
from typing import Any

#: Longest line of a match, and of its context, that is reported.
GREP_SEARCH_MAX_LINE_CHARS = 400
#: Paths reported at a time by a glob.
_BATCH = 200
#: A file whose name goes out before it is searched, should the search end in it:
#: a line of such a file can be too long even for an ordinary pattern.
_LARGE_FILE_BYTES = 64 * 1024

Send = Callable[[dict[str, Any]], None]


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _inside(path: Path, roots: tuple[Path, ...]) -> bool:
    # Not Path.resolve, which raises for a link to itself before Python 3.13.
    target = Path(os.path.realpath(path))
    return any(target.is_relative_to(root) for root in roots)


def _leads_out(path: Path, roots: tuple[Path, ...]) -> bool:
    """Whether *path* is a link to somewhere outside *roots* (none: no limit)."""
    return bool(roots) and (path.is_symlink() or path.is_junction()) and not _inside(path, roots)


# ── glob ────────────────────────────────────────────────────────────────────


def _confined_glob(folder: Path, parts: tuple[str, ...], roots: tuple[Path, ...]) -> Iterator[Path]:
    """``folder.glob(pattern)`` that goes through nothing outside *roots*.

    A link that leads out is found under its own name and never followed. What
    is found depends only on what is in the workspace: not on whether the
    link's target exists, or is a folder.
    """
    head, *rest = parts
    if head == "**":
        if not rest:
            yield folder
        for where, folders, files in os.walk(folder):
            if rest:
                yield from _confined_glob(Path(where), tuple(rest), roots)
            else:
                yield from (Path(where, name) for name in (*folders, *files))
        return
    if head == ".." or not any(char in head for char in "*?["):
        found = [folder / head]
    else:
        try:
            names = os.listdir(folder)
        except OSError:
            return
        found = [folder / name for name in names if fnmatch.fnmatch(name, head)]
    for path in found:
        if not rest:
            if os.path.lexists(path):
                yield path
        elif (head != ".." or _inside(path, roots)) and not _leads_out(path, roots):
            if path.is_dir():
                yield from _confined_glob(path, tuple(rest), roots)


def glob(request: dict[str, Any], send: Send, ignore: ModuleType) -> None:
    pattern = str(request["pattern"])
    if request["roots"] and os.name == "nt" and ":" in pattern:
        # No name on Windows has a colon. Joined to a path ``D:`` is another
        # drive, and ``D:..`` is the folder above without being called so.
        send({"error": f"Invalid glob pattern: {pattern!r} names a drive. Give a folder as path."})
        return
    base = Path(request["base"])
    roots = tuple(Path(root) for root in request["roots"])
    rules = ignore.IgnoreRules(base, roots) if request["filtered"] else None
    parts = PurePath(pattern).parts
    if not parts:  # Python says the same, from 3.13 on
        send({"error": f"Invalid glob pattern: Unacceptable pattern: {pattern!r}"})
        return
    if roots:
        found = set(_confined_glob(base, parts, roots))
        if pattern.endswith(("/", os.sep)):
            found = {path for path in found if not _leads_out(path, roots) and path.is_dir()}
    else:
        try:
            found = set(base.glob(pattern))
        except (NotImplementedError, ValueError) as exc:
            send({"error": f"Invalid glob pattern: {exc}"})
            return
    skipped = 0
    batch: list[list[Any]] = []
    for path in sorted(found, key=str):
        blocked = _leads_out(path, roots)
        if rules is not None and rules.skips_anywhere(path, is_dir=not blocked and path.is_dir()):
            skipped += 1
            continue
        batch.append([str(path), blocked])
        if len(batch) >= _BATCH:
            send({"paths": batch})
            batch = []
    send({"paths": batch, "skipped": skipped, "done": True})


# ── grep ────────────────────────────────────────────────────────────────────


def _include_matches(fp: Path, base: Path, include: str) -> bool:
    """Return True when ``include`` names ``fp`` by filename or by relative path.

    A bare glob (``*.py``, ``test_*.py``) describes the filename, so it is
    matched against ``fp.name`` at any depth exactly as before. A glob that
    carries a directory (``tests/*.py``) can only be matched against the path
    relative to the search base -- matched against the filename alone it never
    fires, and the tool answers "no matches" for code that exists.

    Matching is ``fnmatch``, so ``*`` also spans ``/``; ``**/`` additionally
    matches zero directories (``src/**/*.py`` includes ``src/a.py``), which
    ``fnmatch`` alone would not give it.
    """
    if fnmatch.fnmatch(fp.name, include):
        return True
    try:
        relative = fp.relative_to(base).as_posix()
    except ValueError:  # rglob yields base-prefixed paths; defensive only
        return False
    if fnmatch.fnmatch(relative, include):
        return True
    return "**/" in include and fnmatch.fnmatch(relative, include.replace("**/", ""))


def _clip_grep_line(line: str) -> str:
    text = line.rstrip()
    if len(text) > GREP_SEARCH_MAX_LINE_CHARS:
        return text[:GREP_SEARCH_MAX_LINE_CHARS] + f"… [line cut: {len(text)} chars]"
    return text


def grep(request: dict[str, Any], send: Send, ignore: ModuleType, lines_module: ModuleType) -> None:
    try:
        regex = re.compile(request["pattern"], re.IGNORECASE if request["ignore_case"] else 0)
    except re.error as exc:
        send({"error": f"Invalid regex pattern: {exc}"})
        return
    base = Path(request["base"])
    include = request["include"]
    roots = tuple(Path(root) for root in request["roots"])
    binary = frozenset(request["binary_suffixes"])
    wanted, around = int(request["wanted"]), int(request["around"])

    def search_file(fp: Path) -> None:
        try:
            if fp.suffix.lower() in binary:
                return
            with fp.open("rb") as raw:
                if b"\x00" in raw.read(8192):
                    return
            # newline="" because the default translates a lone CR into
            # a newline before anything counts lines, and split_lines
            # because str.splitlines() also breaks on form feed, NEL
            # and the rest. Either one numbers a hit differently from
            # read_file, which reads the bytes and breaks on newlines
            # -- and the model edits the file by the number this tool
            # reports.
            with fp.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                text = handle.read()
        except (PermissionError, OSError):
            return
        lines = lines_module.split_lines(text)
        large = len(text) >= _LARGE_FILE_BYTES
        if large:
            send({"large_file": str(fp)})
        hits = [index for index, line in enumerate(lines) if regex.search(line)]
        if large:
            send({"large_file": ""})
        if not hits:
            return
        # One hit past what is wanted says there are more.
        kept = hits[: wanted + 1]
        shown: dict[int, str] = {}
        if request["content"]:
            following = 0
            for hit in kept:
                window = range(max(hit - around, following), min(hit + around + 1, len(lines)))
                shown.update((index, _clip_grep_line(lines[index])) for index in window)
                following = max(following, window.stop)
        send({"file": str(fp), "count": len(hits), "hits": kept, "lines": list(shown.items())})

    skipped = 0
    if base.is_file():
        search_file(base)
    else:
        rules = None if request["include_ignored"] else ignore.IgnoreRules(base, roots)
        for fp, is_dir in ignore.walk(base, rules, leads_out=lambda path: _leads_out(path, roots)):
            if _leads_out(fp, roots):
                send({"blocked": str(fp)})
                continue
            if is_dir or not fp.is_file():
                continue
            if include and not _include_matches(fp, base, include):
                continue
            search_file(fp)
        if rules is not None:
            skipped = rules.skipped
    send({"skipped": skipped, "done": True})


# ── the process ─────────────────────────────────────────────────────────────


def main() -> None:
    request = json.loads(sys.stdin.buffer.readline())
    out = sys.stdout.buffer
    writing = threading.Lock()

    def send(message: dict[str, Any]) -> None:
        # ASCII, so that a file name that is not valid text survives the trip.
        line = json.dumps(message).encode("ascii") + b"\n"
        with writing:
            out.write(line)
            out.flush()

    def beat() -> None:
        while True:
            # Should the gateway be gone, this ends a process nobody ends. It
            # does not wait for the interpreter, which a pattern may hold.
            faulthandler.dump_traceback_later(request["beat"] * 30, exit=True)
            with writing:
                out.write(b"\n")
                out.flush()
            time.sleep(request["beat"])

    threading.Thread(target=beat, daemon=True).start()
    here = Path(__file__).resolve().parent
    ignore = _load("agentos_search_ignore", here / "search_ignore.py")
    try:
        if request["tool"] == "glob":
            glob(request, send, ignore)
        else:
            grep(request, send, ignore, _load("agentos_lines", here.parent / "lines.py"))
    except BrokenPipeError:
        pass  # the gateway has what it asked for
    # The other thread may be in the middle of a line break nobody reads.
    os._exit(0)


if __name__ == "__main__":
    main()
