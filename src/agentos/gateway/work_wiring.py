"""GitHub work in the gateway: the loops, the turn, the outbox and what the owner sees.

``agentos.work`` decides; this module gives it a GitHub client, the session
database, the task runtime and a clock. A failure here is recorded and retried
later: it never reaches the gateway.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import structlog

from agentos import run_kinds
from agentos.gateway.work_store import WorkStore
from agentos.session_messaging.outbox import Delivery, DurableOutbox, OutboxWorker
from agentos.work import github as gh
from agentos.work.engine import AccountMismatchError, Engine, NotStartedError, RunResult, Settings
from agentos.work.model import SOURCE, TICKET_TOOLS, Row, delivery_id
from agentos.work.prompt import ticket_message
from agentos.work.reply import final_answer, public_reply

log = structlog.get_logger(__name__)

WORK_CHANGED = "work.changed"
CHANGE_REASONS = frozenset({"source", "events", "tickets"})
KIND = "work_reply"

#: One run may take this long, waiting for a free turn slot included.
RUN_TIMEOUT_S = 10 * 60.0
#: Longest pause between two polls after repeated failures.
MAX_BACKOFF_S = 30 * 60.0
#: Pause before a retry when the runtime takes no new turns.
NOT_STARTED_RETRY_S = 5.0
#: How often the run loop looks for a queued ticket without being told.
IDLE_CHECK_S = 30.0
REPLY_BACKOFF_S = (10.0, 30.0, 120.0, 600.0, 1800.0)
REPLY_MAX_AGE_S = 7 * 24 * 60 * 60
DEBOUNCE_S = 0.25

MAX_CLONES = 3
MAX_LISTED = 200


def _now_ms() -> int:
    return int(time.time() * 1000)


# ── what must hold before anything runs ──────────────────────────────────────


def blocked_reason(config: Any, *, which: Callable[[str], str | None] = shutil.which) -> str | None:
    """Why GitHub work must not run as configured now, as one fixed word; ``None`` when it may.

    Read again before every poll and every run: the workspace rule, the tool
    policy and the agent can change while the gateway runs.
    """
    work = config.work
    if not work.enabled:
        return "disabled"
    agent = _agent_entry(config, work.agent_id)
    if not work.agent_id:
        return "agent_missing"
    if _normalized(work.agent_id) == "main":
        return "agent_is_main"
    if agent is None or not agent.enabled:
        return "agent_unknown"
    if config.workspace_strict is False:
        return "workspace_not_strict"
    if _workspace_is_shared(config, work.agent_id):
        return "workspace_not_dedicated"
    if _keeps_own_tools(config, agent):
        return "provider_has_own_tools"
    if ticket_tools_left(config, work.agent_id) != TICKET_TOOLS:
        return "tools_reduced"
    github = work.github
    if not github.repo:
        return "repo_missing"
    if not github.gh_config_dir:
        return "gh_config_dir_missing"
    if not Path(github.gh_config_dir).expanduser().is_dir():
        return "gh_config_dir_not_found"
    if not github.account_id:
        return "account_id_missing"
    if not github.allowed_users:
        return "nobody_allowed"
    if any(user.id == github.account_id for user in github.allowed_users):
        return "own_account_allowed"
    if which("gh") is None:
        return "gh_not_found"
    return None


def _normalized(agent_id: str) -> str:
    from agentos.session.keys import normalize_agent_id

    return normalize_agent_id(agent_id)


def _agent_entry(config: Any, agent_id: str | None) -> Any | None:
    if not agent_id:
        return None
    wanted = _normalized(agent_id)
    return next((entry for entry in config.agents if _normalized(entry.id) == wanted), None)


def _workspace_is_shared(config: Any, agent_id: str) -> bool:
    """Whether the agent's folder holds something that is not this agent's.

    A ticket turn reads everything in it and its answer is public, so it must
    not be or contain another agent's workspace, the gateway's state, the
    ``gh`` login or the home folder.
    """
    from agentos.agents.scope import resolve_agent_workspace_dir

    def _real(path: str | Path) -> Path:
        return Path(path).expanduser().resolve(strict=False)

    own = _real(resolve_agent_workspace_dir(agent_id, config))
    others: list[str | Path] = [Path.home()]
    others += [
        resolve_agent_workspace_dir(entry, config)
        for entry in ("main", *(agent.id for agent in config.agents))
        if _normalized(entry) != _normalized(agent_id)
    ]
    others += [path for path in (config.state_dir, config.work.github.gh_config_dir) if path]
    return any(_real(path).is_relative_to(own) for path in others)


def _keeps_own_tools(config: Any, agent: Any) -> bool:
    """Whether the agent's model runs in a CLI that keeps tools of its own (Codex)."""
    providers = {agent.provider or config.llm.provider}
    router = config.agentos_router
    if getattr(router, "enabled", False):
        for tier in (getattr(router, "tiers", None) or {}).values():
            get = tier.get if isinstance(tier, dict) else lambda name, t=tier: getattr(t, name, "")
            providers.add(get("provider"))
    return "codex_cli" in {str(provider or "").strip().lower() for provider in providers}


