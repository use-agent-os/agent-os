"""``CliProvider``: an installed, logged-in vendor CLI as an LLM provider.

The CLI is the model of the AgentOS agent, not a sub-agent: it gets the
agent's system prompt and tools, and every tool call it makes comes back to
the engine as an ordinary ``tool_use`` stop (see :mod:`.runs`). AgentOS never
reads the CLI's credentials; it only starts the binary the user logged in.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path

import structlog

from agentos.provider.protocol import ProviderMetadata
from agentos.provider.types import (
    ChatConfig,
    ErrorEvent,
    Message,
    ModelInfo,
    StreamEvent,
    ToolDefinition,
)

from .backend import CODE_BINARY_MISSING, CODE_ERROR, CliBackend, RunRequest
from .claude import ClaudeCliBackend
from .codex import CodexCliBackend
from .prompting import build_prompt, trailing_tool_results
from .runs import LiveRun, ResumeUnavailableError, find_run_for_results, run_for_session
from .sessions import SessionBindingStore, default_store, make_binding, match_binding
from .settings import CliProviderSettings, settings_for

_log = structlog.get_logger("agentos.provider.cli")

_BACKENDS: dict[str, type[CliBackend]] = {
    ClaudeCliBackend.provider_id: ClaudeCliBackend,
    CodexCliBackend.provider_id: CodexCliBackend,
}
CLI_PROVIDER_IDS: frozenset[str] = frozenset(_BACKENDS)

# ThinkingLevel value -> CLI reasoning effort. ``adaptive`` and ``off`` leave
# the CLI on its own default.
_EFFORT_BY_LEVEL = {
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
}


def backend_for(provider_id: str) -> CliBackend:
    try:
        return _BACKENDS[provider_id]()
    except KeyError as exc:
        raise ValueError(f"not a CLI provider: {provider_id!r}") from exc


def tools_fixed_for_turn(provider_id: str) -> bool:
    """True when *provider_id* runs a CLI that cannot take a new tool mid-turn.

    Such a CLI reads the tool list when it starts and never again, so a tool
    ``tool_search`` loads during the turn would be refused as unknown. The
    engine gives it every tool up front instead.
    """
    factory = _BACKENDS.get(str(provider_id or "").strip().lower())
    return factory is not None and not factory().refreshes_tools


def resolve_command(backend: CliBackend, settings: CliProviderSettings) -> str | None:
    """Absolute path of the CLI binary, or ``None`` when it is not installed."""
    command = settings.command or backend.default_command
    expanded = os.path.expanduser(command)
    return shutil.which(expanded)


def workdir() -> Path:
    """The directory CLIs run in: empty, AgentOS-owned, the same every turn.

    The CLI's own tools are off, so it has no use for the agent's workspace;
    an empty directory keeps it from loading project instruction files
    (``CLAUDE.md``, ``AGENTS.md``) into a prompt AgentOS already built, and
    keeps native sessions resumable whatever the workspace.
    """
    from agentos.paths import state_dir

    path = state_dir("provider_cli", "workdir")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _effort(config: ChatConfig) -> str:
    if not config.thinking:
        return ""
    level = getattr(config.thinking_level, "value", config.thinking_level)
    return _EFFORT_BY_LEVEL.get(str(level or "").lower(), "")


@dataclass
class _Plan:
    """How one new run starts: which session, which messages to send."""

    resume_id: str
    unseen: list[Message]


class CliProvider:
    """Runs AgentOS turns on a vendor CLI (``claude_cli`` / ``codex_cli``)."""

    def __init__(
        self,
        provider_id: str,
        model: str,
        *,
        settings: CliProviderSettings | None = None,
        store: SessionBindingStore | None = None,
        workdir: str | None = None,
        argv_prefix: list[str] | None = None,
    ) -> None:
        self._backend = backend_for(provider_id)
        self.provider_name = provider_id
        self.provider_kind = provider_id
        self.model = model
        self._settings = settings
        self._store = store
        self._workdir = workdir
        # Replaces the resolved binary, for embedders and tests that run the
        # CLI through a wrapper (``[interpreter, script]``).
        self._argv_prefix = list(argv_prefix) if argv_prefix else None

    def provider_metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            provider_name=self.provider_name,
            provider_kind=self.provider_kind,
            model=self.model,
        )

    async def list_models(self) -> list[ModelInfo]:
        return self._backend.models()

    def _resolved_settings(self) -> CliProviderSettings:
        return self._settings or settings_for(self.provider_name)

    def _resolved_store(self) -> SessionBindingStore:
        if self._store is None:
            self._store = default_store()
        return self._store

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: ChatConfig | None = None,
    ) -> AsyncIterator[StreamEvent]:
        cfg = config or ChatConfig()
        run: LiveRun | None = None
        try:
            results, note = trailing_tool_results(messages)
            run = (
                find_run_for_results(set(results), provider_id=self.provider_name, model=self.model)
                if results
                else None
            )
            if run is not None:
                # The engine is back with the results of a parked run.
                run.set_tools(tools)
                run.deliver(results, note)
                async with aclosing(
                    run.stream(client_managed_tools=cfg.client_managed_tools)
                ) as events:
                    async for event in events:
                        yield event
                self._remember(run, messages)
            else:
                async with aclosing(self._new_run(messages, tools, cfg)) as events:
                    async for event in events:
                        yield event
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the protocol reports failures as events
            _log.warning("cli_provider.failed", provider=self.provider_name, error=str(exc))
            yield ErrorEvent(
                message=f"{self._backend.display_name} provider failed: {exc}", code=CODE_ERROR
            )
        finally:
            # A stream closed anywhere but at a tool stop has no future.
            if run is not None and not run.parked and not run.closed:
                await run.close("stream_closed")

    async def _new_run(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        cfg: ChatConfig,
    ) -> AsyncGenerator[StreamEvent, None]:
        settings = self._resolved_settings()
        session_key = cfg.session_key or ""
        command = self._argv_prefix
        if command is None:
            path = resolve_command(self._backend, settings)
            command = [path] if path else None
        if command is None:
            wanted = settings.command or self._backend.default_command
            yield ErrorEvent(
                message=(
                    f"{self._backend.display_name} is not installed: `{wanted}` was not found "
                    "on PATH. Install it, or set [cli_providers."
                    f"{self.provider_name}].command to its path."
                ),
                code=CODE_BINARY_MISSING,
            )
            return

        if session_key:
            stale = run_for_session(session_key)
            if stale is not None:
                # The turn that parked it never came back for it.
                await stale.close("superseded")

        plan = self._plan(messages, session_key)
        if plan.resume_id:
            # The binding is spent: it is written again when this run ends
            # cleanly. A run that fails, is cancelled or is reaped may leave
            # the native session mid-turn, and that must not be resumed.
            self._resolved_store().drop(self.provider_name, session_key)
        for attempt in (1, 2):
            try:
                run = await self._start(command, settings, session_key, plan, tools, cfg)
            except OSError as exc:
                yield ErrorEvent(
                    message=f"{self._backend.display_name} could not be started: {exc}",
                    code=CODE_BINARY_MISSING,
                )
                return
            try:
                async with aclosing(
                    run.stream(client_managed_tools=cfg.client_managed_tools)
                ) as events:
                    async for event in events:
                        yield event
            except ResumeUnavailableError:
                if attempt == 2 or not plan.resume_id:
                    raise
                _log.info("cli_provider.resume_unavailable", provider=self.provider_name)
                plan = _Plan(resume_id="", unseen=messages)
                continue
            finally:
                if not run.parked and not run.closed:
                    await run.close("stream_closed")
            self._remember(run, messages)
            return

    def _plan(self, messages: list[Message], session_key: str) -> _Plan:
        if session_key:
            binding = self._resolved_store().get(self.provider_name, session_key)
            if binding is not None:
                start = match_binding(binding, messages, model=self.model)
                if start is not None:
                    return _Plan(resume_id=binding.native_id, unseen=messages[start:])
        return _Plan(resume_id="", unseen=messages)

    async def _start(
        self,
        command: list[str],
        settings: CliProviderSettings,
        session_key: str,
        plan: _Plan,
        tools: list[ToolDefinition] | None,
        cfg: ChatConfig,
    ) -> LiveRun:
        scratch = tempfile.mkdtemp(prefix="agentos-cli-")
        resumed = bool(plan.resume_id)
        run = LiveRun(
            backend=self._backend,
            session_key=session_key,
            model=self.model,
            resumed=resumed,
            no_output_timeout_s=(
                settings.resume_timeout_s if resumed else settings.fresh_timeout_s
            ),
            tool_wait_timeout_s=settings.tool_wait_timeout_s,
            scratch_dir=scratch,
        )
        try:
            bridge = await run.open_bridge(tools)
            # A resumed session is missing only the new input; a new one is
            # given the transcript, bounded. A resumed one may still be
            # missing more than one message (another provider answered a
            # turn in between), which is rendered the same way.
            prompt_text, attachments = build_prompt(
                plan.unseen, max_chars=settings.reseed_max_chars
            )
            request = RunRequest(
                model=self.model,
                system_prompt=cfg.system or "",
                prompt_text=prompt_text,
                attachments=attachments,
                settings=settings,
                command=command,
                scratch_dir=scratch,
                resume_id=plan.resume_id,
                persist_session=bool(session_key),
                effort=_effort(cfg),
                bridge_url=bridge.url if bridge else "",
                bridge_token=bridge.token if bridge else "",
                tool_wait_timeout_s=settings.tool_wait_timeout_s,
            )
            launch = self._backend.build_launch(request)
            await run.launch(launch, cwd=self._workdir or str(workdir()))
        except BaseException:
            await run.close("start_failed")
            raise
        return run

    def _remember(self, run: LiveRun, messages: list[Message]) -> None:
        """Bind the finished run's native session to this conversation."""
        if not (run.finished and run.session_key and run.native_id):
            return
        self._resolved_store().put(
            make_binding(
                provider_id=self.provider_name,
                session_key=run.session_key,
                native_id=run.native_id,
                model=self.model,
                messages=messages,
                reply_text=run.reply_text,
            )
        )
