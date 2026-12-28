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
CALL_TIMEOUT_S = 30.0
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
#: How long a killed ``gh`` may take to go away.
END_TIMEOUT_S = 5.0
#: Comments asked for at once. The next smaller size is used when an answer is
#: over the output limit: long comments must not keep the ones behind them unread.
PAGE_SIZES = (100, 25, 5, 1)
#: Comments of a thread read when looking for a reply already posted.
MAX_LOOKUP = 2_000
#: Shortest pause after GitHub said the account is over its limit.
MIN_LIMIT_PAUSE_S = 60.0
#: Longest one that is believed.
MAX_LIMIT_PAUSE_S = 24 * 60 * 60.0

TOO_LARGE = "answer_too_large"
RATE_LIMITED = "rate_limited"
#: Failures that repeating the same reply cannot mend.
_PERMANENT = frozenset({"not_found", "rejected", "thread_locked", "thread_moved"})

_HTTP_STATUS = re.compile(rb"HTTP (\d{3})\b")
_BLANK_LINE = re.compile(rb"\r?\n\r?\n")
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

    def __init__(
        self, code: str, *, status: int | None = None, pause_s: float | None = None
    ) -> None:
        super().__init__(f"{code} (HTTP {status})" if status else code)
        self.code = code
        self.status = status
        #: How long GitHub asked to be left alone, for :data:`RATE_LIMITED`.
        self.pause_s = pause_s

    @property
    def permanent(self) -> bool:
        """Whether posting the same reply again cannot work."""
        return self.code in _PERMANENT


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
    actor_login: str
    body: str
    url: str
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


@dataclass(frozen=True, slots=True)
class Posted:
    """A reply as GitHub has it, and the account it stands under."""

    url: str
    author_id: int | None
    created_at_ms: int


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
        pipes = [
            asyncio.ensure_future(self._send(proc, stdin)),
            asyncio.ensure_future(self._read(proc.stdout, self._max_output, strict=True)),
            asyncio.ensure_future(self._read(proc.stderr, 64 * 1024, strict=False)),
        ]
        try:
            async with asyncio.timeout(self._timeout_s):
                _sent, stdout, stderr = await asyncio.gather(*pipes)
                code = await proc.wait()
        except TimeoutError as exc:
            raise GitHubError("timed_out") from exc
        finally:
            if proc.returncode is None or not all(pipe.done() for pipe in pipes):
                await self._end(proc, pipes)
        return GhResult(code, stdout or b"", stderr or b"")

    @staticmethod
    async def _end(proc: asyncio.subprocess.Process, pipes: Sequence[asyncio.Future[Any]]) -> None:
        """Kill *proc* and wait for it, but never for ever.

        Its pipes are read to the end first: while one still holds output that
        nobody reads, ``wait()`` does not return. Whoever of *pipes* still
        reads one is ended before that, as a stream has one reader at a time.
        """
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        for pipe in pipes:
            pipe.cancel()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(END_TIMEOUT_S):
                await asyncio.gather(*pipes, return_exceptions=True)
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
                    raise GitHubError(TOO_LARGE)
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
        data = await self._get("user")
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise GitHubError("unexpected_answer")
        return Account(id=data["id"], login=str(data.get("login") or ""))

    async def comments(self, since: str, page: int, size: int) -> list[Listed]:
        """Issue and pull request comments updated at or after *since*, oldest update first."""
        data = await self._get(
            f"repos/{self.repo}/issues/comments",
            since=since,
            sort="updated",
            direction="asc",
            per_page=str(size),
            page=str(page),
        )
        return [_listed(item) for item in _objects(data)]

    async def verify(self, node_ids: Iterable[str]) -> dict[str, Verified]:
        """Read each comment again, with its author and editor. A deleted one is left out."""
        wanted = list(node_ids)
        if not wanted:
            return {}
        body = json.dumps({"query": _VERIFY_QUERY, "variables": {"ids": wanted}}).encode()
        try:
            answer = await self._call(["graphql", "--input", "-"], body)
        except GitHubError as exc:
            if exc.code != TOO_LARGE or len(wanted) == 1:
                raise
            half = len(wanted) // 2
            return {**await self.verify(wanted[:half]), **await self.verify(wanted[half:])}
        data = answer.data
        errors = data.get("errors") if isinstance(data, dict) else None
        kinds = {error.get("type") for error in _objects(errors or [])}
        if "RATE_LIMITED" in kinds:
            raise GitHubError(RATE_LIMITED, pause_s=answer.pause_s())
        nodes = data.get("data") if isinstance(data, dict) else None
        listed = nodes.get("nodes") if isinstance(nodes, dict) else None
        if not isinstance(listed, list) or len(listed) != len(wanted):
            # No answer at all. A single deleted comment is a null in the list.
            raise answer.failure() if answer.code else GitHubError("unexpected_answer")
        found: dict[str, Verified] = {}
        for node in listed:
            if isinstance(node, dict) and node.get("__typename") == "IssueComment":
                found[str(node.get("id"))] = _verified(node)
        if kinds - {"NOT_FOUND"}:
            raise GitHubError("unexpected_answer")
        return found

    async def find_reply(
        self, number: int, marker: str, *, since: str, account_id: int
    ) -> Posted | None:
        """The account's own comment that starts with *marker*, if it was posted.

        Only at its very start, where every reply has its own: an answer may
        quote a marker further down.
        """
        path = f"repos/{self.repo}/issues/{int(number)}/comments"
        sizes = iter(PAGE_SIZES)
        size, page = next(sizes), 1
        while (page - 1) * size < MAX_LOOKUP:
            try:
                data = _objects(
                    await self._get(path, since=since, per_page=str(size), page=str(page))
                )
            except GitHubError as exc:
                if exc.code != TOO_LARGE or size == PAGE_SIZES[-1]:
                    raise
                size, page = next(sizes), 1
                continue
            for item in data:
                posted = _posted(item)
                body = str(item.get("body") or "")
                if posted.author_id == account_id and body.startswith(marker):
                    return posted
            if len(data) < size:
                return None
            page += 1
        # Too much to be sure it is not there: posting now could post it twice.
        raise GitHubError("thread_too_long")

    async def post_reply(self, number: int, body: str) -> Posted:
        """Post *body* in the thread. Only GitHub's own word that it did counts."""
        path = f"repos/{self.repo}/issues/{int(number)}/comments"
        answer = await self._call(
            ["--method", "POST", path, "--input", "-"], json.dumps({"body": body}).encode()
        )
        if answer.code:
            raise answer.failure()
        if isinstance(answer.data, list):
            # ``gh`` followed a redirect, which turns a POST into a GET: the
            # list of a thread that is somewhere else now. Nothing was posted.
            raise GitHubError("thread_moved")
        if not isinstance(answer.data, dict) or not answer.data.get("html_url"):
            raise GitHubError("unexpected_answer")
        return _posted(answer.data)

    async def _get(self, path: str, **query: str) -> Any:
        args = ["--method", "GET", path]
        for name, value in query.items():
            args += ["-f", f"{name}={value}"]
        answer = await self._call(args, None)
        if answer.code:
            raise answer.failure()
        return answer.data

    async def _call(self, args: Sequence[str], stdin: bytes | None) -> _Answer:
        result = await self._run(["api", "--hostname", HOST, "--include", *args], stdin)
        return _answer(result)