def ticket_tools_left(config: Any, agent_id: str) -> frozenset[str]:
    """The ticket tools the owner's own tool policy leaves a turn of *agent_id*."""
    from agentos.gateway.routing import build_work_route_envelope, tool_context_from_envelope
    from agentos.tools.policy import (
        ToolSurfaceCapabilities,
        apply_tool_policy_from_config,
        resolve_runtime_tool_surface,
    )
    from agentos.tools.registry import get_default_registry

    if not config.tools.enabled:
        return frozenset()
    names = get_default_registry().list_names()
    envelope = build_work_route_envelope(
        ticket_id="check", session_key=f"agent:{agent_id}:github:channel:check", agent_id=agent_id
    )
    ctx = apply_tool_policy_from_config(
        tool_context_from_envelope(envelope), available_tools=names, config=config
    )
    ctx = resolve_runtime_tool_surface(ctx, capabilities=ToolSurfaceCapabilities())
    return frozenset(ctx.allowed_tools or ()) & frozenset(names)


# ── the turn ─────────────────────────────────────────────────────────────────


class _TurnText:
    """The text one task streamed, split at its tool calls. Never another turn's."""

    def __init__(self) -> None:
        self.parts: list[str] = [""]
        #: The whole text as the turn's end reports it, for a provider that streams none.
        self.whole = ""

    async def __call__(self, event: Any) -> None:
        kind = getattr(event, "kind", None)
        if kind == "text_delta":
            self.parts[-1] += str(event.text)
        elif kind == "tool_use_start" and self.parts[-1]:
            self.parts.append("")
        elif kind == "done":
            self.whole = str(event.text or "")

    def answer(self) -> str:
        from agentos.chat.display_text import strip_assistant_text

        return strip_assistant_text(final_answer(self.parts) or self.whole)


def _printable(name: str) -> str:
    return "".join(ch if ch.isprintable() else "?" for ch in name)


def clone_listing(workspace: Path) -> str:
    """The top level of each repository folder in *workspace*, without following a link."""

    def _entries(folder: str | Path) -> list[os.DirEntry[str]]:
        with os.scandir(folder) as found:
            return sorted(found, key=lambda entry: entry.name)

    lines: list[str] = []
    try:
        clones = [
            entry
            for entry in _entries(workspace)
            if entry.is_dir(follow_symlinks=False)
            and os.path.lexists(os.path.join(entry.path, ".git"))
        ]
    except OSError:
        clones = []
    for clone in clones[:MAX_CLONES]:
        lines.append(f"{_printable(clone.name)}/ (a repository)")
        try:
            inside = [entry for entry in _entries(clone.path) if entry.name != ".git"]
        except OSError:
            continue
        for entry in inside[:MAX_LISTED]:
            kind = "/" if entry.is_dir(follow_symlinks=False) else ""
            kind = " (link)" if entry.is_symlink() else kind
            lines.append(f"  {_printable(entry.name)}{kind}")
        if len(inside) > MAX_LISTED:
            lines.append(f"  ... {len(inside) - MAX_LISTED} more")
    return "\n".join(lines) or "(no repository folder)"


# ── the outbox and the event ─────────────────────────────────────────────────


class _Replies:
    """The engine's outbox: one ``turn_deliveries`` row per reply, by a fixed id."""

    def __init__(self, outbox: DurableOutbox) -> None:
        self.outbox = outbox

    @staticmethod
    def _delivery(ticket: Row, payload: dict[str, Any]) -> Delivery:
        return Delivery(
            delivery_id=delivery_id(ticket["ticket_id"], ticket["attempt"]),
            source_session_key=ticket["session_key"],
            source_task_id=ticket["task_id"],
            # Not a session: deleting one must not drop a reply still owed.
            dest_session_key=f"work:{ticket['ticket_id']}",
            payload=payload,
        )

    async def stage(self, ticket: Row, payload: dict[str, Any]) -> None:
        delivery = self._delivery(ticket, payload)
        if await self.outbox.stage(delivery):
            # Only the worker sends, so give it the row at once.
            await self.outbox.release(delivery.delivery_id)

    async def drop(self, ticket: Row, *, reason: str) -> None:
        if ticket["attempt"]:
            payload = {"ticket_id": ticket["ticket_id"], "attempt": ticket["attempt"]}
            await self.outbox.drop(self._delivery(ticket, payload), reason=reason)

    async def state(self, delivery: str) -> tuple[str, str | None] | None:
        row = await self.outbox.get(delivery)
        return None if row is None else (str(row["state"]), row["reason"])


