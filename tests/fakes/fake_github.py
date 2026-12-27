"""A tiny GitHub: accounts, threads and comments, answering the calls ``gh`` is given.

Tests call :meth:`FakeGitHub.run` as the client's process runner. Run as a
program (``fake_github.py <gh arguments>``) it is a ``gh`` that keeps its
threads in the JSON file named by ``FAKE_GITHUB_STATE``. It reaches no network.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeGitHub:
    def __init__(self, repo: str = "acme/site", state: dict[str, Any] | None = None) -> None:
        self.state: dict[str, Any] = state or {
            "repo": repo,
            "signed_in": 900,
            "users": {
                "900": {"login": "helper-bot", "type": "User"},
                "1": {"login": "alice", "type": "User"},
                "2": {"login": "mallory", "type": "User"},
                "3": {"login": "ci[bot]", "type": "Bot"},
            },
            "threads": {},
            "comments": [],
            "next_id": 100,
            "now": stamp(EPOCH),
        }
        self.calls: list[tuple[list[str], bytes | None]] = []
        #: ``before(args)`` runs ahead of a call: raise, or return an answer to give instead.
        self.before: Callable[[list[str]], tuple[int, bytes, bytes] | None] = lambda _args: None
        #: Bytes one answer may have, as for the real process; more is an error.
        self.max_output: int | None = None

    # ── what people do ───────────────────────────────────────────────────────

    def tick(self, seconds: int = 1) -> str:
        now = datetime.fromisoformat(self.state["now"]) + timedelta(seconds=seconds)
        self.state["now"] = stamp(now)
        return str(self.state["now"])

    def now_ms(self) -> int:
        return int(datetime.fromisoformat(self.state["now"]).timestamp() * 1000)

    def thread(self, number: int, title: str = "A question", *, pull: bool = False) -> None:
        self.state["threads"][str(number)] = {"title": title, "pull": pull, "locked": False}

    def say(self, number: int, user: int, body: str, *, app: bool = False) -> int:
        if str(number) not in self.state["threads"]:
            self.thread(number)
        at = self.tick()
        cid = self.state["next_id"]
        self.state["next_id"] = cid + 1
        self.state["comments"].append(
            {
                "id": cid,
                "number": number,
                "user": user,
                "body": body,
                "created_at": at,
                "updated_at": at,
                "editor": None,
                "app": app,
            }
        )
        return int(cid)

    def edit(self, cid: int, user: int, body: str) -> None:
        comment = self._comment(cid)
        comment.update(body=body, editor=user, updated_at=self.tick())

    def delete(self, cid: int) -> None:
        self.state["comments"] = [c for c in self.state["comments"] if c["id"] != cid]

    def in_thread(self, number: int, user: int | None = None) -> list[dict[str, Any]]:
        return [
            c
            for c in self.state["comments"]
            if c["number"] == number and (user is None or c["user"] == user)
        ]

    # ── what gh is asked ─────────────────────────────────────────────────────

    async def run(self, args: Sequence[str], stdin: bytes | None) -> Any:
        from agentos.work.github import TOO_LARGE, GhResult, GitHubError

        code, out, err = self.answer(list(args), stdin)
        if self.max_output is not None and len(out) > self.max_output:
            raise GitHubError(TOO_LARGE)
        return GhResult(code, out, err)

    def answer(self, args: list[str], stdin: bytes | None) -> tuple[int, bytes, bytes]:
        self.calls.append((args, stdin))
        instead = self.before(args)
        if instead is not None:
            return instead
        code, out, err = self._handle(args, stdin)
        if "--include" in args:
            found = re.search(rb"HTTP (\d+)", err)
            status = found[1].decode() if found else "200"
            head = f"HTTP/2.0 {status} X\nContent-Type: application/json\r\n\r\n"
            out = head.encode() + out
        return code, out, err

    def _handle(self, args: list[str], stdin: bytes | None) -> tuple[int, bytes, bytes]:
        method, path, query = "GET", "", {}
        rest = iter(args[1:])
        for arg in rest:
            if arg == "--method":
                method = next(rest)
            elif arg == "--include":
                continue
            elif arg in ("--hostname", "--input"):
                next(rest)
            elif arg == "-f":
                name, value = next(rest).split("=", 1)
                query[name] = value
            else:
                path = arg
        body = json.loads(stdin) if stdin else {}
        if path == "user":
            return self._ok(self._user(self.state["signed_in"]))
        if path == "graphql":
            return self._graphql(body["variables"]["ids"])
        base = f"repos/{self.state['repo']}/issues"
        if path == f"{base}/comments":
            return self._listing(self.state["comments"], query, by="updated_at")
        name = path.removeprefix(f"{base}/").removesuffix("/comments")  # or another repository
        thread = self.state["threads"].get(name)
        if thread is None:
            return 1, b'{"message":"Not Found"}', b"gh: Not Found (HTTP 404)"
        number = int(name)
        if method == "POST":
            if thread["locked"]:
                return 1, b'{"message":"locked"}', b"gh: Unable to comment, locked (HTTP 403)"
            cid = self.say(number, self.state["signed_in"], body["body"])
            return self._ok(self._rest(self._comment(cid)))
        return self._listing(self.in_thread(number), query, by="created_at")

    def _listing(
        self, comments: list[dict[str, Any]], query: dict[str, str], *, by: str
    ) -> tuple[int, bytes, bytes]:
        since = query.get("since", "")
        found = sorted(
            (c for c in comments if c["updated_at"] >= since), key=lambda c: (c[by], c["id"])
        )
        size, page = int(query["per_page"]), int(query["page"])
        return self._ok([self._rest(c) for c in found[(page - 1) * size : page * size]])

    @staticmethod
    def _ok(data: Any) -> tuple[int, bytes, bytes]:
        return 0, json.dumps(data).encode(), b""

    def _comment(self, cid: int) -> dict[str, Any]:
        return next(c for c in self.state["comments"] if c["id"] == cid)

    def _user(self, uid: int) -> dict[str, Any]:
        return {"id": uid, **self.state["users"][str(uid)]}

    def _url(self, comment: dict[str, Any]) -> str:
        pull = self.state["threads"][str(comment["number"])]["pull"]
        kind = "pull" if pull else "issues"
        return (
            f"https://github.invalid/{self.state['repo']}/{kind}/{comment['number']}"
            f"#issuecomment-{comment['id']}"
        )

    def _rest(self, comment: dict[str, Any]) -> dict[str, Any]:
        api = f"https://api.github.invalid/repos/{self.state['repo']}/issues"
        return {
            "id": comment["id"],
            "node_id": f"IC_{comment['id']}",
            "user": self._user(comment["user"]),
            "body": comment["body"],
            "created_at": comment["created_at"],
            "updated_at": comment["updated_at"],
            "issue_url": f"{api}/{comment['number']}",
            "html_url": self._url(comment),
            "performed_via_github_app": {"id": 5} if comment["app"] else None,
        }

    def _graphql(self, ids: list[str]) -> tuple[int, bytes, bytes]:
        nodes: list[dict[str, Any] | None] = []
        for node_id in ids:
            found = [c for c in self.state["comments"] if f"IC_{c['id']}" == node_id]
            nodes.append(self._node(found[0]) if found else None)
        answer: dict[str, Any] = {"data": {"nodes": nodes}}
        if None in nodes:
            answer["errors"] = [{"type": "NOT_FOUND", "message": "Could not resolve"}]
            return 1, json.dumps(answer).encode(), b"gh: Could not resolve to a node"
        return self._ok(answer)

    def _actor(self, uid: int | None) -> dict[str, Any] | None:
        if uid is None:
            return None
        user = self.state["users"][str(uid)]
        return {"__typename": user["type"], "login": user["login"], "databaseId": uid}

    def _node(self, comment: dict[str, Any]) -> dict[str, Any]:
        thread = self.state["threads"][str(comment["number"])]
        shown = {
            "number": comment["number"],
            "title": thread["title"],
            "url": self._url(comment).split("#")[0],
        }
        return {
            "__typename": "IssueComment",
            "id": f"IC_{comment['id']}",
            "databaseId": comment["id"],
            "url": self._url(comment),
            "body": comment["body"],
            "createdAt": comment["created_at"],
            "lastEditedAt": comment["updated_at"] if comment["editor"] else None,
            "author": self._actor(comment["user"]),
            "editor": self._actor(comment["editor"]),
            "issue": shown,
            "pullRequest": shown if thread["pull"] else None,
            "repository": {"nameWithOwner": self.state["repo"]},
        }


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """One reader or writer of the state file at a time (where the platform has ``fcntl``)."""
    with open(f"{path}.lock", "w", encoding="utf-8") as lock:
        with contextlib.suppress(ImportError):
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def main() -> int:
    path = Path(os.environ["FAKE_GITHUB_STATE"])
    stdin = sys.stdin.buffer.read() if "--input" in sys.argv else None
    with locked(path):
        fake = FakeGitHub(state=json.loads(path.read_text(encoding="utf-8")))
        fake.state["now"] = max(fake.state["now"], stamp(datetime.now(UTC)))
        code, out, err = fake.answer(sys.argv[1:], stdin)
        path.write_text(json.dumps(fake.state, indent=1), encoding="utf-8")
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
