"""How ``gh`` is called, what it is given, and what its failures become."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

from agentos.work import github
from agentos.work.github import (
    Fork,
    GhProcess,
    GhResult,
    GitHub,
    GitHubError,
    Upstream,
    child_environment,
    to_ms,
    to_stamp,
)
from tests.fakes.fake_github import FakeGitHub

HOSTILE = "$(touch pwned) `id` ; rm -rf / \" ' \n--method DELETE @helper-bot"


async def test_no_text_from_github_is_ever_an_argument() -> None:
    hub = FakeGitHub()
    client = GitHub(hub.run, "acme/site")
    hub.thread(7, HOSTILE)
    cid = hub.say(7, 1, HOSTILE)
    await client.account()
    await client.comments("2026-01-01T00:00:00Z", 1, 100)
    await client.verify([f"IC_{cid}"])
    await client.find_reply(7, "marker", since="2026-01-01T00:00:00Z", account_id=900)
    posted = await client.post_reply(7, HOSTILE)

    assert posted.url.endswith("#issuecomment-101") and posted.author_id == 900
    for args, stdin in hub.calls:
        assert args[0] == "api"
        assert args[args.index("--hostname") + 1] == "github.com"
        assert not any("pwned" in arg or "helper-bot" in arg for arg in args)
        assert ("--input" in args) is (stdin is not None)
    assert json.loads(hub.calls[-1][1]) == {"body": HOSTILE}


async def test_a_reply_is_found_only_among_the_accounts_own_comments() -> None:
    hub = FakeGitHub()
    client = GitHub(hub.run, "acme/site")
    hub.say(7, 2, "<!-- m -->")
    since = "2026-01-01T00:00:00Z"
    assert await client.find_reply(7, "<!-- m -->", since=since, account_id=900) is None
    for n in range(120):
        hub.say(7, 1, f"chatter {n}")
    hub.say(7, 900, "<!-- m -->\nhello")
    assert await client.find_reply(7, "<!-- m -->", since=since, account_id=900)


async def test_a_thread_too_long_to_search_is_not_posted_to(monkeypatch) -> None:
    monkeypatch.setattr("agentos.work.github.MAX_LOOKUP", 100)
    hub = FakeGitHub()
    for n in range(100):
        hub.say(7, 1, f"chatter {n}")
    with pytest.raises(GitHubError, match="thread_too_long"):
        await GitHub(hub.run, "acme/site").find_reply(
            7, "m", since="2026-01-01T00:00:00Z", account_id=900
        )


@pytest.mark.parametrize(
    ("code", "stderr", "stdout", "name", "permanent"),
    [
        (1, b"gh: Not Found (HTTP 404)", b"", "not_found", True),
        (1, b"gh: Gone (HTTP 410)", b"", "not_found", True),
        (1, b"gh: Validation Failed (HTTP 422)", b"", "rejected", True),
        (1, b"gh: Unable to create, issue is locked (HTTP 403)", b"", "thread_locked", True),
        (1, b"gh: Forbidden (HTTP 403)", b"", "forbidden", False),
        (1, b"gh: API rate limit exceeded (HTTP 403)", b"", "rate_limited", False),
        (1, b"gh: Too Many Requests (HTTP 429)", b"", "rate_limited", False),
        (1, b"gh: Bad credentials (HTTP 401)", b"", "not_signed_in", False),
        (1, b"gh: HTTP 307", b"", "thread_moved", True),
        (4, b"To get started with GitHub CLI, please run: gh auth login", b"", "not_signed_in", 0),
        (1, b"gh: Bad Gateway (HTTP 502)", b"<html>", "unreachable", False),
        (1, b"error connecting to api.github.com", b"", "unreachable", False),
        (0, b"", b"not json", "unexpected_answer", False),
        (0, b"", b'{"id": "x"}', "unexpected_answer", False),
    ],
)
async def test_a_failure_is_a_fixed_word(code, stderr, stdout, name, permanent) -> None:
    async def _run(_args, _stdin):
        return GhResult(code, stdout, stderr)

    with pytest.raises(GitHubError) as caught:
        await GitHub(_run, "acme/site").account()
    assert caught.value.code == name
    assert caught.value.permanent is bool(permanent)
    assert "gh:" not in str(caught.value) and "github.com" not in str(caught.value)


def _with_headers(status: int, body: object, **headers: str) -> bytes:
    """What ``gh api --include`` prints: the status line ends in ``\\n``, headers in ``\\r\\n``."""
    lines = "".join(f"{name.replace('_', '-')}: {value}\r\n" for name, value in headers.items())
    return f"HTTP/2.0 {status} X\n{lines}\r\n{json.dumps(body)}".encode()


@pytest.mark.parametrize(
    ("status", "headers", "least", "most"),
    [
        (429, {"Retry_After": "300"}, 300, 300),
        (403, {"Retry_After": "5"}, 60, 60),  # never sooner than a minute
        (429, {}, 60, 60),
        (403, {"X_Ratelimit_Remaining": "0", "X_Ratelimit_Reset": "NOW+900"}, 880, 901),
        (403, {"X_Ratelimit_Remaining": "0", "X_Ratelimit_Reset": "NOW-50"}, 60, 60),
        (403, {"X_Ratelimit_Remaining": "7", "X_Ratelimit_Reset": "NOW+900"}, 60, 60),
        (429, {"Retry_After": "soon"}, 60, 60),
    ],
)
async def test_a_limit_is_waited_out_as_github_asks(status, headers, least, most) -> None:
    now = int(time.time())
    headers = {k: str(now + int(v[3:])) if v[:3] == "NOW" else v for k, v in headers.items()}

    async def _run(_args, _stdin):
        out = _with_headers(status, {"message": "You have exceeded a rate limit"}, **headers)
        return GhResult(1, out, f"gh: rate limit (HTTP {status})".encode())

    with pytest.raises(GitHubError) as caught:
        await GitHub(_run, "acme/site").account()
    assert caught.value.code == "rate_limited"
    assert least <= caught.value.pause_s <= most


async def test_a_limit_on_verifying_is_known_although_the_call_succeeds() -> None:
    async def _run(_args, _stdin):
        return GhResult(0, _with_headers(200, {"errors": [{"type": "RATE_LIMITED"}]}))

    with pytest.raises(GitHubError, match="rate_limited"):
        await GitHub(_run, "acme/site").verify(["IC_1"])


async def test_the_headers_are_not_taken_for_the_answer() -> None:
    async def _run(_args, _stdin):
        return GhResult(0, _with_headers(200, {"id": 5, "login": "a\r\n\r\nb"}, Date="x"))

    assert (await GitHub(_run, "acme/site").account()).login == "a\r\n\r\nb"


@pytest.mark.parametrize(
    "answer",
    [
        {"data": None, "errors": [{"type": "INTERNAL"}]},
        {"data": {"nodes": []}},
        {"data": {"nodes": [None]}, "errors": [{"type": "FORBIDDEN"}]},
        {"data": {"nodes": [{"__typename": "IssueComment", "id": "IC_1"}]}},
    ],
)
async def test_an_incomplete_verification_is_a_failure_not_a_deleted_comment(answer) -> None:
    async def _run(_args, _stdin):
        return GhResult(0, json.dumps(answer).encode())

    with pytest.raises(GitHubError, match="unexpected_answer"):
        await GitHub(_run, "acme/site").verify(["IC_1"])


def test_only_the_configured_login_reaches_gh() -> None:
    env = child_environment(
        "/srv/gh-agent",
        {
            "PATH": "/bin",
            "GH_TOKEN": "a",
            "GITHUB_TOKEN": "b",
            "GH_ENTERPRISE_TOKEN": "c",
            "GH_HOST": "evil.invalid",
            "GH_CONFIG_DIR": "/srv/owner",
            "gh_token": "d",
        },
    )
    assert env == {
        "PATH": "/bin",
        "GH_CONFIG_DIR": "/srv/gh-agent",
        "GH_PROMPT_DISABLED": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
        "NO_COLOR": "1",
    }


def _program(tmp_path: Path, body: str) -> tuple[str, str]:
    script = tmp_path / "gh.py"
    script.write_text(f"import json, os, sys, time\n{body}\n", encoding="utf-8")
    return sys.executable, str(script)


async def test_the_process_gets_its_arguments_unchanged_and_its_body_on_stdin(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "owner")
    monkeypatch.setenv("GITHUB_TOKEN", "owner")
    command = _program(
        tmp_path,
        "print(json.dumps([sys.argv[1:], sys.stdin.read(), os.environ.get('GH_TOKEN'), "
        "os.environ.get('GITHUB_TOKEN'), os.environ['GH_CONFIG_DIR']]))",
    )
    result = await GhProcess("/srv/gh-agent", command=command)(["a b", "$HOME", ";"], b"the body")
    assert result.code == 0
    assert json.loads(result.stdout) == [["a b", "$HOME", ";"], "the body", None, None] + [
        "/srv/gh-agent"
    ]


async def test_a_process_that_hangs_is_killed(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    command = _program(
        tmp_path, f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    )
    start = time.monotonic()
    with pytest.raises(GitHubError, match="timed_out"):
        await GhProcess("/x", command=command, timeout_s=1.0)(["api"], None)
    assert time.monotonic() - start < 20
    if os.name == "posix" and pid_file.exists() and (pid := pid_file.read_text()):
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)


async def test_too_much_output_is_cut_off(tmp_path: Path) -> None:
    """Again and again: the killed process still has output in its pipe, which must not hang."""
    command = _program(
        tmp_path, "for _ in range(400): sys.stdout.write('x' * 65536)\ntime.sleep(60)"
    )
    run = GhProcess("/x", command=command, max_output=200_000, timeout_s=10)
    async with asyncio.timeout(60):
        for _ in range(8):
            with pytest.raises(GitHubError, match="answer_too_large"):
                await run(["api"], None)


@pytest.mark.parametrize("ends", ["answer_too_large", "timed_out", "cancelled"])
async def test_a_call_cut_short_says_why_while_an_output_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The errors of ``gh`` stay open, held by a process of its own, so their reader waits."""
    monkeypatch.setattr("agentos.work.github.END_TIMEOUT_S", 0.2)
    command = _program(
        tmp_path,
        "import subprocess\n"
        "hold = [sys.executable, '-c', 'import time; time.sleep(4)']\n"
        "subprocess.Popen(hold, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)\n"
        f"for _ in range({400 if ends == 'answer_too_large' else 1}):\n"
        "    sys.stdout.write('x' * 65536)\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)",
    )
    limit = 0.5 if ends == "timed_out" else 30
    before = asyncio.all_tasks()
    call = asyncio.create_task(
        GhProcess("/x", command=command, max_output=200_000, timeout_s=limit)(["api"], None)
    )
    if ends == "cancelled":
        await asyncio.sleep(0.5)
        call.cancel()
    async with asyncio.timeout(20):
        (outcome,) = await asyncio.gather(call, return_exceptions=True)
    if ends == "cancelled":
        assert isinstance(outcome, asyncio.CancelledError)
    else:
        assert isinstance(outcome, GitHubError) and outcome.code == ends
    assert asyncio.all_tasks() <= before | {call}  # nobody goes on reading


