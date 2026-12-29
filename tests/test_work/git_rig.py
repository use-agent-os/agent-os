"""Real git repositories on this machine for the change tests. Nothing leaves it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from agentos.work.repository import Author, Repository, Snapshot, work_ref

NEEDS_GIT = pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("git") is None,
    reason="changes are written on Linux only, with git installed",
)

REPO = "acme/site"
FORK = "helper-bot/site"
AUTHOR = Author("helper-bot", "900+helper-bot@users.noreply.github.invalid")
AT = 1_800_000_000


def git(*args: str, cwd: Path, env: Mapping[str, str] | None = None, data: bytes = b"") -> bytes:
    """Plain git, as somebody at a terminal runs it, without this machine's settings."""
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    clean |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    for who in ("AUTHOR", "COMMITTER"):
        clean |= {f"GIT_{who}_NAME": "Alice", f"GIT_{who}_EMAIL": "alice@example.invalid"}
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=clean | dict(env or {}), input=data, capture_output=True
    )
    assert done.returncode == 0, (args, done.stderr.decode("utf-8", "replace"))
    return done.stdout


def plant(path: Path, marker: Path) -> str:
    """An executable at *path* that leaves *marker* when it runs. Its input passes through."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho ran >> '{marker}'\nexec cat\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def tree_bytes(folder: Path) -> dict[bytes, tuple[str, bytes]]:
    """Every file below *folder*: its kind (``x`` executable, ``l`` link) and its content."""
    found: dict[bytes, tuple[str, bytes]] = {}
    root = os.fsencode(folder)
    for base, folders, names in os.walk(root):
        for name in (*folders, *names):
            path = os.path.join(base, name)
            relative = os.path.relpath(path, root)
            if os.path.islink(path):
                found[relative] = ("l", os.readlink(path))
            elif os.path.isfile(path):
                with open(path, "rb") as file:
                    kind = "x" if os.stat(path).st_mode & 0o100 else "-"
                    found[relative] = (kind, file.read())
    return found


def read_back(text: str) -> bytes:
    """The bytes a shown patch or name stands for."""
    parts = re.split("⟦([0-9A-F]{2})⟧", text)
    return b"".join(
        bytes([int(part, 16)]) if index % 2 else part.encode() for index, part in enumerate(parts)
    )


class Place:
    """An upstream repository, an empty fork, and the gateway's side of both."""

    def __init__(self, base: Path, *, new: bool = True) -> None:
        """Not *new*: the one another process made at *base*."""
        self.base = base
        self.marker = base / "marker"
        self.remotes = base / "remotes"
        self.root = base / "state" / "work" / "repos"
        self.trees = base / "state" / "work" / "trees"
        self.seed = base / "seed"
        if not new:
            return
        self.seed.mkdir(parents=True)
        git("init", "--quiet", "--initial-branch=main", cwd=self.seed)
        for name in (REPO, FORK):
            bare = self.remotes / f"{name}.git"
            bare.mkdir(parents=True)
            git("init", "--quiet", "--bare", "--initial-branch=main", cwd=bare)

    @property
    def upstream(self) -> Path:
        return self.remotes / f"{REPO}.git"

    @property
    def fork(self) -> Path:
        return self.remotes / f"{FORK}.git"

    def repository(self, **how: object) -> Repository:
        settings: dict[str, object] = {"address": f"file://{self.remotes}", "protocol": "file"}
        return Repository(self.root, REPO, **(settings | how))  # type: ignore[arg-type]

    def commit(self, files: Mapping[str, bytes | str], message: str = "seed") -> str:
        """Write *files* in the seed checkout, commit and publish them as upstream ``main``."""
        for name, content in files.items():
            path = self.seed / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode() if isinstance(content, str) else content)
        return self.publish(message)

    def publish(self, message: str = "seed") -> str:
        """Commit whatever is in the seed checkout and make it upstream ``main``."""
        git("-c", "core.autocrlf=false", "add", "--all", "--force", cwd=self.seed)
        git("commit", "--quiet", "--allow-empty", "-m", message, cwd=self.seed)
        git("push", "--quiet", str(self.upstream), "HEAD:refs/heads/main", cwd=self.seed)
        return git("rev-parse", "HEAD", cwd=self.seed).decode().strip()

    async def start(self, repository: Repository, name: str = "t1-1") -> tuple[str, Path]:
        """Fetch ``main`` and write it out for a run."""
        base = await repository.fetch("main")
        folder = self.trees / name
        await repository.export(base, folder)
        return base, folder

    async def snap(self, repository: Repository, folder: Path, parent: str, **how: object):
        settings: dict[str, object] = {
            "parent": parent,
            "ref": work_ref("t1", 1),
            "author": AUTHOR,
            "at": AT,
            "message": "Change the site\n",
            "max_diff_bytes": 256 * 1024,
        }
        snapshot = await repository.snapshot(folder, **(settings | how))  # type: ignore[arg-type]
        assert isinstance(snapshot, Snapshot)
        return snapshot

    def ran(self) -> bool:
        """Whether any planted program was started."""
        return self.marker.exists()