@dataclass(frozen=True, slots=True)
class _Answer:
    code: int
    status: int | None
    headers: Mapping[str, str]
    data: Any
    said: bytes

    def pause_s(self) -> float:
        """How long GitHub's headers ask to wait, never less than a minute."""
        wait = MIN_LIMIT_PAUSE_S
        with contextlib.suppress(KeyError, ValueError):
            wait = float(self.headers["retry-after"])
        if "retry-after" not in self.headers and self.headers.get("x-ratelimit-remaining") == "0":
            with contextlib.suppress(KeyError, ValueError):
                reset = float(self.headers["x-ratelimit-reset"])
                wait = reset - datetime.now(UTC).timestamp()
        return min(max(wait, MIN_LIMIT_PAUSE_S), MAX_LIMIT_PAUSE_S)

    def failure(self) -> GitHubError:
        status = self.status
        if self.code == _EXIT_NO_LOGIN or status == 401:
            return GitHubError("not_signed_in", status=status)
        if status == 429 or b"rate limit" in self.said or "retry-after" in self.headers:
            return GitHubError(RATE_LIMITED, status=status, pause_s=self.pause_s())
        if status == 403:
            code = "thread_locked" if b"locked" in self.said else "forbidden"
            return GitHubError(code, status=status)
        if status in (404, 410):
            return GitHubError("not_found", status=status)
        if status is not None and 300 <= status < 400:
            return GitHubError("thread_moved", status=status)
        if status is not None and 400 <= status < 500:
            return GitHubError("rejected", status=status)
        return GitHubError("unreachable", status=status)


def _answer(result: GhResult) -> _Answer:
    """Split what ``gh api --include`` printed: a status line, headers, then the body."""
    headers: dict[str, str] = {}
    head, body = b"", result.stdout
    if body.startswith(b"HTTP/"):
        head, *rest = _BLANK_LINE.split(body, maxsplit=1)
        body = rest[0] if rest else b""
        for line in head.splitlines()[1:]:
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
    words = head.split(None, 2)
    status = int(words[1]) if len(words) > 1 and words[1].isdigit() else None
    if status is None and (match := _HTTP_STATUS.search(result.stderr)):
        status = int(match[1])
    said = (result.stderr + body[:4096]).lower()
    try:
        data = json.loads(body)
    except ValueError as exc:
        if not result.code:
            raise GitHubError("unexpected_answer") from exc
        data = None
    return _Answer(result.code, status, headers, data, said)


def _objects(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise GitHubError("unexpected_answer")
    return data


def _user(item: dict[str, Any]) -> tuple[int | None, str]:
    user = item.get("user")
    if not isinstance(user, dict):
        return None, ""
    uid = user.get("id")
    return (uid if isinstance(uid, int) else None), str(user.get("login") or "")


def _posted(item: dict[str, Any]) -> Posted:
    return Posted(
        url=str(item.get("html_url") or ""),
        author_id=_user(item)[0],
        created_at_ms=to_ms(str(item.get("created_at") or "")),
    )


def _listed(item: dict[str, Any]) -> Listed:
    actor_id, actor_login = _user(item)
    number = str(item.get("issue_url") or "").rsplit("/", 1)[-1]
    try:
        return Listed(
            comment_id=int(item["id"]),
            node_id=str(item["node_id"]),
            number=int(number),
            actor_id=actor_id,
            actor_login=actor_login,
            body=str(item.get("body") or ""),
            url=str(item.get("html_url") or ""),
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
