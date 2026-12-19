"""What a subscription CLI backend provides, and the events it parses to.

A backend turns one run request into an argv, an environment and a stdin
payload, and turns the CLI's stdout lines into :data:`CliEvent` values. The
run loop (:mod:`agentos.provider.cli.runs`) is dialect-free: adding a CLI
means adding a backend, nothing else.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from agentos.provider.types import ContentBlockDocument, ContentBlockImage, ModelInfo

from .settings import CliProviderSettings

# ErrorEvent codes of the CLI providers. ``agentos.provider.failures`` maps
# each (but the generic ``cli_error``, classified by its message) onto a
# failure kind, so retry and failover treat a CLI like any provider.
CODE_BINARY_MISSING = "cli_binary_missing"
CODE_NOT_LOGGED_IN = "cli_not_logged_in"
CODE_USAGE_LIMIT = "cli_usage_limit"
CODE_MODEL_NOT_FOUND = "cli_model_not_found"
CODE_OVERLOADED = "cli_overloaded"
CODE_TIMEOUT = "cli_timeout"
CODE_PROTOCOL = "cli_protocol_error"
CODE_ERROR = "cli_error"

_AUTH_MARKERS = (
    "not logged in",
    "please run /login",
    "run /login",
    "login required",
    "please log in",
    "codex login",
    "claude auth login",
    "invalid api key",
    "authentication_error",
    "authentication failed",
    "oauth token has expired",
    "token has expired",
    "unauthorized",
)
_LIMIT_MARKERS = (
    "usage limit",
    "rate limit",
    "rate_limit",
    "limit reached",
    "hit your limit",
    "quota",
    "too many requests",
)
_MODEL_MARKERS = (
    "model not found",
    "invalid model",
    "unknown model",
    "model is not supported",
    "model_not_found",
    "not_found_error",
    "does not exist or you do not have access",
    "issue with the selected model",
)
_OVERLOAD_MARKERS = ("overloaded", "service unavailable", "server_error")
# HTTP statuses a CLI quotes from its API, matched as whole numbers.
_STATUS_CODES = (
    (re.compile(r"\b401\b"), CODE_NOT_LOGGED_IN),
    (re.compile(r"\b429\b"), CODE_USAGE_LIMIT),
    (re.compile(r"\b(?:503|529)\b"), CODE_OVERLOADED),
)


def classify_cli_error(text: str) -> str:
    """Pick the error code for a CLI's own failure message."""
    lowered = (text or "").lower()
    if any(marker in lowered for marker in _AUTH_MARKERS):
        return CODE_NOT_LOGGED_IN
    if any(marker in lowered for marker in _LIMIT_MARKERS):
        return CODE_USAGE_LIMIT
    if any(marker in lowered for marker in _MODEL_MARKERS):
        return CODE_MODEL_NOT_FOUND
    if any(marker in lowered for marker in _OVERLOAD_MARKERS):
        return CODE_OVERLOADED
    for pattern, code in _STATUS_CODES:
        if pattern.search(lowered):
            return code
    return CODE_ERROR


# ---------------------------------------------------------------------------
# Parsed events
# ---------------------------------------------------------------------------


@dataclass
class TextChunk:
    text: str
    # First chunk of a new message block: separated from earlier text of the
    # same step by a blank line.
    new_block: bool = False


@dataclass
class ThinkingChunk:
    text: str


@dataclass
class ToolAnnounce:
    """The CLI's output stream has reached a tool call.

    Tool calls themselves come from the tool bridge; this only says "every
    line before that call has been read", so the run loop can stop for the
    call without waiting to see whether more output precedes it. Matched to
    a bridge call by ``native_id`` when the CLI has one, else by name and
    arguments.
    """

    native_id: str = ""
    name: str = ""
    arguments: dict[str, Any] | None = None


@dataclass
class SessionStarted:
    native_id: str


@dataclass
class StepUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    model: str = ""


@dataclass
class TurnFinished:
    stop_reason: str = "end_turn"
    # Usage not already reported through ``StepUsage`` events.
    usage: StepUsage | None = None
    native_id: str = ""


@dataclass
class TurnFailed:
    message: str
    code: str = CODE_ERROR


CliEvent = (
    TextChunk
    | ThinkingChunk
    | ToolAnnounce
    | SessionStarted
    | StepUsage
    | TurnFinished
    | TurnFailed
)


class EventParser(Protocol):
    def feed(self, event: dict[str, Any]) -> list[CliEvent]:
        """Translate one decoded stdout line."""
        ...


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------


@dataclass
class RunRequest:
    """Everything a backend needs to start one run."""

    model: str
    system_prompt: str
    prompt_text: str
    attachments: list[ContentBlockImage | ContentBlockDocument]
    settings: CliProviderSettings
    # The CLI's argv prefix: normally just the resolved binary.
    command: list[str]
    # Private per-run directory for prompt, config and attachment files.
    scratch_dir: str
    # Native session to continue, or ``""`` for a new one.
    resume_id: str = ""
    # False for one-shot calls: the CLI keeps no session on disk.
    persist_session: bool = True
    effort: str = ""
    # Tool bridge endpoint; empty when the call offers no tools.
    bridge_url: str = ""
    bridge_token: str = ""
    tool_wait_timeout_s: float = 1800.0


@dataclass
class Launch:
    argv: list[str]
    env: dict[str, str]
    stdin: bytes = b""
    # Native session id known before the CLI reports one.
    native_id: str = ""


class CliBackend(Protocol):
    provider_id: str
    display_name: str
    default_command: str
    # ``<command> <args>`` that exits 0 only when the CLI is logged in.
    auth_status_args: tuple[str, ...]
    login_hint: str
    # Whether the CLI reads the tool list again when told it changed. One that
    # does not is given every tool up front (``tools_fixed_for_turn``).
    refreshes_tools: bool

    def child_env(
        self, settings: CliProviderSettings, extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        """The gateway's environment minus credentials, for this CLI."""
        ...

    def build_launch(self, request: RunRequest) -> Launch: ...

    def new_parser(self) -> EventParser: ...

    def session_missing(self, text: str) -> bool:
        """True when ``text`` says the native session to resume is gone."""
        ...

    def models(self) -> list[ModelInfo]: ...
