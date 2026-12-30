"""``[work]``: answering GitHub mentions as tickets. Off until the owner sets it up."""

from __future__ import annotations

import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


class GitHubUser(BaseModel):
    """An allowed person. ``id`` is what counts; ``login`` is for the reader of the config."""

    model_config = ConfigDict(extra="forbid")

    id: int = Field(ge=1)
    login: str = ""


class GitHubWorkConfig(BaseModel):
    """``[work.github]``: one repository, read with the agent's own GitHub account."""

    model_config = ConfigDict(extra="forbid")

    #: ``owner/name``.
    repo: str | None = None
    #: The folder ``gh`` keeps the agent account's login in (``GH_CONFIG_DIR``).
    gh_config_dir: str | None = None
    #: The agent account's numeric id. Nothing is read or posted while ``gh`` is
    #: signed in as any other account.
    account_id: int | None = Field(default=None, ge=1)
    poll_seconds: int = Field(default=60, ge=15, le=3600)
    allowed_users: list[GitHubUser] = Field(default_factory=list)

    @field_validator("repo")
    @classmethod
    def _owner_and_name(cls, value: str | None) -> str | None:
        text = (value or "").strip()
        if not text:
            return None
        if not _REPO.fullmatch(text) or text.endswith("/.") or text.endswith("/.."):
            raise ValueError("work.github.repo is owner/name")
        return text


class WorkChangeConfig(BaseModel):
    """``[work.change]``: changing code on request.

    Without effect as long as ``agentos.work.change.CHANGES_AVAILABLE`` is false.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    #: Who may ask for a change. Each of them must also be in
    #: ``[work.github] allowed_users``: that list alone lets nobody ask for one.
    allowed_users: list[GitHubUser] = Field(default_factory=list)
    #: The check that runs on a finished change, as a list of arguments. Only
    #: ever from here: never from the repository or a comment.
    check_command: list[str] = Field(default_factory=list)
    #: Folders the check may read besides the change itself, by absolute path.
    check_read_paths: list[str] = Field(default_factory=list)
    check_timeout_minutes: int = Field(default=10, ge=1, le=60)
    #: How long the turn that writes a change may take.
    run_timeout_minutes: int = Field(default=20, ge=5, le=60)
    #: Requests for a change accepted in any 24 hours, besides
    #: ``[work] max_runs_per_day``.
    max_runs_per_day: int = Field(default=5, ge=1, le=100)
    #: A larger change is not offered for review.
    max_diff_kb: int = Field(default=256, ge=16, le=512)

    @field_validator("check_command")
    @classmethod
    def _arguments(cls, value: list[str]) -> list[str]:
        if value and not value[0].strip():
            raise ValueError("work.change.check_command starts with the program to run")
        if any("\0" in argument for argument in value):
            raise ValueError("work.change.check_command has a character no argument can hold")
        return value

    @field_validator("check_read_paths")
    @classmethod
    def _absolute(cls, value: list[str]) -> list[str]:
        for path in value:
            absolute = PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()
            if not absolute or "\0" in path:
                raise ValueError("work.change.check_read_paths are absolute folders")
        return value


class WorkConfig(BaseModel):
    """``[work]``. Read once at start: a change needs a gateway restart."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    #: What happens with a comment by an allowed person that does not mention
    #: the agent: ``observe`` records that it would be accepted, ``off`` does not.
    accept_mode: Literal["off", "observe"] = "observe"
    #: The agent that answers. It needs an agent of its own, never ``main``.
    agent_id: str | None = None
    #: Mentions accepted in any 24 hours; more are refused.
    max_runs_per_day: int = Field(default=20, ge=1, le=500)
    github: GitHubWorkConfig = Field(default_factory=GitHubWorkConfig)
    change: WorkChangeConfig = Field(default_factory=WorkChangeConfig)