# ── publishing a change ──────────────────────────────────────────────────────

MINE = {
    "nameWithOwner": "helper-bot/site",
    "isArchived": False,
    "owner": {"databaseId": 900},
    "parent": {"nameWithOwner": "acme/site"},
    "defaultBranchRef": {"name": "main"},
    "ref": {"target": {"oid": "c" * 40}},
}


def _asked(repository: object, **more: object):
    """A client whose every GraphQL answer is *repository*."""

    async def _run(args, stdin):
        assert "query" in json.loads(stdin) and "--method" not in args
        return GhResult(0, json.dumps({"data": {"repository": repository}, **more}).encode())

    return GitHub(_run, "acme/site")


def _upstream(*nodes: object, **fields: object) -> dict[str, object]:
    about = {"nameWithOwner": "acme/site", "isArchived": False, "forks": {"nodes": list(nodes)}}
    return about | fields


@pytest.mark.parametrize(
    ("node", "taken"),
    [
        (MINE, True),
        ({**MINE, "nameWithOwner": "helper-bot/renamed"}, True),
        ({**MINE, "parent": {"nameWithOwner": "Acme/Site"}}, True),
        ({**MINE, "owner": {"databaseId": 2}}, False),
        ({**MINE, "parent": {"nameWithOwner": "acme/other"}}, False),
    ],
)
async def test_a_fork_counts_by_its_owners_id_and_its_parent(node, taken: bool) -> None:
    found = (await _asked(_upstream(node)).upstream(900, "agentos/x")).fork
    assert (found is not None) is taken
    if found is not None:
        assert (found.repo, found.commit) == (node["nameWithOwner"], "c" * 40)