class _Changes:
    """One ``work.changed`` per burst, carrying reason words only.

    The frame also reaches an agent's own connections, so it never names a
    ticket, a person, a repository or a session. ``work.*`` reads refuse agents.
    """

    def __init__(self, broadcast: Callable[[str, dict[str, Any]], Awaitable[None]]) -> None:
        self._broadcast = broadcast
        self._reasons: set[str] = set()
        self._pending: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    def __call__(self, reason: str) -> None:
        if reason in CHANGE_REASONS:
            self._reasons.add(reason)
            if self._pending is None:
                self._pending = asyncio.get_running_loop().call_later(DEBOUNCE_S, self._flush)

    def _flush(self) -> None:
        self._pending = None
        reasons, self._reasons = sorted(self._reasons), set()
        task = asyncio.get_running_loop().create_task(self._send({"reasons": reasons}))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, payload: dict[str, Any]) -> None:
        try:
            await self._broadcast(WORK_CHANGED, payload)
        except Exception:  # noqa: BLE001 - a client that misses it reads again later
            log.debug("work.broadcast_failed", exc_info=True)

    def close(self) -> None:
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None


# ── the service ──────────────────────────────────────────────────────────────


class WorkService:
    """What the gateway holds: started at boot, asked by ``work.*``, closed at shutdown."""

    def __init__(
        self,
        config: Any,
        *,
        storage: Any,
        session_manager: Any,
        task_runtime: Any,
        broadcast: Callable[[str, dict[str, Any]], Awaitable[None]],
        safe_mode_active: Callable[[], bool] = lambda: False,
        runner: gh.Runner | None = None,
        clock: Callable[[], int] = _now_ms,
        which: Callable[[str], str | None] = shutil.which,
        run_timeout_s: float = RUN_TIMEOUT_S,
    ) -> None:
        self._config = config
        self._sessions = session_manager
        self._runtime = task_runtime
        self._safe_mode_active = safe_mode_active
        self._clock = clock
        self._which = which
        self._run_timeout_s = run_timeout_s
        self.store = WorkStore(storage)
        self._changes = _Changes(broadcast)
        self._replies = _Replies(
            DurableOutbox(
                storage,
                KIND,
                clock=clock,
                on_dropped=self._reply_expired,
                backoff_s=REPLY_BACKOFF_S,
                max_pending_age_s=REPLY_MAX_AGE_S,
                ordered_attempts=0,
            )
        )
        work = config.work
        self.poll_seconds = float(work.github.poll_seconds)
        self.settings = Settings(
            repo=work.github.repo or "",
            account_id=work.github.account_id or 0,
            agent_id=_normalized(work.agent_id) if work.agent_id else "",
            allowed_ids=frozenset(user.id for user in work.github.allowed_users),
            accept_mode=work.accept_mode,
            max_per_day=work.max_runs_per_day,
        )
        if runner is None:
            folder = str(Path(work.github.gh_config_dir or "").expanduser())
            runner = gh.GhProcess(folder, command=(which("gh") or "gh",))
        self.engine = Engine(
            settings=self.settings,
            store=self.store,
            github=gh.GitHub(runner, self.settings.repo),
            outbox=self._replies,
            start_turn=self._start_turn,
            cancel_turn=self._cancel_turn,
            clean=self._clean,
            clock=clock,
            changed=self._on_change,
        )
        self.worker = OutboxWorker(self._replies.outbox, self._deliver, interval_s=2.0)
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._next_poll_ms: int | None = None
        self._last_hold: str | None = None
        self._failing = False

    # ── loops ────────────────────────────────────────────────────────────────

    def hold_reason(self) -> str | None:
        """Why nothing is read or run right now, or ``None``."""
        try:
            reason = blocked_reason(self._config, which=self._which)
        except Exception:  # noqa: BLE001 - a check that cannot be made does not pass
            log.warning("work.check_failed", exc_info=True)
            return "check_failed"
        return reason or ("safe_mode" if self._safe_mode_active() else None)

    async def start(self) -> None:
        if not self._config.work.enabled or self._tasks:
            return
        await self.engine.recover()
        self._tasks = [
            asyncio.create_task(self._poll_loop(), name="work-poll"),
            asyncio.create_task(self._run_loop(), name="work-run"),
        ]
        self.worker.start()

    async def close(self) -> None:
        """Stop reading, running and posting. What is unfinished continues at the next start."""
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.worker.stop()
        self._changes.close()

    async def _poll_loop(self) -> None:
        while True:
            pause = await self.poll_once()
            self._next_poll_ms = self._clock() + int(pause * 1000)
            await asyncio.sleep(pause)

    async def poll_once(self) -> float:
        """One read of the source; the seconds to wait before the next one."""
        hold = self.hold_reason()
        if hold != self._last_hold:
            self._last_hold = hold
            log.info("work.held" if hold else "work.reading", reason=hold)
            self._changes("source")
        if hold is not None:
            return self.poll_seconds
        try:
            await self.engine.poll()
        except (gh.GitHubError, AccountMismatchError) as exc:
            return await self._failed(str(exc))
        except Exception as exc:  # noqa: BLE001 - the source must never take the gateway down
            log.warning("work.poll_failed", exc_info=True)
            return await self._failed(f"internal: {type(exc).__name__}")
        if self._failing:
            self._failing = False
            self._changes("source")
        self._wake.set()
        return self.poll_seconds

    async def _failed(self, error: str) -> float:
        failures = 1
        self._failing = True
        try:
            failures = await self.store.note_failure(SOURCE, now_ms=self._clock(), error=error)
        except Exception:  # noqa: BLE001 - the database may be what failed
            log.warning("work.failure_not_recorded", exc_info=True)
        self._changes("source")
        longest = max(MAX_BACKOFF_S, self.poll_seconds)
        return min(self.poll_seconds * float(2 ** min(failures, 10)), longest)

    async def _run_loop(self) -> None:
        while True:
            pause = await self.run_waiting()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(pause):
                    await self._wake.wait()
            self._wake.clear()

    async def run_waiting(self) -> float:
        """Run every waiting ticket, one after another; the seconds to wait before looking again."""
        try:
            while self.hold_reason() is None:
                if not await self.engine.run_next():
                    break
        except NotStartedError:
            pause = NOT_STARTED_RETRY_S
        except Exception:  # noqa: BLE001 - the ticket keeps its state; look again later
            log.warning("work.run_failed", exc_info=True)
            pause = IDLE_CHECK_S
        else:
            return IDLE_CHECK_S
        # The attempt itself reported changes; they must not cut the pause short.
        self._wake.clear()
        return pause

    def _on_change(self, reason: str) -> None:
        self._changes(reason)
        if reason == "tickets":
            self._wake.set()

    # ── one turn ─────────────────────────────────────────────────────────────

    def _workspace(self, agent_id: str) -> Path:
        from agentos.agents.scope import resolve_agent_workspace_dir

        return Path(resolve_agent_workspace_dir(agent_id, self._config)).expanduser()

    async def _start_turn(
        self, ticket: Row, events: Sequence[Row], on_task: Callable[[str], Awaitable[None]]
    ) -> RunResult:
        from agentos.gateway.routing import build_work_route_envelope
        from agentos.gateway.task_runtime import TaskQueueFullError, TaskRuntimeNotAdmittingError
        from agentos.safety.injection_guard import wrap_untrusted_boundary
        from agentos.session.models import AgentTaskStatus

        agent_id, session_key = ticket["agent_id"], ticket["session_key"]
        text = _TurnText()
        entry: Any = None
        try:
            listing = await asyncio.to_thread(clone_listing, self._workspace(agent_id))
            message = ticket_message(ticket, events, fence=wrap_untrusted_boundary, listing=listing)
            envelope = build_work_route_envelope(
                ticket_id=ticket["ticket_id"], session_key=session_key, agent_id=agent_id
            )
            await self._sessions.get_or_create(
                session_key,
                agent_id=agent_id,
                display_name=f"GitHub: {ticket['repo']}#{ticket['number']}",
            )
            entry = await self._sessions.append_message(
                session_key, role="user", content=message, provenance=envelope.input_provenance
            )
            handle = await self._runtime.enqueue(
                envelope,
                entry.content,
                mode="followup",
                run_kind=run_kinds.WORK_TURN,
                no_memory_capture=True,
                persisted_user_message_id=entry.message_id,
                stream_event_sink=text,
                idempotency_key=f"{ticket['ticket_id']}:{ticket['attempt']}",
            )
        except (TaskRuntimeNotAdmittingError, TaskQueueFullError) as exc:
            if entry is not None:
                await self._sessions.remove_message(session_key, entry.message_id)
            raise NotStartedError(type(exc).__name__) from exc
        except Exception:  # noqa: BLE001 - recorded on the ticket
            log.warning("work.turn_not_started", ticket_id=ticket["ticket_id"], exc_info=True)
            return RunResult(failed="run_failed")
        await on_task(handle.task_id)
        try:
            record = await self._runtime.wait(handle.task_id, timeout=self._run_timeout_s)
        except TimeoutError:
            await self._cancel_turn({**ticket, "task_id": handle.task_id})
            return RunResult(failed="timed_out")
        if record.status != AgentTaskStatus.SUCCEEDED:
            return RunResult(failed="run_failed")
        return RunResult(answer=text.answer())

    async def _cancel_turn(self, ticket: Row) -> None:
        if not ticket["task_id"]:
            return
        from agentos.gateway.run_abort import abort_session_runs

        try:
            await abort_session_runs(
                self._runtime,
                ticket["session_key"],
                session_manager=self._sessions,
                source="work",
                reason="work_stopped",
                runs=[ticket["task_id"]],
            )
        except Exception:  # noqa: BLE001 - its answer is not used either way
            log.warning("work.cancel_failed", ticket_id=ticket["ticket_id"], exc_info=True)

    def _clean(self, answer: str, ticket: Row) -> str:
        from agentos.redact import redact_sensitive_text

        folders = [(self._workspace(ticket["agent_id"]), "", "the workspace")]
        if len(Path.home().parts) > 1:
            folders.append((Path.home(), "~/", "~"))
        hidden = {
            (str(path), inside, alone)
            for folder, inside, alone in folders
            for path in (folder, folder.resolve(strict=False))
        }
        return public_reply(
            answer,
            redact=lambda text: redact_sensitive_text(text, force=True) or "",
            hidden_paths=sorted(hidden),
        )

    # ── one reply ────────────────────────────────────────────────────────────

    async def _deliver(self, row: Row, report: Callable[[BaseException | None], Any]) -> None:
        if self._safe_mode_active():
            raise RuntimeError("safe_mode")
        await self.engine.deliver(row, report)

    async def _reply_expired(self, row: Row, _reason: str) -> None:
        payload = row["payload"]
        await self.engine.reply_dropped(
            str(payload["ticket_id"]), int(payload["attempt"]), "reply_not_sent"
        )

    # ── what the owner sees ──────────────────────────────────────────────────

    async def status(self) -> dict[str, Any]:
        row = await self.store.source(SOURCE) or {}
        hold = self.hold_reason()
        if hold == "disabled":
            state = "off"
        elif hold == "safe_mode":
            state = "held"
        elif hold is not None:
            state = "blocked"
        else:
            state = "failing" if row.get("failures") else "ready"
        return {
            "state": state,
            "reason": hold,
            "repo": self.settings.repo or None,
            "agentId": self.settings.agent_id or None,
            "acceptMode": self.settings.accept_mode,
            "accountLogin": row.get("account_login"),
            "lastOkAt": row.get("last_ok_ms"),
            "lastError": row.get("last_error"),
            "failures": int(row.get("failures") or 0),
            "nextPollAt": self._next_poll_ms if hold is None and self._tasks else None,
        }

    async def stop_ticket(self, ticket_id: str) -> tuple[Row | None, bool]:
        return await self.engine.stop(ticket_id, by="operator")


