"""Which paths a code search leaves out.

``grep_search`` and ``glob_search`` used to visit every file under the search
base. In a real checkout most of those files are not the project: ``.git``
objects, ``node_modules``, virtualenvs, caches, build output, other worktrees.
Walking them made one search take minutes, and their hits (a vendored copy, a
stale worktree's copy of the same file) are the ones a model then edits by
mistake.

Two layers decide what is skipped:

* ``ALWAYS_SKIPPED_DIRS`` -- version-control stores and tool caches that never
  hold the project's own source, ignored whether or not a ``.gitignore`` says
  so.
* ``.gitignore`` files, from the repository root down to the directory being
  visited, with git's last-match-wins and negation rules.

A search whose base is itself inside a skipped directory was aimed there on
purpose, so only the rules at or below that base apply to it.

The ``.gitignore`` support is a best-effort reading of the documented pattern
language, not a reimplementation of git: ``core.excludesFile``,
``.git/info/exclude`` and re-including a file under an excluded directory are
not handled. It only ever decides what a *search* skips; it is not an access
control.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

ALWAYS_SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
    }
)

_GITIGNORE = ".gitignore"
# A .gitignore larger than this is not something to parse on every search.
_MAX_GITIGNORE_BYTES = 256 * 1024


@dataclass(frozen=True)
class _Rule:
    regex: re.Pattern[str]
    negated: bool
    dir_only: bool
    # Directory holding the .gitignore, relative to the root, "" for the root
    # itself. Stored with a trailing "/" when non-empty.
    prefix: str


def _translate(pattern: str) -> str:
    """Regex source matching *pattern* against a path relative to its .gitignore."""
    anchored = "/" in pattern
    pattern = pattern.lstrip("/")
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if pattern.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern.startswith("**", i):
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = pattern.find("]", i + 2)
            if end == -1:
                out.append(re.escape(ch))
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end
        elif ch == "\\" and i + 1 < n:
            i += 1
            out.append(re.escape(pattern[i]))
        else:
            out.append(re.escape(ch))
        i += 1
    body = "".join(out)
    return body if anchored else "(?:.*/)?" + body


def _parse_gitignore(text: str, prefix: str) -> list[_Rule]:
    rules: list[_Rule] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        if negated:
            line = line[1:]
        elif line.startswith("\\#") or line.startswith("\\!"):
            line = line[1:]
        dir_only = line.endswith("/")
        line = line.rstrip("/")
        if not line:
            continue
        try:
            regex = re.compile(_translate(line))
        except re.error:
            continue
        rules.append(_Rule(regex=regex, negated=negated, dir_only=dir_only, prefix=prefix))
    return rules


def _inside(path: Path, roots: tuple[Path, ...]) -> bool:
    """Whether *path* is in one of *roots*; with none, everything is."""
    return not roots or any(path.is_relative_to(root) for root in roots)


def _repo_root(start: Path, roots: tuple[Path, ...]) -> Path | None:
    for candidate in (start, *start.parents):
        if not _inside(candidate, roots):
            return None
        if (candidate / ".git").exists():
            return candidate
    return None


class IgnoreRules:
    """The skip decision for paths under one search base.

    With *roots*, no ``.gitignore`` from outside them is read, neither one in a
    folder above nor one a link leads to: what a search skips would show what
    the lines of that file are.
    """

    def __init__(self, base: Path, roots: tuple[Path, ...] = ()) -> None:
        self.base = base
        self.roots = roots
        self.root = base
        self._rules: list[_Rule] = []
        self._loaded: set[Path] = set()
        self._dir_cache: dict[Path, bool] = {}
        # Entries a walk left out, so a caller reporting "no matches" can say
        # that something was not searched.
        self.skipped = 0

        repo = _repo_root(base, roots)
        if repo is not None and repo != base:
            # Ancestor rules apply -- unless they would skip the base itself,
            # in which case the caller asked for that directory by name.
            self.root = repo
            chain = [repo, *reversed([p for p in base.parents if repo in p.parents]), base]
            for directory in chain:
                self.load(directory)
            if self._base_is_skipped():
                self.root = base
                self._rules = []
                self._loaded = set()
                self._dir_cache = {}
        self.load(base)

    def _base_is_skipped(self) -> bool:
        try:
            parts = self.base.relative_to(self.root).parts
        except ValueError:
            return False
        if any(part in ALWAYS_SKIPPED_DIRS for part in parts):
            return True
        current = self.root
        for part in parts:
            current = current / part
            if self._matches(current, is_dir=True):
                return True
        return False

    def load(self, directory: Path) -> None:
        """Read *directory*'s ``.gitignore``, once."""
        if directory in self._loaded:
            return
        self._loaded.add(directory)
        ignore_file = directory / _GITIGNORE
        if not _inside(Path(os.path.realpath(ignore_file)), self.roots):
            return
        try:
            if ignore_file.stat().st_size > _MAX_GITIGNORE_BYTES:
                return
            text = ignore_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        try:
            rel = directory.relative_to(self.root).as_posix()
        except ValueError:
            return
        prefix = "" if rel == "." else rel + "/"
        self._rules.extend(_parse_gitignore(text, prefix))

    def _matches(self, path: Path, *, is_dir: bool) -> bool:
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return False
        ignored = False
        for rule in self._rules:
            if rule.dir_only and not is_dir:
                continue
            if not rel.startswith(rule.prefix):
                continue
            if rule.regex.fullmatch(rel[len(rule.prefix) :]):
                ignored = not rule.negated
        return ignored

    def skips(self, path: Path, *, is_dir: bool) -> bool:
        """True when a walk that has reached *path*'s parent should skip *path*."""
        if is_dir and path.name in ALWAYS_SKIPPED_DIRS:
            return True
        return self._matches(path, is_dir=is_dir)

    def skips_anywhere(self, path: Path, *, is_dir: bool) -> bool:
        """True when *path* or one of its directories below the base is skipped.

        For callers that did not walk down to *path* themselves (a glob), so
        nothing has pruned its ancestors yet.
        """
        try:
            parents = path.relative_to(self.base).parts[:-1]
        except ValueError:
            return False
        current = self.base
        for part in parents:
            current = current / part
            cached = self._dir_cache.get(current)
            if cached is None:
                self.load(current.parent)
                cached = self.skips(current, is_dir=True)
                self._dir_cache[current] = cached
            if cached:
                return True
        self.load(path.parent)
        return self.skips(path, is_dir=is_dir)


def walk(
    base: Path,
    rules: IgnoreRules | None = None,
    *,
    leads_out: Callable[[Path], bool] = lambda path: False,
) -> Iterator[tuple[Path, bool]]:
    """Yield ``(path, is_dir)`` for every entry under *base*, in sorted order.

    With *rules*, skipped directories are pruned -- never entered -- and each
    skipped entry is counted on ``rules.skipped``; without, everything is
    visited. Directory symlinks are yielded but not followed. A link
    *leads_out* answers for is a file here whatever it leads to, so that where
    it stands among the others says nothing about its target.
    """
    for dirpath, dirnames, filenames in os.walk(base):
        directory = Path(dirpath)
        away = [name for name in dirnames if leads_out(directory / name)]
        if away:
            dirnames[:] = [name for name in dirnames if name not in away]
            filenames += away
        if rules is not None:
            rules.load(directory)
        kept: list[str] = []
        for name in sorted(dirnames):
            child = directory / name
            if rules is not None and rules.skips(child, is_dir=True):
                rules.skipped += 1
                continue
            yield child, True
            if not child.is_symlink():
                kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            child = directory / name
            if rules is not None and rules.skips(child, is_dir=False):
                rules.skipped += 1
                continue
            yield child, False
