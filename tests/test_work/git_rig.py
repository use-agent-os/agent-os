"""Real git repositories on this machine for the change tests. Nothing leaves it."""

from __future__ import annotations

import base64
import http.server
import os
import re
import shutil
import subprocess
import sys
import threading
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


def nowhere(base: Path) -> Repository:
    """A repository that is not there, for a service no change is written with."""
    place = f"file://{base / 'no-remotes'}"
    return Repository(base / "no-repos", REPO, address=place, protocol="file")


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


def a_day_later(repository: Repository) -> None:
    """Every loose object is older than a day: git deletes none that is younger."""
    for path in (repository.git_dir / "objects").glob("??/*"):
        at = path.stat().st_mtime - 2 * 24 * 60 * 60
        os.chmod(path.parent, 0o755)
        os.utime(path, (at, at))


class GitServer:
    """Serves the repositories below *root* over HTTP, to one login only.

    Runs ``git http-backend``, on 127.0.0.1. Every request is noted with the
    login it carried.
    """

    def __init__(self, root: Path, *, login: str = "", moved_to: str = "") -> None:
        #: ``name:password`` or ``""``, and the path that was asked for.
        self.seen: list[tuple[str, str]] = []
        rig = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the name the server looks for
                self.answer()

            def do_POST(self) -> None:  # noqa: N802
                self.answer()

            def log_message(self, *_args: object) -> None:
                pass

            def reply(self, code: int, headers: Mapping[str, str], body: bytes = b"") -> None:
                self.send_response(code)
                for name, value in {**headers, "Content-Length": str(len(body))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                given = (self.headers.get("Authorization") or "").removeprefix("Basic ")
                said = base64.b64decode(given).decode()
                rig.seen.append((said, self.path))
                if moved_to:
                    return self.reply(301, {"Location": f"{moved_to}{self.path}"})
                if not login or said != login:
                    return self.reply(401, {"WWW-Authenticate": 'Basic realm="git"'})
                path, _, query = self.path.partition("?")
                done = subprocess.run(
                    ["git", "http-backend"],
                    input=body,
                    capture_output=True,
                    env={
                        "PATH": os.environ["PATH"],
                        "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CONFIG_GLOBAL": os.devnull,
                        "GIT_PROJECT_ROOT": str(root),
                        "GIT_HTTP_EXPORT_ALL": "1",
                        "REMOTE_USER": "agent",
                        "REQUEST_METHOD": self.command,
                        "PATH_INFO": path,
                        "QUERY_STRING": query,
                        "CONTENT_TYPE": self.headers.get("Content-Type") or "",
                        "CONTENT_LENGTH": str(len(body)),
                        "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding") or "",
                        "GIT_PROTOCOL": self.headers.get("Git-Protocol") or "",
                    },
                )
                head, _, content = done.stdout.partition(b"\r\n\r\n")
                headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
                code = int(headers.pop("Status", "200").split()[0])
                return self.reply(code, headers, content)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def logins(self) -> set[str]:
        return {login for login, _path in self.seen}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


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