_service: WorkService | None = None


def get_work_service() -> WorkService | None:
    """This gateway's service, once boot started it. ``work.*`` answers from it."""
    return _service


def set_work_service(service: WorkService | None) -> None:
    global _service
    _service = service


async def start_work_service(
    config: Any, *, services: Any, task_runtime: Any, safe_mode_active: Callable[[], bool]
) -> WorkService | None:
    """Boot's one call. Never raises: GitHub work must not keep the gateway from starting."""
    from agentos.gateway.session_services import get_session_storage
    from agentos.gateway.websocket import get_registry

    try:
        service = WorkService(
            config,
            storage=get_session_storage(services.session_manager),
            session_manager=services.session_manager,
            task_runtime=task_runtime,
            broadcast=lambda name, payload: get_registry().broadcast_control(name, payload),
            safe_mode_active=safe_mode_active,
        )
        set_work_service(service)
        await service.start()
        return service
    except Exception:  # noqa: BLE001 - see the docstring
        log.warning("work.start_failed", exc_info=True)
        return None


async def close_work_service(service: WorkService | None) -> None:
    """Shutdown's one call. Never raises."""
    if service is None:
        return
    try:
        await service.close()
    except Exception:  # noqa: BLE001 - shutdown goes on
        log.debug("work.close_failed", exc_info=True)
    if get_work_service() is service:
        set_work_service(None)
