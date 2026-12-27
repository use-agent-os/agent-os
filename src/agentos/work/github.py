"""GitHub through the ``gh`` command line client, signed in as the agent's own account.

Every call is an argument list, never a shell line, and bodies go on standard
input. No text from a comment is ever an argument: arguments hold the
configured repository, numbers, times and fixed words.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

HOST = "github.com"
PER_PAGE = 100
CALL_TIMEOUT_S = 30.0
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
#: How long a killed ``gh`` may take to go away.
END_TIMEOUT_S = 5.0
#: Pages of a thread's comments read when looking for a reply already posted.
MAX_LOOKUP_PAGES = 20

_HTTP_STATUS = re.compile(rb"\(HTTP (\d{3})\)")
#: ``gh`` exits with this when it has no usable login.
_EXIT_NO_LOGIN = 4

_VERIFY_QUERY = """
query($ids: [ID!]!) {
  nodes(ids: $ids) {
    __typename
    ... on IssueComment {
      id databaseId url body createdAt lastEditedAt
      author { __typename login ... on User { databaseId } ... on Bot { databaseId } }
      editor { __typename login ... on User { databaseId } ... on Bot { databaseId } }
      issue { number title url }
      pullRequest { number title url }
      repository { nameWithOwner }
    }
  }
}
"""


class GitHubError(Exception):
    """A call that failed. ``str()`` is a fixed word, never GitHub's or a person's text."""

    def __init__(self, code: str, *, status: int | None = None) -> None:
        super().__init__(f"{code} (HTTP {status})" if status else code)
        self.code = code
        self.status = status

    @property
    def permanent(self) -> bool:
        """Whether posting the same reply again cannot work."""
        return self.code in ("not_found", "rejected", "thread_locked")


@dataclass(frozen=True, slots=True)
class GhResult:
    code: int
    stdout: bytes
    stderr: bytes = b""


Runner = Callable[[Sequence[str], bytes | None], Awaitable[GhResult]]


@dataclass(frozen=True, slots=True)
class Account:
    id: int
    login: str


@dataclass(frozen=True, slots=True)
class Listed:
    """A comment as the repository's comment list names it, before it is verified."""

    comment_id: int
    node_id: str
    number: int
    actor_id: int | None
    body: str
    created_at: str
    updated_at: str
    via_app: bool


@dataclass(frozen=True, slots=True)
class Verified:
    """Author, last editor and text of one comment, read together in one answer."""

    comment_id: int
    repo: str
    number: int
    is_pull: bool
    title: str
    thread_url: str
    url: str
    text: str
    created_at: str
    edited: bool
    actor_id: int | None
    actor_login: str
    person: bool
    editor_id: int | None


