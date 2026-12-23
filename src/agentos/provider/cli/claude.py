"""Claude Code CLI backend: ``claude -p`` with stream-json in and out.

Flags are those of Claude Code 2.1. The CLI runs with its built-in tools off
(``--tools ""``), no user/project/local settings (``--setting-sources ""``),
only the AgentOS tool bridge as MCP server (``--strict-mcp-config``) and a
permission mode that denies whatever is not the bridge (``dontAsk`` plus
``--allowedTools mcp__agentos__*``).
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from agentos.provider.types import ContentBlockDocument, ContentBlockImage, ModelInfo
from agentos.subscription_quota import observe_claude_line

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

PROVIDER_ID = "claude_cli"
_TOOL_PREFIX = f"mcp__{SERVER_NAME}__"
# The CLI's own login survives the scrub; everything else Claude-specific in
# the gateway's environment (it may itself run under Claude Code) does not.
_KEEP_ENV = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN")
_API_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")
_DROP_PREFIXES = ("ANTHROPIC_", "CLAUDE_CODE_", "CLAUDE_")
_DROP_ENV = ("CLAUDECODE",)
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})

_MODELS: tuple[tuple[str, str], ...] = (
    ("sonnet", "Claude Sonnet (latest)"),
    ("opus", "Claude Opus (latest)"),
    ("haiku", "Claude Haiku (latest)"),
    ("fable", "Claude Fable (latest)"),
)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


class ClaudeCliBackend:
    provider_id = PROVIDER_ID
    display_name = "Claude Code"
    default_command = "claude"
    auth_status_args: tuple[str, ...] = ("auth", "status")
    login_hint = "claude auth login"
    refreshes_tools = True

    def build_launch(self, request: RunRequest) -> Launch:
        scratch = Path(request.scratch_dir)
        argv = [
            *request.command,
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--model",
            request.model,
            "--tools",
            "",
            "--strict-mcp-config",
            "--setting-sources",
            "",
            "--disable-slash-commands",
            "--permission-mode",
            "dontAsk",
        ]
        if request.system_prompt:
            prompt_file = scratch / "system-prompt.md"
            _write_private(prompt_file, request.system_prompt)
            # The CLI would otherwise keep replaying the first turn's prompt.
            argv += ["--system-prompt-file", str(prompt_file), "--system-prompt-snapshot", "off"]
        extra_env = {}
        if request.bridge_url:
            # A tool call waits on the engine (and maybe on an approval). The CLI
            # has two limits: MCP_TOOL_TIMEOUT for the whole call, and an idle
            # one (5 minutes without a result or progress), which the per-server
            # "timeout" raises for this server alone.
            timeout_ms = int((request.tool_wait_timeout_s + 300) * 1000)
            mcp_file = scratch / "mcp.json"
            _write_private(
                mcp_file,
                json.dumps(
                    {
                        "mcpServers": {
                            SERVER_NAME: {
                                "type": "http",
                                "url": request.bridge_url,
                                "headers": {"Authorization": f"Bearer {request.bridge_token}"},
                                "timeout": timeout_ms,
                            }
                        }
                    }
                ),
            )
            argv += ["--mcp-config", str(mcp_file), "--allowedTools", f"{_TOOL_PREFIX}*"]
            extra_env = {"MCP_TOOL_TIMEOUT": str(timeout_ms), "MCP_TIMEOUT": "60000"}

        native_id = ""
        if request.resume_id:
            argv += ["--resume", request.resume_id]
            native_id = request.resume_id
        elif request.persist_session:
            native_id = str(uuid.uuid4())
            argv += ["--session-id", native_id]
        else:
            argv.append("--no-session-persistence")
        if request.effort in _EFFORTS:
            argv += ["--effort", request.effort]
        argv += list(request.settings.extra_args)

        env = self.child_env(request.settings, extra_env)
        return Launch(argv=argv, env=env, stdin=self._stdin(request), native_id=native_id)

    def child_env(
        self, settings: CliProviderSettings, extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        return build_child_env(
            keep=(*_KEEP_ENV, *(_API_ENV if settings.allow_api_key_env else ())),
            drop=_DROP_ENV,
            drop_prefixes=_DROP_PREFIXES,
            extra=extra,
        )

    @staticmethod
    def _stdin(request: RunRequest) -> bytes:
        content: list[dict[str, Any]] = []
        for block in request.attachments:
            if isinstance(block, ContentBlockImage):
                source: dict[str, Any] = (
                    {"type": "url", "url": block.data}
                    if block.source_type == "url"
                    else {"type": "base64", "media_type": block.media_type, "data": block.data}
                )
                content.append({"type": "image", "source": source})
            elif isinstance(block, ContentBlockDocument):
                content.append(
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": block.media_type,
                            "data": block.data,
                        },
                    }
                )
        content.append({"type": "text", "text": request.prompt_text})
        message = {"type": "user", "message": {"role": "user", "content": content}}
        return (json.dumps(message) + "\n").encode("utf-8")

    def new_parser(self) -> EventParser:
        return ClaudeStreamParser()

    def session_missing(self, text: str) -> bool:
        lowered = (text or "").lower()
        return "no conversation found" in lowered or "session not found" in lowered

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


def _usage(raw: Any, model: str = "") -> StepUsage:
    usage = as_dict(raw)

    def count(key: str) -> int:
        value = usage.get(key)
        return int(value) if isinstance(value, int | float) else 0

    cached = count("cache_read_input_tokens")
    written = count("cache_creation_input_tokens")
    details = usage.get("output_tokens_details")
    reasoning = details.get("thinking_tokens") if isinstance(details, dict) else 0
    return StepUsage(
        input_tokens=count("input_tokens") + cached + written,
        output_tokens=count("output_tokens"),
        cached_tokens=cached,
        cache_write_tokens=written,
        reasoning_tokens=int(reasoning) if isinstance(reasoning, int | float) else 0,
        model=model,
    )


class ClaudeStreamParser:
    """Parses ``--output-format stream-json --include-partial-messages``.

    Text and thinking come from the partial ``stream_event`` deltas; when a
    message arrives without them (an older CLI, or partials off) the complete
    ``assistant`` snapshot is used instead. Usage is reported once per model
    response, from its ``message_delta``.
    """

    def __init__(self) -> None:
        self._model = ""
        self._message_id = ""
        self._message_usage: dict[str, Any] = {}
        self._tool_ids: list[str] = []
        # Message ids whose content was already emitted from partials.
        self._streamed: set[str] = set()
        self._usage_reported = False
        self._text_open = False

    def feed(self, event: dict[str, Any]) -> list[CliEvent]:
        kind = event.get("type")
        if kind == "system":
            if event.get("subtype") == "init" and isinstance(event.get("session_id"), str):
                self._model = str(event.get("model") or "")
                return [SessionStarted(native_id=event["session_id"])]
            return []
        if event.get("parent_tool_use_id"):
            return []  # a sub-agent's stream, not the conversation's
        if kind == "stream_event":
            inner = event.get("event")
            return self._stream_event(inner) if isinstance(inner, dict) else []
        if kind == "assistant":
            message = event.get("message")
            return self._assistant(message) if isinstance(message, dict) else []
        if kind == "result":
            return [self._result(event)]
        if kind == "rate_limit_event":
            # The account's subscription windows (``usage.quota``).
            observe_claude_line(event)
        return []

    def _stream_event(self, inner: dict[str, Any]) -> list[CliEvent]:
        kind = inner.get("type")
        if kind == "message_start":
            message = as_dict(inner.get("message"))
            self._message_id = str(message.get("id") or "")
            self._model = str(message.get("model") or self._model)
            self._message_usage = dict(message.get("usage") or {})
            self._tool_ids = []
            self._text_open = False
            if self._message_id:
                self._streamed.add(self._message_id)
            return []
        if kind == "content_block_start":
            block = as_dict(inner.get("content_block"))
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                self._tool_ids.append(block["id"])
            elif block.get("type") == "text":
                text = str(block.get("text") or "")
                self._text_open = not text
                return [TextChunk(text=text, new_block=True)] if text else []
            return []
        if kind == "content_block_delta":
            delta = as_dict(inner.get("delta"))
            if delta.get("type") == "text_delta" and delta.get("text"):
                new_block, self._text_open = self._text_open, False
                return [TextChunk(text=str(delta["text"]), new_block=new_block)]
            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                return [ThinkingChunk(text=str(delta["thinking"]))]
            return []
        if kind == "message_delta":
            self._message_usage.update(inner.get("usage") or {})
            events: list[CliEvent] = [_usage(self._message_usage, self._model)]
            self._usage_reported = True
            delta = as_dict(inner.get("delta"))
            if delta.get("stop_reason") == "tool_use":
                events.extend(ToolAnnounce(native_id=tool_id) for tool_id in self._tool_ids)
            return events
        return []

    def _assistant(self, message: dict[str, Any]) -> list[CliEvent]:
        if str(message.get("id") or "") in self._streamed:
            return []
        events: list[CliEvent] = []
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text"):
                events.append(TextChunk(text=str(block["text"]), new_block=True))
            elif block.get("type") == "thinking" and block.get("thinking"):
                events.append(ThinkingChunk(text=str(block["thinking"])))
            elif block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                events.append(ToolAnnounce(native_id=block["id"]))
        return events

    def _result(self, event: dict[str, Any]) -> CliEvent:
        if event.get("is_error"):
            parts = [event.get("result")]
            errors = event.get("errors")
            if isinstance(errors, list):
                parts.extend(errors)
            message = "; ".join(str(part) for part in parts if part) or str(
                event.get("subtype") or "the CLI reported an error"
            )
            return TurnFailed(message=message, code=classify_cli_error(message))
        usage = None if self._usage_reported else _usage(event.get("usage"), self._model)
        return TurnFinished(
            stop_reason=str(event.get("stop_reason") or "end_turn"),
            usage=usage,
            native_id=str(event.get("session_id") or ""),
        )
