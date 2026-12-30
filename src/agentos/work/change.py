"""A change of the code that somebody asked for in an issue: its words and its rules.

What counts as a request, which states a change goes through, what the owner's
approval covers, and the texts that become public. Pure: no clock, no network,
no database and no file.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any, Final, Protocol

from agentos.work.config import WorkConfig
from agentos.work.model import ChangePolicy, Row, cut

#: Whether this release can make a change at all. The owner's own switch, off by
#: default, is ``[work.change] enabled``. With ``False`` here comments are decided as if
#: that table did not exist, and nothing writes, publishes or gives back a change: one
#: that is approved by then stays so until its ticket is stopped.
CHANGES_AVAILABLE: Final = True

# ── a request ────────────────────────────────────────────────────────────────

#: Decision reasons of the comments that start a run for a change.
CHANGE_REQUEST: Final = "change_request"
OWNER_NOTE: Final = "owner_note"

#: Stands for code taken out of a line, so a line that begins with code does
#: not look as if it began with what follows.
CODE: Final = "\ufffc"

MAX_NOTE_CHARS: Final = 4_000


@lru_cache(maxsize=8)
def _form(login: str) -> re.Pattern[str]:
    blank = r"[^\S\n]"
    return re.compile(
        rf"^{blank}*@{re.escape(login)}(?:[,:]{blank}*|{blank}+)change:{blank}*\S",
        re.IGNORECASE | re.MULTILINE,
    )


def asks_for_change(prose: str, login: str) -> bool:
    """Whether a line of *prose* starts with ``@login change:`` and goes on after it.

    *prose* is the author's own text (``policy.own_text`` with :data:`CODE` as
    its gap). Case does not count, and the name may be followed by a comma or a
    colon. ``@login change the colour?`` has no colon there: it is a question.
    """
    return bool(login) and _form(login).search(prose) is not None


def change_policy(work: WorkConfig, *, available: bool) -> ChangePolicy | None:
    """Who may ask for a change, or ``None`` while nobody can."""
    if not available or not work.change.enabled:
        return None
    return ChangePolicy(
        allowed_ids=frozenset(user.id for user in work.change.allowed_users),
        max_per_day=work.change.max_runs_per_day,
    )


# ── why no change is made ────────────────────────────────────────────────────

DISABLED: Final = "disabled"
#: Switched on by the owner, but :data:`CHANGES_AVAILABLE` is false.
NOT_AVAILABLE: Final = "not_available"

#: The ticket's repository is not the configured one: only its own change is held.
REPOSITORY_CHANGED: Final = "repository_changed"

#: Why changes are held, besides the reason that holds all of GitHub work: what
#: ``work.status`` gives as ``change.reason``, and a refused decision as its
#: reason. Only the latter gives :data:`REPOSITORY_CHANGED`.
HOLD_REASONS: Final[frozenset[str]] = frozenset(
    {
        DISABLED,
        NOT_AVAILABLE,
        REPOSITORY_CHANGED,
        "change_nobody_allowed",
        "change_user_cannot_ask",
        "check_command_missing",
        "check_path_refused",
        "change_tools_reduced",
        "git_not_found",
        "cannot_confine",
    }
)


def setup_reason(work: WorkConfig, *, available: bool) -> str | None:
    """What ``[work.change]`` itself is missing; ``None`` when it is complete."""
    if not work.change.enabled:
        return DISABLED
    if not available:
        return NOT_AVAILABLE
    if not work.change.allowed_users:
        return "change_nobody_allowed"
    may_ask = {user.id for user in work.github.allowed_users}
    if any(user.id not in may_ask for user in work.change.allowed_users):
        return "change_user_cannot_ask"
    if not work.change.check_command:
        return "check_command_missing"
    return None


# ── states ───────────────────────────────────────────────────────────────────

WRITING: Final = "writing"
READY: Final = "ready"
APPROVED: Final = "approved"
PUBLISHED: Final = "published"
DISCARDED: Final = "discarded"
SUPERSEDED: Final = "superseded"
FAILED: Final = "failed"
CHANGE_STATES: Final[tuple[str, ...]] = (
    WRITING,
    READY,
    APPROVED,
    PUBLISHED,
    DISCARDED,
    SUPERSEDED,
    FAILED,
)

#: How long the changed lines of a version stay readable after it was discarded or
#: replaced. One that was approved, or that another starts from, keeps them longer:
#: ``ChangeStore.kept``.
KEEP_LINES_DAYS: Final = 30

#: Reasons a ticket carries because of its change.
CHANGE_READY: Final = "change_ready"
CHANGE_DISCARDED: Final = "change_discarded"
CHANGE_HELD: Final = "change_held"
CHANGE_NOT_ALLOWED: Final = "change_not_allowed"
#: The change was written, but nothing here could close its check off, three times.
NOT_CONFINED: Final = "change_check_not_confined"

#: A commit is not in the gateway's repository any more: the version a run was to go on
#: from, or the one that was to be published.
COMMIT_GONE: Final = "change_commit_gone"
#: What would be published is not what was approved: the row, the account of the config or
#: the pull request is another one. Approving the same version again cannot mend that.
NOT_AS_APPROVED: Final = "publish_not_as_approved"
#: The pull request of the ticket was closed or merged. Every version of a ticket belongs
#: to the one it has, so this ends a publication, and a run before it pays for a turn.
PULL_CLOSED: Final = "publish_pull_closed"
#: That pull request belongs to another account, or its fork is gone: no push reaches it.
PULL_UNUSABLE: Final = "change_pull_unusable"
#: GitHub did not say what of the ticket is public, and the next version builds on that.
PUBLIC_UNKNOWN: Final = "change_public_unknown"
#: On a version alone, never on its ticket: its run was cut off or put back, and the
#: ticket gets another one by itself.
PUT_BACK: Final = "change_put_back"

#: What the owner could not judge from the changed lines: the repository's word for
#: it (``RepositoryError.detail``), and the reason the ticket and the change get.
NOT_REVIEWABLE: Final[dict[str, str]] = {
    "link": "change_has_link",
    "submodule": "change_has_submodule",
    "nested_repository": "change_has_repository",
    "special_file": "change_has_special_file",
    "binary": "change_has_binary",
    "lfs_pointer": "change_has_lfs_pointer",
    "forbidden_name": "change_has_forbidden_name",
    "path_too_long": "change_path_too_long",
}

#: Why a run left no change to review, besides what any run can fail with.
FAILURES: Final[frozenset[str]] = frozenset(
    {
        "no_change",
        "change_too_large",
        # Only for a detail that NOT_REVIEWABLE does not know.
        "change_not_reviewable",
        *NOT_REVIEWABLE.values(),
        "repository_too_large",
        "fetch_failed",
        COMMIT_GONE,
        NOT_CONFINED,
        PUBLIC_UNKNOWN,
        PULL_CLOSED,
        PULL_UNUSABLE,
    }
)
#: Why an approved change could not be published. It is ready again after that.
PUBLISH_REFUSALS: Final[frozenset[str]] = frozenset(
    {
        "publish_branch_moved",
        "publish_fork_refused",
        "publish_login_unusable",
        "publish_refused",
        "publish_workflow_refused",
        "publish_not_done",
        PULL_CLOSED,
        NOT_AS_APPROVED,
        COMMIT_GONE,
    }
)
#: Every reason that only a change brings, to its ticket or to itself.
TICKET_REASONS: Final[frozenset[str]] = (
    frozenset({CHANGE_READY, CHANGE_DISCARDED, CHANGE_HELD, CHANGE_NOT_ALLOWED, PUT_BACK})
    | FAILURES
    | PUBLISH_REFUSALS
)


def failure(code: str, detail: str) -> str:
    """The reason a ticket gets when the repository failed with *code* and *detail*.

    Trouble of this machine is none of them, as it says nothing about the change:
    git or the disk failed, or a step took too long. Such a run just failed.
    """
    if code == "change_not_reviewable":
        return NOT_REVIEWABLE.get(detail, code)
    return code if code in FAILURES else "run_failed"


# ── what a finished change is ────────────────────────────────────────────────

MAX_FILES: Final = 100

CHECK_PASSED: Final = "passed"
CHECK_FAILED: Final = "failed"
CHECK_TIMED_OUT: Final = "timed_out"
CHECK_NOT_STARTED: Final = "not_started"


@dataclass(frozen=True, slots=True)
class ChangedFile:
    """One file of a change. Paths are the texts the repository's own list gave."""

    path: str
    #: ``added``, ``modified``, ``deleted`` or ``renamed``.
    status: str
    added: int
    removed: int
    old_path: str | None = None
    flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CheckResult:
    """How the owner's check ended, as the gateway recorded it."""

    #: ``passed``, ``failed``, ``timed_out`` or ``not_started``.
    state: str
    command: tuple[str, ...]
    exit_code: int | None
    started_at_ms: int
    duration_ms: int
    output: str = ""
    #: The output is not whole.
    output_cut: bool = False