def child_environment(config_dir: str, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """*base* for one ``gh`` call: only the login in *config_dir* counts.

    ``GH_TOKEN`` and ``GITHUB_TOKEN`` would override that login, and other
    ``GH_`` settings can point ``gh`` at another host or repository, so none of
    the gateway's own are passed on.
    """
    source = os.environ if base is None else base
    env = {
        name: value
        for name, value in source.items()
        if not name.upper().startswith(("GH_", "GITHUB_"))
    }
    env.update(GH_CONFIG_DIR=config_dir, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    env.update(NO_COLOR="1")
    return env


class GhProcess:
    """Runs ``gh`` once per call, with a time limit and an output limit."""

    def __init__(
        self,
        config_dir: str,
        *,
        command: Sequence[str] = ("gh",),
        timeout_s: float = CALL_TIMEOUT_S,
        max_output: int = MAX_OUTPUT_BYTES,
    ) -> None:
        self._command = tuple(command)
        self._config_dir = config_dir
        self._timeout_s = timeout_s
        self._max_output = max_output

    async def __call__(self, args: Sequence[str], stdin: bytes | None) -> GhResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._command,
                *args,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=child_environment(self._config_dir),
            )
        except OSError as exc:
            raise GitHubError("gh_not_runnable") from exc
        try:
            async with asyncio.timeout(self._timeout_s):
                _sent, stdout, stderr = await asyncio.gather(
                    self._send(proc, stdin),
                    self._read(proc.stdout, self._max_output, strict=True),
                    self._read(proc.stderr, 64 * 1024, strict=False),
                )
                code = await proc.wait()
        except TimeoutError as exc:
            raise GitHubError("timed_out") from exc
        finally:
            if proc.returncode is None:
                await self._end(proc)
        return GhResult(code, stdout, stderr)

    @staticmethod
    async def _end(proc: asyncio.subprocess.Process) -> None:
        """Kill *proc* and wait for it, but never for ever.

        Its pipes are read to the end first: while one still holds output that
        nobody reads, ``wait()`` does not return.
        """
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(END_TIMEOUT_S):
                for stream in (proc.stdout, proc.stderr):
                    while stream is not None and await stream.read(65_536):
                        pass
                await proc.wait()

    @staticmethod
    async def _send(proc: asyncio.subprocess.Process, stdin: bytes | None) -> None:
        if proc.stdin is None or stdin is None:
            return
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(stdin)
            await proc.stdin.drain()
        proc.stdin.close()

    @staticmethod
    async def _read(stream: asyncio.StreamReader | None, limit: int, *, strict: bool) -> bytes:
        kept = bytearray()
        while stream is not None and (chunk := await stream.read(65_536)):
            if len(kept) + len(chunk) > limit:
                if strict:
                    raise GitHubError("answer_too_large")
                chunk = chunk[: limit - len(kept)]
            kept += chunk
        return bytes(kept)


class GitHub:
    """The five calls GitHub work needs, for one configured repository."""

    def __init__(self, run: Runner, repo: str) -> None:
        self._run = run
        self.repo = repo

    async def account(self) -> Account:
        """Who ``gh`` is signed in as right now."""
        data = await self._rest("user")
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise GitHubError("unexpected_answer")
        return Account(id=data["id"], login=str(data.get("login") or ""))

    async def comments(self, since: str, page: int) -> list[Listed]:
        """Issue and pull request comments updated at or after *since*, oldest update first."""
        data = await self._rest(
            f"repos/{self.repo}/issues/comments",
            since=since,
            sort="updated",
            direction="asc",
            per_page=str(PER_PAGE),
            page=str(page),
        )
        return [_listed(item) for item in _objects(data)]

    async def verify(self, node_ids: Iterable[str]) -> dict[str, Verified]:
        """Read each comment again, with its author and editor. A deleted one is left out."""
        wanted = list(node_ids)
        if not wanted:
            return {}
        body = json.dumps({"query": _VERIFY_QUERY, "variables": {"ids": wanted}}).encode()
        result = await self._run(["api", "graphql", "--hostname", HOST, "--input", "-"], body)
        data = _json(result)
        nodes = data.get("data") if isinstance(data, dict) else None
        listed = nodes.get("nodes") if isinstance(nodes, dict) else None
        if not isinstance(listed, list) or len(listed) != len(wanted):
            # No answer at all. A single deleted comment is a null in the list.
            raise _failure(result) if result.code else GitHubError("unexpected_answer")
        found: dict[str, Verified] = {}
        for node in listed:
            if isinstance(node, dict) and node.get("__typename") == "IssueComment":
                found[str(node.get("id"))] = _verified(node)
        errors = data.get("errors") if isinstance(data, dict) else None
        if any(e.get("type") != "NOT_FOUND" for e in _objects(errors or [])):
            raise GitHubError("unexpected_answer")
        return found

    async def find_reply(
        self, number: int, marker: str, *, since: str, account_id: int
    ) -> str | None:
        """The address of the account's own comment that carries *marker*, if it was posted."""
        for page in range(1, MAX_LOOKUP_PAGES + 1):
            data = _objects(
                await self._rest(
                    f"repos/{self.repo}/issues/{int(number)}/comments",
                    since=since,
                    per_page=str(PER_PAGE),
                    page=str(page),
                )
            )
            for item in data:
                user = item.get("user")
                if (
                    isinstance(user, dict)
                    and user.get("id") == account_id
                    and marker in str(item.get("body") or "")
                ):
                    return str(item.get("html_url") or "")
            if len(data) < PER_PAGE:
                return None
        # Too much to be sure it is not there: posting now could post it twice.
        raise GitHubError("thread_too_long")

    async def post_reply(self, number: int, body: str) -> str:
        """Post *body* in the thread; the comment's address."""
        path = f"repos/{self.repo}/issues/{int(number)}/comments"
        result = await self._run(
            ["api", "--hostname", HOST, "--method", "POST", path, "--input", "-"],
            json.dumps({"body": body}).encode(),
        )
        if result.code:
            raise _failure(result)
        data = _json(result)
        return str(data.get("html_url") or "") if isinstance(data, dict) else ""

    async def _rest(self, path: str, **query: str) -> Any:
        args = ["api", "--hostname", HOST, "--method", "GET", path]
        for name, value in query.items():
            args += ["-f", f"{name}={value}"]
        result = await self._run(args, None)
        if result.code:
            raise _failure(result)
        return _json(result)


def _failure(result: GhResult) -> GitHubError:
    match = _HTTP_STATUS.search(result.stderr)
    status = int(match[1]) if match else None
    said = (result.stderr + result.stdout[:4096]).lower()
    if result.code == _EXIT_NO_LOGIN or status == 401:
        return GitHubError("not_signed_in", status=status)
    if status == 429 or b"rate limit" in said:
        return GitHubError("rate_limited", status=status)
    if status == 403:
        return GitHubError("thread_locked" if b"locked" in said else "forbidden", status=status)
    if status in (404, 410):
        return GitHubError("not_found", status=status)
    if status is not None and 400 <= status < 500:
        return GitHubError("rejected", status=status)
    return GitHubError("unreachable", status=status)


def _json(result: GhResult) -> Any:
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise (_failure(result) if result.code else GitHubError("unexpected_answer")) from exc


def _objects(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise GitHubError("unexpected_answer")
    return data


def _listed(item: dict[str, Any]) -> Listed:
    user = item.get("user")
    actor = user.get("id") if isinstance(user, dict) else None
    number = str(item.get("issue_url") or "").rsplit("/", 1)[-1]
    try:
        return Listed(
            comment_id=int(item["id"]),
            node_id=str(item["node_id"]),
            number=int(number),
            actor_id=actor if isinstance(actor, int) else None,
            body=str(item.get("body") or ""),
            created_at=str(item["created_at"]),
            updated_at=str(item["updated_at"]),
            via_app=item.get("performed_via_github_app") is not None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise GitHubError("unexpected_answer") from exc


def _verified(node: dict[str, Any]) -> Verified:
    author = node.get("author") if isinstance(node.get("author"), dict) else {}
    editor = node.get("editor") if isinstance(node.get("editor"), dict) else {}
    pull = node.get("pullRequest")
    thread = pull if isinstance(pull, dict) else node.get("issue")
    repository = node.get("repository")
    try:
        assert isinstance(thread, dict) and isinstance(repository, dict)
        assert isinstance(author, dict) and isinstance(editor, dict)
        actor_id, editor_id = author.get("databaseId"), editor.get("databaseId")
        return Verified(
            comment_id=int(node["databaseId"]),
            repo=str(repository["nameWithOwner"]),
            number=int(thread["number"]),
            is_pull=isinstance(pull, dict),
            title=str(thread.get("title") or ""),
            thread_url=str(thread.get("url") or ""),
            url=str(node.get("url") or ""),
            text=str(node.get("body") or ""),
            created_at=str(node["createdAt"]),
            edited=node.get("lastEditedAt") is not None or bool(editor),
            actor_id=actor_id if isinstance(actor_id, int) else None,
            actor_login=str(author.get("login") or ""),
            person=author.get("__typename") == "User",
            editor_id=editor_id if isinstance(editor_id, int) else None,
        )
    except (AssertionError, KeyError, TypeError, ValueError) as exc:
        raise GitHubError("unexpected_answer") from exc


def to_ms(stamp: str) -> int:
    """A GitHub time (``2026-01-02T03:04:05Z``) in epoch milliseconds."""
    try:
        return int(datetime.fromisoformat(stamp).timestamp() * 1000)
    except ValueError as exc:
        raise GitHubError("unexpected_answer") from exc


def to_stamp(ms: int) -> str:
    """Epoch milliseconds as GitHub writes a time, in whole seconds, rounded down."""
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
