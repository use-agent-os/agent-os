"""Codex CLI backend: ``codex exec --json`` (and ``codex exec resume``).

Flags and config keys are those of Codex CLI 0.172. Codex cannot run without
its built-in tool surface the way Claude Code can: current models expose
tools through a code-mode ``exec`` tool, and ``apply_patch``, ``view_image``
and the collaboration tools stay listed whatever is disabled. So on top of
turning off every feature that can be turned off (shell, apps/connectors, web
search, plugins, hooks, ...), a run is pinned to ``sandbox_mode="read-only"``
with ``approval_policy="never"``: a built-in tool that writes or needs
approval is refused by Codex itself. The AgentOS tool bridge is the only MCP
server (``--ignore-user-config``) and its tools are pre-approved, because the
AgentOS engine is what gates them.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

from agentos.provider.types import ContentBlockImage, ModelInfo
from agentos.subscription_quota import observe_codex_event, observe_codex_session_soon

from ._util import as_dict
from .backend import (
    CliEvent,
    EventParser,
    Launch,
    RunRequest,
    SessionStarted,
    StepUsage,
    TextChunk,
    ThinkingChunk,
    ToolAnnounce,
    TurnFailed,
    TurnFinished,
    classify_cli_error,
)
from .process import build_child_env
from .settings import CliProviderSettings
from .tool_bridge import SERVER_NAME

PROVIDER_ID = "codex_cli"
BRIDGE_TOKEN_ENV = "AGENTOS_CLI_BRIDGE_TOKEN"
_KEEP_ENV = ("CODEX_HOME",)
_API_ENV = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")
_DROP_PREFIXES = ("OPENAI_", "CODEX_")
_EFFORTS = frozenset({"low", "medium", "high", "xhigh"})
# Feature flags switched off for a managed run. Given as ``features.<name>``
# config overrides, which a Codex that does not know a name ignores.
_DISABLED_FEATURES = (
    "apps",
    "shell_tool",
    "multi_agent",
    "image_generation",
    "goals",
    "plugins",
    "sleep_tool",
    "browser_use",
    "computer_use",
    "tool_suggest",
    "skill_search",
    "hooks",
    "memories",
)
_IMAGE_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
_RUNTIME_NOTE = (
    "\n\n# Runtime note\n"
    f"Use the `mcp__{SERVER_NAME}__*` tools you are given, including any for shell commands "
    "and files. Do not call Codex's own built-in tools (shell, file patches, web search, "
    f"sub-agents, connectors). This does not limit the `mcp__{SERVER_NAME}__*` tools."
)

_MODELS: tuple[tuple[str, str], ...] = (
    ("gpt-6.3-astra", "GPT-6.3 Astra"),
    ("gpt-6.2-sol", "GPT-6.2 Sol"),
    ("gpt-6.2-astra", "GPT-6.2 Astra"),
    ("gpt-6.1-terra", "GPT-6.1 Terra"),
    ("gpt-6-luna", "GPT-6 Luna"),
    ("gpt-5.6-luna", "GPT-5.6 Luna"),
)


def _toml(value: str) -> str:
    """A TOML basic string (JSON string escapes are a subset of TOML's)."""
    return json.dumps(value)


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


class CodexCliBackend:
    provider_id = PROVIDER_ID
    display_name = "Codex CLI"
    default_command = "codex"
    auth_status_args: tuple[str, ...] = ("login", "status")
    login_hint = "codex login"
    # Codex reads the tool list at start and ignores a change notification.
    refreshes_tools = False

    def build_launch(self, request: RunRequest) -> Launch:
        scratch = Path(request.scratch_dir)
        argv = [*request.command, "exec"]
        if request.resume_id:
            argv.append("resume")
        argv += ["--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"]
        if not request.persist_session and not request.resume_id:
            argv.append("--ephemeral")
        argv += ["-m", request.model]

        overrides: list[str] = [
            'approval_policy="never"',
            'sandbox_mode="read-only"',
            'web_search="disabled"',
            "include_environment_context=false",
            "include_apps_instructions=false",
            "include_permissions_instructions=false",
            "project_doc_max_bytes=0",
        ]
        overrides += [f"features.{name}=false" for name in _DISABLED_FEATURES]
        if request.system_prompt:
            # Replaces Codex's base instructions; exec has no flag for it.
            prompt_file = scratch / "instructions.md"
            _write_private(prompt_file, (request.system_prompt + _RUNTIME_NOTE).encode("utf-8"))
            overrides.append(f"model_instructions_file={_toml(str(prompt_file))}")
        if request.effort in _EFFORTS:
            overrides.append(f"model_reasoning_effort={_toml(request.effort)}")
        extra_env: dict[str, str] = {}
        if request.bridge_url:
            server = f"mcp_servers.{SERVER_NAME}"
            # A tool call waits on the engine (and maybe on an approval).
            tool_timeout = int(request.tool_wait_timeout_s + 300)
            overrides += [
                f"{server}.url={_toml(request.bridge_url)}",
                f"{server}.bearer_token_env_var={_toml(BRIDGE_TOKEN_ENV)}",
                f"{server}.tool_timeout_sec={tool_timeout}",
                f"{server}.startup_timeout_sec=60",
                f'{server}.default_tools_approval_mode="approve"',
            ]
            extra_env[BRIDGE_TOKEN_ENV] = request.bridge_token
        for override in overrides:
            argv += ["-c", override]

        for index, block in enumerate(request.attachments):
            if not isinstance(block, ContentBlockImage) or block.source_type != "base64":
                continue
            try:
                data = base64.b64decode(block.data, validate=False)
            except ValueError:
                continue
            image = scratch / f"image-{index}{_IMAGE_SUFFIXES.get(block.media_type, '.png')}"
            _write_private(image, data)
            argv += ["-i", str(image)]

        argv += list(request.settings.extra_args)
        # ``--`` ends the options: ``-i`` takes several values and would
        # otherwise swallow the positionals.
        argv.append("--")
        if request.resume_id:
            argv.append(request.resume_id)
        argv.append("-")  # prompt on stdin

        return Launch(
            argv=argv,
            env=self.child_env(request.settings, extra_env),
            stdin=request.prompt_text.encode("utf-8"),
            native_id=request.resume_id,
        )

    def child_env(
        self, settings: CliProviderSettings, extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        return build_child_env(
            keep=(*_KEEP_ENV, *(_API_ENV if settings.allow_api_key_env else ())),
            drop_prefixes=_DROP_PREFIXES,
            extra=extra,
        )

    def new_parser(self) -> EventParser:
        return CodexJsonParser()

    def session_missing(self, text: str) -> bool:
        lowered = (text or "").lower()
        return (
            "no rollout found" in lowered
            or "no session found" in lowered
            or "session not found" in lowered
            or "thread not found" in lowered
        )

    def models(self) -> list[ModelInfo]:
        return [
            ModelInfo(
                provider=PROVIDER_ID,
                model_id=model_id,
                display_name=name,
                supports_reasoning=True,
                supports_vision=True,
            )
            for model_id, name in _MODELS
        ]


class CodexJsonParser:
    """Parses ``codex exec --json`` events.

    Codex prints whole items, not deltas: an ``agent_message`` becomes one
    text chunk, a ``reasoning`` item one thinking chunk. Usage arrives once,
    on ``turn.completed``, summed over every model request of the turn.
    """

    def __init__(self) -> None:
        self._thread_id = ""
        self._last_error = ""
        self._emitted: set[str] = set()

    def feed(self, event: dict[str, Any]) -> list[CliEvent]:
        kind = event.get("type")
        if kind in {"turn.completed", "turn.failed"}:
            # The subscription windows Codex wrote into the session file
            # (``usage.quota``); an ephemeral run keeps none.
            observe_codex_session_soon(self._thread_id)
        if "rate_limits" in event:
            observe_codex_event(event)
        if kind == "thread.started" and isinstance(event.get("thread_id"), str):
            self._thread_id = event["thread_id"]
            return [SessionStarted(native_id=self._thread_id)]
        if kind in {"item.started", "item.updated", "item.completed"}:
            item = event.get("item")
            return self._item(str(kind), item) if isinstance(item, dict) else []
        if kind == "turn.completed":
            usage = as_dict(event.get("usage"))

            def count(key: str) -> int:
                value = usage.get(key)
                return int(value) if isinstance(value, int | float) else 0

            return [
                TurnFinished(
                    usage=StepUsage(
                        input_tokens=count("input_tokens"),
                        output_tokens=count("output_tokens"),
                        cached_tokens=count("cached_input_tokens"),
                        cache_write_tokens=count("cache_write_input_tokens"),
                        reasoning_tokens=count("reasoning_output_tokens"),
                    ),
                    native_id=self._thread_id,
                )
            ]
        if kind == "turn.failed":
            error = event.get("error")
            message = str(error.get("message") or "") if isinstance(error, dict) else ""
            message = message or self._last_error or "the Codex turn failed"
            return [TurnFailed(message=message, code=classify_cli_error(message))]
        if kind == "error":
            # Also printed for a retried stream error; fatal only when the
            # turn then fails or the process exits.
            self._last_error = str(event.get("message") or "")
        return []

    @property
    def last_error(self) -> str:
        return self._last_error

    def _item(self, kind: str, item: dict[str, Any]) -> list[CliEvent]:
        item_type = item.get("type")
        item_id = str(item.get("id") or "")
        if item_type == "mcp_tool_call":
            if kind != "item.started" or item.get("server") != SERVER_NAME:
                return []
            arguments = item.get("arguments")
            return [
                ToolAnnounce(
                    name=str(item.get("tool") or ""),
                    arguments=arguments if isinstance(arguments, dict) else {},
                )
            ]
        if kind != "item.completed" or (item_id and item_id in self._emitted):
            return []
        text = str(item.get("text") or "")
        if not text:
            return []
        if item_type == "agent_message":
            self._emitted.add(item_id)
            return [TextChunk(text=text, new_block=True)]
        if item_type == "reasoning":
            self._emitted.add(item_id)
            return [ThinkingChunk(text=text + "\n")]
        return []
