"""A tiny GitHub: accounts, threads, comments, forks and pull requests, answering the
calls ``gh`` is given.

Forks and pull requests need :meth:`FakeGitHub.serve`: they are about the bare
repositories in one folder, which git pushes to.

Tests call :meth:`FakeGitHub.run` as the client's process runner. Run as a
program (``fake_github.py <gh arguments>``) it is a ``gh`` that keeps its
threads in the JSON file named by ``FAKE_GITHUB_STATE``. It reaches no network.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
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
            #: The folder with a bare ``owner/name.git`` for each repository.
            "remotes": None,
            "archived": False,
            #: ``name -> {owner, parent, archived, filled}``, those that are forks.
            "forks": {},
            #: Other repositories, which take a name.
            "others": [],
            "pulls": [],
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

    def serve(self, remotes: Path) -> None:
        """Forks are made in *remotes*, and branches are read there."""
        self.state["remotes"] = str(remotes)

    def make_fork(self, name: str = "helper-bot/site", owner: int = 900, **fields: Any) -> str:
        """A fork as somebody left it. *parent* and *archived* can be given."""
        fork = {"owner": owner, "parent": self.state["repo"], "archived": False, "filled": True}
        self.state["forks"][name] = fork | fields
        bare = Path(self.state["remotes"]) / f"{name}.git"
        if not bare.exists():
            upstream = Path(self.state["remotes"]) / f"{self.state['repo']}.git"
            bare.parent.mkdir(parents=True, exist_ok=True)
            self._git("clone", "--quiet", "--bare", str(upstream), str(bare), cwd=bare.parent)
        return name

    def rename_fork(self, old: str, new: str) -> None:
        self.state["forks"][new] = self.state["forks"].pop(old)
        for pull in self.state["pulls"]:
            pull["head_repo"] = new if pull["head_repo"] == old else pull["head_repo"]
        remotes = Path(self.state["remotes"])
        (remotes / f"{old}.git").rename(remotes / f"{new}.git")

    def branch(self, repo: str, branch: str) -> str | None:
        """The commit *branch* of *repo* is at."""
        bare = Path(self.state["remotes"]) / f"{repo}.git"
        if not bare.exists():
            return None
        return self._git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=bare)

    @staticmethod
    def _git(*args: str, cwd: Path) -> str | None:
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        env |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    def open_pull(self, user: int, head: str, **fields: Any) -> dict[str, Any]:
        """A pull request by *user* from *head*, ``login:branch``."""
        login, branch = head.split(":", 1)
        source = next((name for name in self.state["forks"] if name.split("/")[0] == login), None)
        self.tick()
        number = max([0, *map(int, self.state["threads"])]) + 1
        self.thread(number, str(fields.get("title") or ""), pull=True)
        pull = {
            "number": number,
            "user": user,
            "head_repo": source,
            "branch": branch,
            "state": "open",
            "base": "main",
            "commit": self.branch(source, branch) if source else None,
        }
        self.state["pulls"].append(pull | fields)
        return self.state["pulls"][-1]

    def writes(self) -> list[tuple[str, Any]]:
        """What was sent to change something: ``(path, body)``, comments included."""
        sent = []
        for args, stdin in self.calls:
            if "--method" in args and args[args.index("--method") + 1] != "GET":
                sent.append((args[args.index("--method") + 2], json.loads(stdin or b"{}")))
        return sent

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
            if "ids" in body["variables"]:
                return self._graphql(body["variables"]["ids"])
            return self._forks(**body["variables"])
        here = f"repos/{self.state['repo']}"
        if path == f"{here}/forks":
            return self._make_fork()
        if path.startswith(f"{here}/pulls"):
            return self._pulls(method, path.removeprefix(f"{here}/pulls"), query, body)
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

    def _forks(self, owner: str, name: str, branch: str) -> tuple[int, bytes, bytes]:
        """The repository and the forks of it that the account owns, as GraphQL gives them."""
        known = {str(self.state[key]).lower() for key in ("repo", "was") if self.state.get(key)}
        if f"{owner}/{name}".lower() not in known:
            lost = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]}
            return 1, json.dumps(lost).encode(), b"gh: Could not resolve to a Repository"
        nodes = []
        for fork, about in self.state["forks"].items():
            if about["owner"] != self.state["signed_in"]:
                continue
            at = self.branch(fork, branch.removeprefix("refs/heads/"))
            nodes.append(
                {
                    "nameWithOwner": fork,
                    "isArchived": about["archived"],
                    "owner": {"databaseId": about["owner"]},
                    "parent": {"nameWithOwner": about["parent"]},
                    "defaultBranchRef": {"name": "main"} if about["filled"] else None,
                    "ref": None if at is None else {"target": {"oid": at}},
                }
            )
        found = {"nameWithOwner": self.state["repo"], "isArchived": self.state["archived"]}
        return self._ok({"data": {"repository": found | {"forks": {"nodes": nodes}}}})

    def _make_fork(self) -> tuple[int, bytes, bytes]:
        """An account has one fork: asked again, GitHub answers with that one."""
        me = self.state["signed_in"]
        mine = [name for name, about in self.state["forks"].items() if about["owner"] == me]
        if not mine:
            name = f"{self.state['users'][str(me)]['login']}/{self.state['repo'].split('/')[1]}"
            taken = name in self.state["others"]
            mine = [self.make_fork(f"{name}-1" if taken else name, me)]
        about = self.state["forks"][mine[0]]
        return self._ok(
            {
                "full_name": mine[0],
                "fork": True,
                "owner": self._user(me),
                "parent": {"full_name": about["parent"]},
            }
        )

    def _pulls(
        self, method: str, rest: str, query: dict[str, str], body: dict[str, Any]
    ) -> tuple[int, bytes, bytes]:
        pulls = self.state["pulls"]
        for pull in pulls:
            if pull["state"] == "open" and pull["head_repo"]:
                pull["commit"] = self.branch(pull["head_repo"], pull["branch"]) or pull["commit"]
        if method == "GET" and rest:
            found = [pull for pull in pulls if f"/{pull['number']}" == rest]
            if not found:
                return 1, b'{"message":"Not Found"}', b"gh: Not Found (HTTP 404)"
            return self._ok(self._pull(found[0]))
        if method == "GET":
            login, branch = query["head"].split(":", 1)
            found = [
                pull
                for pull in pulls
                if pull["branch"] == branch and str(pull["head_repo"]).split("/")[0] == login
            ]
            return self._ok([self._pull(pull) for pull in found])
        same = [
            pull
            for pull in pulls
            if pull["state"] == "open"
            and body["head"] == f"{str(pull['head_repo']).split('/')[0]}:{pull['branch']}"
        ]
        if same:
            said = {"message": "Validation Failed", "errors": [{"message": "already exists"}]}
            return 1, json.dumps(said).encode(), b"gh: Validation Failed (HTTP 422)"
        kept = ("title", "body", "base", "draft", "maintainer_can_modify")
        pull = self.open_pull(
            self.state["signed_in"], body["head"], **{name: body[name] for name in kept}
        )
        return self._ok(self._pull(pull))

    def _pull(self, pull: dict[str, Any]) -> dict[str, Any]:
        source = pull["head_repo"]
        return {
            "number": pull["number"],
            "html_url": f"https://github.invalid/{self.state['repo']}/pull/{pull['number']}",
            "state": pull["state"],
            "draft": pull.get("draft", False),
            "user": self._user(pull["user"]),
            "head": {
                "ref": pull["branch"],
                "sha": pull["commit"],
                "repo": None if source is None else {"full_name": source},
            },
        }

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