def _selected(query: str) -> dict[str, object]:
    """The fields a GraphQL query names, as nested keys. No arguments and no types."""
    words = iter(re.findall(r"\.\.\. on \w+|\w+|[{}]", re.sub(r"\([^()]*\)", "", query)))

    def _fields() -> dict[str, object]:
        found: dict[str, object] = {}
        last = ""
        for word in words:
            if word == "}":
                break
            if word == "{":
                inner = _fields()
                if last.startswith("..."):
                    found |= inner
                else:
                    found[last] = inner
            else:
                last = word
                if not word.startswith("..."):
                    found[word] = {}
        return found

    return _fields()["query"]


def _only(data: object, fields: dict[str, object]) -> object:
    """*data* as GitHub answers it: what was asked for, and nothing else."""
    if isinstance(data, list):
        return [_only(item, fields) for item in data]
    if not isinstance(data, dict):
        return data
    return {name: _only(data[name], inner) for name, inner in fields.items()}


async def test_the_query_names_every_field_that_is_read() -> None:
    """The simulation answers with all of them, whatever it was asked."""
    whole = {"repository": _upstream(MINE)}
    answer = _only(whole, _selected(github._FORK_QUERY))
    assert answer == whole
    found = await _asked(answer["repository"]).upstream(900, "agentos/x")
    assert found == Upstream(False, Fork("helper-bot/site", False, True, "c" * 40))


