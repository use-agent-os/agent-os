"""Live CLI runs: one process, its tool bridge, and the calls parked on it.

A run lives for one AgentOS turn. ``LiveRun.stream()`` is consumed once per
engine model step: it yields the CLI's output until the CLI calls a tool,
then ends the step with ``stop_reason="tool_use"`` while the process stays
alive, blocked on the bridge. The engine runs the tool and calls the provider
again; the result is delivered to the parked call and ``stream()`` picks up
where it stopped. For client-managed calls the turn ends at the call,
so the run closes without waiting for a result.

Tool calls are taken from the bridge, not from the CLI's output: a call
exists for the engine only if the CLI really asked the bridge for it, and a
result can only go back to the request that asked. The output stream is used
for ordering (:class:`~agentos.provider.cli.backend.ToolAnnounce`): once it
shows the call, everything the model said before it has been read.

Runs that nobody comes back to are reaped: when the stream is closed before
a tool stop, when a parked call waits longer than ``tool_wait_timeout_s``,
when the same AgentOS session starts another run, and at gateway shutdown.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import shutil
import time
from collections.abc import AsyncGenerator
from typing import Any

import structlog

from agentos.provider.types import (
    DoneEvent,
    ErrorEvent,
    ProviderHeartbeatEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ToolDefinition,
    ToolUseDeltaEvent,
    ToolUseEndEvent,
    ToolUseStartEvent,
)

from .backend import (
    CODE_ERROR,
    CODE_PROTOCOL,
    CODE_TIMEOUT,
    CliBackend,
    EventParser,
    Launch,
    SessionStarted,
    StepUsage,
    TextChunk,
    ThinkingChunk,
    ToolAnnounce,
    TurnFailed,
    TurnFinished,
    classify_cli_error,
)
from .process import CliProcess, OutputLimitError, kill_all_now
from .tool_bridge import BridgeCall, BridgeResult, ToolBridge, error_result

_log = structlog.get_logger("agentos.provider.cli.runs")

HEARTBEAT_INTERVAL_S = 15.0
# How long a bridge call may wait for the output stream to show it before the
# step stops for it anyway.
TOOL_SETTLE_S = 1.0
_EXIT_WAIT_S = 5.0
_ERROR_MESSAGE_CHARS = 2000


def _now() -> float:
    """Monotonic clock of the watchdog and the settle window (patched in tests)."""
    return time.monotonic()


class ResumeUnavailableError(Exception):
    """The native session a run tried to resume no longer exists."""


def _signature(name: str, arguments: dict[str, Any] | None) -> str:
    return name + "\0" + json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"))


class LiveRun:
    """One CLI process serving one AgentOS turn."""

    def __init__(
        self,
        *,
        backend: CliBackend,
        session_key: str,
        model: str,
        resumed: bool,
        no_output_timeout_s: float,
        tool_wait_timeout_s: float,
        scratch_dir: str,
    ) -> None:
        self.backend = backend
        self.session_key = session_key
        self.model = model
        self.resumed = resumed
        self.native_id = ""
        self._no_output_timeout_s = no_output_timeout_s
        self._tool_wait_timeout_s = tool_wait_timeout_s
        self._scratch_dir = scratch_dir
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._bridge: ToolBridge | None = None
        self._process: CliProcess | None = None
        self._parser: EventParser | None = None
        self._reader: asyncio.Task[None] | None = None
        self._writer: asyncio.Future[None] | None = None
        self._idle_timer: asyncio.TimerHandle | None = None
        # Calls the engine was told about and has not answered yet.
        self._pending: dict[str, BridgeCall] = {}
        # Calls the bridge received that the engine has not been told about.
        self._arrived: list[BridgeCall] = []
        self._first_arrival_at = 0.0
        self._announced_ids: set[str] = set()
        self._announced_signatures: list[str] = []
        self._used_tool_ids: set[str] = set()
        self._usage = StepUsage()
        self._last_output_at = _now()
        self._emitted_anything = False
        self.parked = False
        self.closed = False
        self.finished = False
        # Text of the step being streamed; the final step's is the reply.
        self.reply_text = ""

    # -- start -------------------------------------------------------------

    async def open_bridge(self, tools: list[ToolDefinition] | None) -> ToolBridge | None:
        if not tools:
            return None
        self._bridge = ToolBridge(
            tools,
            on_call=self._on_bridge_call,
            notify_tool_changes=self.backend.refreshes_tools,
        )
        await self._bridge.start()
        return self._bridge

    async def launch(self, launch: Launch, *, cwd: str) -> None:
        """Spawn the CLI and send its input. Raises ``OSError`` on spawn failure."""
        self.native_id = launch.native_id
        self._parser = self.backend.new_parser()
        self._process = await CliProcess.spawn(launch.argv, env=launch.env, cwd=cwd)
        _all_runs.add(self)
        if self.session_key:
            _runs_by_session[self.session_key] = self
        self._last_output_at = _now()
        self._reader = asyncio.ensure_future(self._read_stdout())
        # Not awaited: a CLI slow to read a large prompt must not hold up the
        # stream, whose watchdog is what bounds a CLI that never reads it.
        self._writer = asyncio.ensure_future(self._process.write_stdin(launch.stdin, close=True))
        _log.info(
            "cli_run.started",
            provider=self.backend.provider_id,
            model=self.model,
            pid=self._process.pid,
            resumed=self.resumed,
        )

    def usable_here(self) -> bool:
        """False when the run is over or belongs to another event loop."""
        if self.closed:
            return False
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    # -- input from the bridge and the process -----------------------------

    def _on_bridge_call(self, call: BridgeCall) -> None:
        self._queue.put_nowait(("call", call))

    async def _read_stdout(self) -> None:
        process, parser = self._process, self._parser
        assert process is not None and parser is not None
        try:
            while True:
                line = await process.read_line()
                if line is None:
                    break
                self._last_output_at = _now()
                stripped = line.strip()
                if not stripped.startswith(b"{"):
                    continue
                try:
                    decoded = json.loads(stripped)
                except ValueError:
                    continue
                if not isinstance(decoded, dict):
                    continue
                for event in parser.feed(decoded):
                    self._queue.put_nowait(("event", event))
        except OutputLimitError as exc:
            self._queue.put_nowait(("event", TurnFailed(message=str(exc), code=CODE_PROTOCOL)))
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced as a turn failure
            self._queue.put_nowait(
                ("event", TurnFailed(message=f"reading CLI output failed: {exc}"))
            )
            return
        returncode = await process.wait(_EXIT_WAIT_S)
        self._queue.put_nowait(("eof", returncode))

    # -- one engine step ---------------------------------------------------

    async def stream(
        self, *, client_managed_tools: bool = False
    ) -> AsyncGenerator[StreamEvent, None]:
        """Yield one model step: up to a tool stop, the end, or a failure."""
        self.parked = False
        step_text: list[str] = []
        step_started = _now()
        self._last_output_at = max(self._last_output_at, step_started)
        while True:
            ready = self._take_ready_calls()
            if ready:
                for call in ready:
                    tool_id = self._tool_use_id(call)
                    self._pending[tool_id] = call
                    _runs_by_tool_id[tool_id] = self
                    yield ToolUseStartEvent(tool_use_id=tool_id, tool_name=call.name)
                    yield ToolUseDeltaEvent(
                        tool_use_id=tool_id, json_fragment=json.dumps(call.arguments)
                    )
                    yield ToolUseEndEvent(
                        tool_use_id=tool_id, tool_name=call.name, arguments=call.arguments
                    )
                self._emitted_anything = True
                if client_managed_tools:
                    await self.close("client_tool_call")
                else:
                    self._park()
                yield self._done("tool_use")
                return

            try:
                if self._queue.empty():
                    kind, payload = await asyncio.wait_for(self._queue.get(), self._next_wait())
                else:
                    kind, payload = self._queue.get_nowait()
            except TimeoutError:
                if self._arrived:
                    continue  # the settle window ran out; stop for the calls
                silent_for = _now() - self._last_output_at
                if silent_for >= self._no_output_timeout_s:
                    yield await self._fail(
                        f"no output from {self.backend.display_name} for "
                        f"{int(self._no_output_timeout_s)}s",
                        CODE_TIMEOUT,
                    )
                    return
                yield ProviderHeartbeatEvent(
                    phase="cli", message=f"waiting for {self.backend.display_name}"
                )
                continue

            if kind == "call":
                if not self._arrived:
                    self._first_arrival_at = _now()
                self._arrived.append(payload)
                continue
            if kind == "eof":
                yield await self._fail(self._exit_message(payload), "")
                return

            event = payload
            if isinstance(event, TextChunk):
                text = event.text
                if event.new_block and step_text:
                    text = "\n\n" + text
                step_text.append(text)
                self.reply_text = "".join(step_text)
                self._emitted_anything = True
                yield TextDeltaEvent(text=text)
            elif isinstance(event, ThinkingChunk):
                self._emitted_anything = True
                yield ThinkingDeltaEvent(text=event.text)
            elif isinstance(event, ToolAnnounce):
                self._note_announce(event)
            elif isinstance(event, SessionStarted):
                self.native_id = event.native_id or self.native_id
            elif isinstance(event, StepUsage):
                self._add_usage(event)
            elif isinstance(event, TurnFinished):
                if event.usage is not None:
                    self._add_usage(event.usage)
                self.native_id = event.native_id or self.native_id
                self.finished = True
                done = self._done(event.stop_reason or "end_turn")
                await self.close("finished")
                yield done
                return
            elif isinstance(event, TurnFailed):
                yield await self._fail(event.message, event.code)
                return

    def _next_wait(self) -> float:
        now = _now()
        if self._arrived:
            return max(0.0, self._first_arrival_at + TOOL_SETTLE_S - now)
        watchdog_left = self._last_output_at + self._no_output_timeout_s - now
        return max(0.0, min(HEARTBEAT_INTERVAL_S, watchdog_left))

    def _note_announce(self, event: ToolAnnounce) -> None:
        if event.native_id:
            self._announced_ids.add(event.native_id)
            return
        name = event.name
        if self._bridge is not None:
            name = self._bridge.tool_name_for(name) or name
        self._announced_signatures.append(_signature(name, event.arguments))

    def _take_ready_calls(self) -> list[BridgeCall]:
        """Every arrived call, once the output stream has caught up with one.

        "Caught up" is an announcement matching an arrived call, or the
        settle window passing without one.
        """
        if not self._arrived:
            return []
        matched = False
        for call in self._arrived:
            if call.native_id and call.native_id in self._announced_ids:
                self._announced_ids.discard(call.native_id)
                matched = True
                continue
            signature = _signature(call.name, call.arguments)
            if signature in self._announced_signatures:
                self._announced_signatures.remove(signature)
                matched = True
        if not matched and _now() - self._first_arrival_at < TOOL_SETTLE_S:
            return []
        ready, self._arrived = self._arrived, []
        # A call whose client already hung up has nobody to answer.
        return [call for call in ready if not call.future.done()]

    def _tool_use_id(self, call: BridgeCall) -> str:
        tool_id = call.native_id or call.call_id
        if tool_id in self._used_tool_ids:
            tool_id = call.call_id
        self._used_tool_ids.add(tool_id)
        return tool_id

    def _add_usage(self, usage: StepUsage) -> None:
        total = self._usage
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.cached_tokens += usage.cached_tokens
        total.cache_write_tokens += usage.cache_write_tokens
        total.reasoning_tokens += usage.reasoning_tokens
        total.model = usage.model or total.model

    def _done(self, stop_reason: str) -> DoneEvent:
        usage, self._usage = self._usage, StepUsage()
        return DoneEvent(
            stop_reason=stop_reason,  # type: ignore[arg-type]  # normalized on construction
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            cached_tokens=usage.cached_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            model=usage.model or self.model,
            # The CLI's request is not the one the engine estimated (it keeps
            # its own context), so these counts are for accounting only: no
            # estimate calibration, no cache-break monitoring.
            usage_estimated=True,
            cache_usage_reported=False,
        )

    # -- tool results ------------------------------------------------------

    def pending_ids(self) -> set[str]:
        return set(self._pending)

    def set_tools(self, tools: list[ToolDefinition] | None) -> None:
        if self._bridge is not None:
            self._bridge.set_tools(tools)

    def deliver(self, results: dict[str, BridgeResult], note: str = "") -> None:
        """Answer every parked call; ``note`` rides on the last answer."""
        self._cancel_idle_timer()
        pending, self._pending = self._pending, {}
        last = len(pending) - 1
        for index, (tool_id, call) in enumerate(pending.items()):
            _runs_by_tool_id.pop(tool_id, None)
            result = results.get(tool_id) or error_result(
                "The tool call was not executed: the runtime returned no result for it."
            )
            if note and index == last:
                result = BridgeResult(
                    content=[
                        *result.content,
                        {
                            "type": "text",
                            "text": f"[Message added while the tools ran]\n{note}",
                        },
                    ],
                    is_error=result.is_error,
                )
            call.resolve(result)
        self.parked = False

    def _park(self) -> None:
        self.parked = True
        self._cancel_idle_timer()
        self._idle_timer = self._loop.call_later(self._tool_wait_timeout_s, self._on_idle_timeout)

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _on_idle_timeout(self) -> None:
        _log.warning(
            "cli_run.tool_wait_timeout",
            provider=self.backend.provider_id,
            waited_s=self._tool_wait_timeout_s,
        )
        _background(self.close("tool_wait_timeout"))

    # -- failure and teardown ----------------------------------------------

    def _exit_message(self, returncode: int | None) -> str:
        last_error = str(getattr(self._parser, "last_error", "") or "")
        if last_error:
            return last_error
        if returncode is None:
            return "the CLI closed its output without finishing the turn"
        return f"the CLI exited with status {returncode} without finishing the turn"

    async def _fail(self, message: str, code: str) -> ErrorEvent:
        """Tear the run down and describe the failure.

        Raises :class:`ResumeUnavailableError` instead when a resumed session
        turned out to be gone before anything was streamed, so the caller can
        start a new session without the engine noticing.
        """
        process = self._process
        stderr_tail = ""
        if process is not None and code != CODE_TIMEOUT:
            # The CLI is on its way out: let it finish writing why.
            await process.wait(2.0)
            await process.finish_stderr()
        await self.close("failed")
        if process is not None:
            stderr_tail = process.stderr.text()
        combined = f"{message}\n{stderr_tail}"
        if self.resumed and not self._emitted_anything and self.backend.session_missing(combined):
            raise ResumeUnavailableError(message)
        if not code or code == CODE_ERROR:
            code = classify_cli_error(combined)
        text = f"{self.backend.display_name} failed: {message}"
        if stderr_tail and stderr_tail.strip() not in message:
            text += f"\n[stderr] {stderr_tail}"
        _log.warning("cli_run.failed", provider=self.backend.provider_id, code=code)
        return ErrorEvent(message=text[:_ERROR_MESSAGE_CHARS], code=code)

    async def close(self, reason: str) -> None:
        """Stop the process and the bridge. Safe to call more than once."""
        if self.closed:
            return
        self.closed = True
        self.parked = False
        self._cancel_idle_timer()
        _all_runs.discard(self)
        if _runs_by_session.get(self.session_key) is self:
            del _runs_by_session[self.session_key]
        for tool_id in list(self._pending):
            _runs_by_tool_id.pop(tool_id, None)
        for call in [*self._pending.values(), *self._arrived]:
            if not call.future.done():
                call.future.cancel()
        self._pending.clear()
        self._arrived.clear()
        for task in (self._reader, self._writer):
            if task is not None and task is not asyncio.current_task() and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self._bridge is not None:
            with contextlib.suppress(Exception):
                await self._bridge.close()
        if self._process is not None:
            # A CLI that finished exits on its own; anything else is stopped.
            grace = 2.0 if reason == "finished" else 0.5
            with contextlib.suppress(Exception):
                if reason == "finished":
                    await self._process.wait(grace)
                await self._process.terminate(grace)
        shutil.rmtree(self._scratch_dir, ignore_errors=True)
        _log.info("cli_run.closed", provider=self.backend.provider_id, reason=reason)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_all_runs: set[LiveRun] = set()
_runs_by_tool_id: dict[str, LiveRun] = {}
_runs_by_session: dict[str, LiveRun] = {}
_background_tasks: set[asyncio.Task[None]] = set()


def _background(coro: Any) -> None:
    task = asyncio.ensure_future(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def find_run_for_results(tool_use_ids: set[str], *, provider_id: str, model: str) -> LiveRun | None:
    """The live run parked on (any of) these tool calls, if it can continue.

    Only a run of the same provider and model: after a failover the results
    belong to a conversation the other provider is now answering.
    """
    for tool_id in tool_use_ids:
        run = _runs_by_tool_id.get(tool_id)
        if (
            run is not None
            and run.usable_here()
            and run.backend.provider_id == provider_id
            and run.model == model
        ):
            return run
    return None


def run_for_session(session_key: str) -> LiveRun | None:
    """The live run of an AgentOS session, whichever CLI provider started it."""
    return _runs_by_session.get(session_key)


def live_run_count() -> int:
    return len(_all_runs)


async def shutdown_all_runs() -> None:
    """Stop every live run (gateway shutdown)."""
    for run in list(_all_runs):
        if run.usable_here():
            with contextlib.suppress(Exception):
                await run.close("shutdown")
    kill_all_now()


# Last resort for an interpreter that exits without a gateway shutdown.
atexit.register(kill_all_now)