@dataclass(frozen=True, slots=True)
class Prepared:
    """Everything the owner decides on, once a run has finished a change."""

    base_branch: str
    base_sha: str
    parent_sha: str
    commit_sha: str
    head_owner: str
    head_owner_id: int
    branch: str
    title: str
    body: str
    reply: str
    commit_message: str
    summary: str
    files: tuple[ChangedFile, ...]
    check: CheckResult | None = None
    head_repo: str | None = None

    def columns(self) -> dict[str, Any]:
        """The change as columns of its row."""
        fields = asdict(self)
        files = fields.pop("files")
        check = fields.pop("check")
        output = check.pop("output") if check else None
        return {
            **fields,
            "files_json": json.dumps(files, ensure_ascii=False),
            "check_state": check.pop("state") if check else None,
            "check_json": json.dumps(check, ensure_ascii=False) if check else None,
            "check_output": output,
        }


class ChangeRepository(Protocol):
    """What reading a change needs of the repository its commits are in."""

    async def file_patch(
        self, parent_sha: str, commit_sha: str, path: str, *, old_path: str | None = None
    ) -> bytes:
        """The whole difference of one file between two commits, as git prints it.

        *path* and *old_path* (of a renamed file) are the ones of its
        :class:`ChangedFile`. Raises when it cannot be read.
        """
        ...