@pytest.mark.parametrize(
    ("repository", "errors", "said"),
    [
        (None, [], "unexpected_answer"),
        (None, [{"type": "NOT_FOUND"}], "not_found"),
        (None, [{"type": "FORBIDDEN"}], "forbidden"),
        (_upstream(), [{"type": "INTERNAL"}], "unexpected_answer"),
        (_upstream(), [{"message": "no type"}], "unexpected_answer"),
        (_upstream(), [{"type": "RATE_LIMITED"}], "rate_limited"),
        (_upstream(forks=None), [], "unexpected_answer"),
        (_upstream(None), [], "unexpected_answer"),
        (_upstream({**MINE, "parent": None}), [], "unexpected_answer"),
        (_upstream({**MINE, "owner": {}}), [], "unexpected_answer"),
        (_upstream({k: v for k, v in MINE.items() if k != "ref"}), [], "unexpected_answer"),
        (_upstream(MINE, nameWithOwner="acme/website"), [], "repository_moved"),
    ],
)
async def test_half_an_answer_never_means_that_there_is_no_fork(repository, errors, said) -> None:
    client = _asked(repository, **({"errors": errors} if errors else {}))
    with pytest.raises(GitHubError) as caught:
        await client.upstream(900, "agentos/x")
    assert caught.value.code == said and not caught.value.status


async def test_a_pull_request_from_another_branch_is_left_out() -> None:
    """GitHub ignores a filter it cannot read, and answers with all there are."""

    def _item(number: int, branch: str, repo: object) -> dict[str, object]:
        head = {"ref": branch, "sha": "c" * 40, "repo": repo}
        url = f"https://github.invalid/acme/site/pull/{number}"
        about = {"number": number, "html_url": url, "state": "open", "user": {"id": 900}}
        return about | {"head": head}

    async def _run(args, _stdin):
        assert "head=helper-bot:agentos/x" in args and "state=all" in args
        items = [_item(1, "main", None), _item(2, "agentos/x", None)]
        return GhResult(0, json.dumps(items).encode())

    (pull,) = await GitHub(_run, "acme/site").pulls("helper-bot", "agentos/x")
    assert (pull.number, pull.head_repo, pull.open, pull.author_id) == (2, None, True, 900)


@pytest.mark.parametrize("answer", [{}, {"owner": None, "parent": None}, {"owner": "x"}])
async def test_an_odd_answer_about_a_new_fork_names_nobody(answer: object) -> None:
    async def _run(_args, _stdin):
        return GhResult(0, json.dumps(answer).encode())

    made = await GitHub(_run, "acme/site").create_fork()
    assert (made.owner_id, made.parent) == (None, "")


async def test_a_missing_program_is_a_failure_not_a_crash() -> None:
    with pytest.raises(GitHubError, match="gh_not_runnable"):
        await GhProcess("/x", command=("/no/such/gh",))(["api"], None)


def test_times_round_down_to_the_second() -> None:
    assert to_ms("2026-01-02T03:04:05Z") == 1767323045000
    assert to_stamp(1767323045999) == "2026-01-02T03:04:05Z"
    with pytest.raises(GitHubError):
        to_ms("yesterday")