def branch_name(number: int, ticket_id: str) -> str:
    """The branch every version of one ticket's change is published on."""
    return f"agentos/issue-{number}-{ticket_id[:8]}"


# ── what an approval covers ──────────────────────────────────────────────────


def approval_digest(row: Row) -> str:
    """The name of exactly what the owner approves: *row* of a change, with its ``repo``.

    The commit, where it goes, every public text, and the check with its
    output, since the owner decides on that too. Anything else makes another
    digest, so an approval never fits a change that was changed after it.
    """
    output = row["check_output"]
    terms = {
        "v": 1,
        "ticketId": row["ticket_id"],
        "attempt": row["attempt"],
        "repo": row["repo"],
        "baseBranch": row["base_branch"],
        "baseSha": row["base_sha"],
        "parentSha": row["parent_sha"],
        "commit": row["commit_sha"],
        "headOwnerId": row["head_owner_id"],
        "branch": row["branch"],
        "pullNumber": row["pull_number"],
        "title": row["title"],
        "body": row["body"],
        "reply": row["reply"],
        "commitMessage": row["commit_message"],
        "checkState": row["check_state"],
        "checkExitCode": json.loads(row["check_json"])["exit_code"] if row["check_json"] else None,
        "checkOutputSha256": None if output is None else _sha256(output),
    }
    return _sha256(json.dumps(terms, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── what the owner should look at twice ──────────────────────────────────────

AUTOMATION: Final = "automation"
AGENT_RULES: Final = "agent_rules"
EXECUTABLE: Final = "executable"
HIDDEN_TEXT: Final = "hidden_text"
FILE_FLAGS: Final[tuple[str, ...]] = (AUTOMATION, AGENT_RULES, EXECUTABLE, HIDDEN_TEXT)

#: Files that make a forge or a bot do something by themselves. In lower case.
_AUTOMATION = re.compile(
    r"""
    ^\.(?:github|gitea|forgejo)/(?:workflows|actions)/
    | (?:^|/)action\.ya?ml$
    | ^(?:\.(?:github|gitlab|gitea|forgejo)/|docs/)?codeowners$
    | (?:^|/)[^/]*\.gitlab-ci\.ya?ml$ | ^\.gitlab/ci/
    | ^\.(?:circleci|buildkite|semaphore|teamcity|woodpecker|azure-pipelines|builds)/
    | ^\.(?:tekton|mergify|azure/pipelines)/
    | ^\.?(?:travis|appveyor|drone|woodpecker|cirrus|build)\.ya?ml$
    | (?:^|/)azure-pipelines[^/]*\.ya?ml$
    | (?:^|/)jenkinsfile[^/]*$
    | ^bitbucket-pipelines\.ya?ml$ | ^(?:buildspec|cloudbuild)\.ya?ml$
    | ^\.pre-commit-config\.ya?ml$
    | ^\.(?:github|gitlab|gitea|forgejo)/(?:dependabot|renovate|mergify|settings)\.[a-z0-9]+$
    | ^\.?(?:renovate|mergify)(?:rc)?(?:\.[a-z0-9]+)?$
    """,
    re.VERBOSE,
)
_AGENT_RULES = re.compile(r"(?:^|/)(?:agents|claude)\.md$")
#: Characters that show nothing or change the order of what is shown, and a
#: carriage return that does not end a line: a viewer may start over there.
_HIDDEN = re.compile(
    "\r(?!\n)"
    "|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f"
    "\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufe00-\ufe0e\ufeff\uffa0\ufff9-\ufffb"
    "\U000e0000-\U000e0fff]"
    # One of these belongs to many emoji, several in a row to none.
    "|\ufe0f[\ufe00-\ufe0f]"
)


def file_flags(
    path: str, *, old_path: str | None = None, executable: bool = False, added_text: str = ""
) -> tuple[str, ...]:
    """What to point out about a changed file, of :data:`FILE_FLAGS`.

    *executable*: it can be run after the change. *added_text*: its new lines.
    """
    paths = [name for name in (path, old_path) if name]
    lowered = [name.lower() for name in paths]
    found = {
        AUTOMATION: any(_AUTOMATION.search(name) for name in lowered),
        AGENT_RULES: any(_AGENT_RULES.search(name) for name in lowered),
        EXECUTABLE: executable,
        HIDDEN_TEXT: any(_HIDDEN.search(text) for text in (added_text, *paths)),
    }
    return tuple(flag for flag in FILE_FLAGS if found[flag])


# ── what becomes public ──────────────────────────────────────────────────────

MAX_TITLE_CHARS: Final = 200
MAX_SUMMARY_CHARS: Final = 6_000

#: Makes a text safe to post (``reply.public_reply`` with the gateway's folders).
Clean = Callable[[str], str]


_ZERO_WIDTH = "\u200b"
#: ``fixes #12`` in a commit or a pull request closes that issue on a merge. A
#: tag, an entity or any mark may stand between the two. The word is broken, not
#: the reference. ``(?>``: what stands between is read once, never a second way.
_CLOSES = re.compile(
    r"(?<![a-z])(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"
    r"(?=(?>(?:</?[a-z][a-z0-9]{0,9}(?:\s[^<>\n]{0,60})?/?>|&\#?[a-z0-9]{1,8};"
    r"|[^\w\#\uff03]|_){0,60})"
    r"(?:(?:[\w.-]{1,40}/[\w.-]{1,100})?[\#\uff03]\u200b?\d|gh-\d"
    r"|(?:https?://)?(?:www\.)?github\.com/))",
    re.IGNORECASE,
)
#: ``[skip ci]`` and what other services take for it: no check runs then.
_SKIPS = re.compile(
    r"\[(?!\u200b)(?=[^\[\]\n]{0,40}(?<![a-z])skip(?![a-z])[^\[\]\n]{0,40}\]"
    r"|\s*no[\s_-]*(?:ci|actions?)\s*\])"
    r"|(?<=skip)-(?=checks\s*:)"
    r"|(?<=\bno)_(?=ci\b)",
    re.IGNORECASE,
)


def _inert(text: str) -> str:
    """*text* with a zero-width space in every word a commit or a pull request acts on.

    A comment closes nothing and stops no check, so the cleaner leaves these alone.
    """
    text = _CLOSES.sub(lambda word: f"{word[0][0]}{_ZERO_WIDTH}{word[0][1:]}", text)
    return _SKIPS.sub(lambda start: f"{start[0]}{_ZERO_WIDTH}", text)


def pull_title(issue_title: str, number: int, *, clean: Clean) -> str:
    """The pull request's title: the issue's own, on one line."""
    title = " ".join(_inert(clean(" ".join(issue_title.split()))).split())
    if len(title) > MAX_TITLE_CHARS:
        title = f"{title[: MAX_TITLE_CHARS - 1].rstrip()}…"
    return title or f"Change requested in #{number}"


def commit_message(title: str, number: int) -> str:
    """*title* is the one :func:`pull_title` made."""
    return f"{_inert(title)}\n\nRequested in #{number}. Written by an AI agent.\n"


def pull_body(summary: str, number: int, check: CheckResult | None, *, clean: Clean) -> str:
    """The pull request's text: who asked, how the check ended, who wrote and approved it.

    The agent's *summary* comes last: whatever it leaves open hides nothing of that.
    """
    parts = [f"Requested in #{number}."]
    if check is not None:
        parts.append(_check_sentence(check))
    parts.append(
        "An AI agent wrote this change. The person who runs the agent approved it "
        "before it was published."
    )
    if said := cut(_inert(clean(summary)), MAX_SUMMARY_CHARS):
        parts += ["What the agent says about it:", said]
    return "\n\n".join(parts)


def _check_sentence(check: CheckResult) -> str:
    if check.state == CHECK_PASSED:
        return "The check that is set up for the agent passed."
    if check.state == CHECK_TIMED_OUT:
        return "The check that is set up for the agent did not end in time."
    if check.state == CHECK_NOT_STARTED:
        return "The check that is set up for the agent could not be started."
    if check.exit_code is None:
        return (
            "The check that is set up for the agent failed: it was stopped before it ended, "
            "as happens when it needs too much memory or disk."
        )
    return f"The check that is set up for the agent failed (exit {check.exit_code})."


def issue_reply(summary: str, *, clean: Clean) -> str:
    """What is said in the issue. :func:`with_pull_link` adds the link once there is one."""
    said = cut(clean(summary), MAX_SUMMARY_CHARS)
    return "\n\n".join(
        part for part in (said, "It is a draft: a person has to review and merge it.") if part
    )


def with_pull_link(reply: str, url: str, *, updated: bool) -> str:
    """The approved *reply* as it is posted: the pull request's address comes first."""
    return f"{'Updated' if updated else 'Opened'} a draft pull request: {url}\n\n{reply}"
