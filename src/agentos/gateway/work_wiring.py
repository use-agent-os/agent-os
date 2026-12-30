"""GitHub work in the gateway: the loops, the turn, the outbox and what the owner sees.

``agentos.work`` decides; this module gives it a GitHub client, the session
database, the task runtime and a clock. A failure here is recorded and retried
later: it never reaches the gateway.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import structlog

from agentos import run_kinds
from agentos.gateway.work_change import ChangeRuns
from agentos.gateway.work_change_store import ChangeStore
from agentos.gateway.work_checks import CheckRunner
from agentos.gateway.work_store import WorkStore
from agentos.session_messaging.outbox import (
    DELIVERY_TIMEOUT_REASON,
    PENDING,
    Delivery,
    DropListener,
    DurableOutbox,
    OutboxWorker,
)
from agentos.work import github as gh
from agentos.work.change import (
    CHANGES_AVAILABLE,
    DISABLED,
    ChangeRepository,
    change_policy,
    setup_reason,
)
from agentos.work.engine import (
    NOT_OWED,
    AccountMismatchError,
    Engine,
    RunResult,
    RunSpoiledError,
    Settings,
    last_read_ms,
)
from agentos.work.model import CHANGE_TOOLS, SOURCE, TICKET_TOOLS, Row, delivery_id
from agentos.work.prompt import ticket_message
from agentos.work.publish import Publisher
from agentos.work.reply import final_answer, public_reply
from agentos.work.repository import Repository, gh_login

log = structlog.get_logger(__name__)

WORK_CHANGED = "work.changed"
CHANGE_REASONS = frozenset({"source", "events", "tickets", "changes"})
KIND = "work_reply"
PUBLISH_KIND = "work_publish"

#: One run may take this long, waiting for a free turn slot included.
RUN_TIMEOUT_S = 10 * 60.0
#: Longest pause between two polls after repeated failures.
MAX_BACKOFF_S = 30 * 60.0
#: How often the run loop looks for a queued ticket without being told.
IDLE_CHECK_S = 30.0
#: For replies and publications alike.
REPLY_BACKOFF_S = (10.0, 30.0, 120.0, 600.0, 1800.0)
REPLY_MAX_AGE_S = 7 * 24 * 60 * 60
#: How often the post loop looks for a reply that is due, and the publish loop for a
#: change that was approved. After how many looks each clears finished deliveries away.
POST_CHECK_S = 2.0
PRUNE_EVERY = 1800
#: Message id prefix of the row a running turn keeps of its own work.
_PROGRESS_ROW = "turn-progress-"
DEBOUNCE_S = 0.25
#: The shutdown asks the loops to end this often and waits this long each time.
CLOSE_TRIES = 2
CLOSE_WAIT_S = 5.0

MAX_CLONES = 3
MAX_LISTED = 200


def _now_ms() -> int:
    return int(time.time() * 1000)


# ── what must hold before anything runs ──────────────────────────────────────


def blocked_reason(config: Any, *, which: Callable[[str], str | None] = shutil.which) -> str | None:
    """Why GitHub work must not run with *config*, as one fixed word; ``None`` when it may.

    Asked again before every read, run and post: the workspace rule, the tool
    policy, the model and the agent can change while the gateway runs.
    """
    work = config.work
    if not work.enabled:
        return "disabled"
    if not work.agent_id:
        return "agent_missing"
    if _normalized(work.agent_id) == "main":
        return "agent_is_main"
    if _normalized(work.agent_id) == "trading":
        # Its prompt names the wallets and the limits.
        return "agent_is_trading"
    agent = _agent_entry(config, work.agent_id)
    if agent is None or not agent.enabled:
        return "agent_unknown"
    if config.workspace_strict is False:
        return "workspace_not_strict"
    if _workspace_is_shared(config, work.agent_id):
        return "workspace_not_dedicated"
    if _keeps_own_tools(config, agent):
        return "provider_has_own_tools"
    if config.memory.provider.name:
        return "external_memory"
    if agent.skills != []:
        return "agent_has_skills"
    if ticket_tools_left(config, work.agent_id) != TICKET_TOOLS:
        return "tools_reduced"
    github = work.github
    if not github.repo:
        return "repo_missing"
    if not github.gh_config_dir:
        return "gh_config_dir_missing"
    login = Path(github.gh_config_dir).expanduser()
    if not login.is_dir():
        return "gh_config_dir_not_found"
    if not _is_protected(login):
        return "gh_config_dir_not_protected"
    if not github.account_id:
        return "account_id_missing"
    if not github.allowed_users:
        return "nobody_allowed"
    if any(user.id == github.account_id for user in github.allowed_users):
        return "own_account_allowed"
    if which("gh") is None:
        return "gh_not_found"
    return None


def kept_until_restart(config: Any) -> tuple[Any, ...]:
    """The settings a running gateway goes on using after the live config changed.

    ``[work]`` is read when the service is made. The others are loaded into the
    process, so what :func:`blocked_reason` finds in the live config is not
    what a turn would run with.
    """
    return (config.work, config.memory.provider, config.auxiliary, config.cli_providers)


def _normalized(agent_id: str) -> str:
    from agentos.session.keys import normalize_agent_id

    return normalize_agent_id(agent_id)


def _agent_entry(config: Any, agent_id: str) -> Any | None:
    wanted = _normalized(agent_id)
    return next((entry for entry in config.agents if _normalized(entry.id) == wanted), None)


def _is_protected(folder: Path) -> bool:
    """Whether agents' tools are kept out of *folder*, as they are out of ``~/.config/gh``."""
    from agentos.sandbox.sensitive_paths import sensitive_path_marker

    return all(sensitive_path_marker(str(path)) for path in (folder, folder.resolve(strict=False)))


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
    """Whether some model that sees a ticket runs in a CLI with tools of its own.

    Codex always keeps some. Claude Code runs with none, unless extra arguments
    are added to its command line: they could switch them on again. The models
    for side tasks count too, as a long run is summarised by one of them.
    """
    router = config.agentos_router
    tiers = (router.tiers or {}).values() if router.enabled else ()
    providers = {
        agent.provider or config.llm.provider,
        config.auxiliary.provider,
        *(task.provider for task in config.auxiliary.tasks.values()),
        *(tier.get("provider") for tier in tiers if isinstance(tier, dict)),
    }
    names = {str(provider or "").strip().lower() for provider in providers}
    extra = config.cli_providers.claude_cli.extra_args
    return "codex_cli" in names or ("claude_cli" in names and bool(extra))


def ticket_tools_left(
    config: Any, agent_id: str, *, work_tree: Path | None = None
) -> frozenset[str]:
    """The ticket tools the owner's own tool policy leaves a turn of *agent_id*.

    With a *work_tree*, those of a turn that writes a change.
    """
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
        ticket_id="check",
        session_key=f"agent:{agent_id}:github:channel:check",
        agent_id=agent_id,
        work_tree=work_tree,
    )
    ctx = apply_tool_policy_from_config(
        tool_context_from_envelope(envelope), available_tools=names, config=config
    )
    ctx = resolve_runtime_tool_surface(ctx, capabilities=ToolSurfaceCapabilities())
    return frozenset(ctx.allowed_tools or ()) & frozenset(names)


# ── the turn ─────────────────────────────────────────────────────────────────


#: Why an answer must not be used: somebody's words may be in what the turn read.
WRITTEN_INTO = "written_into"


class _TurnText:
    """The text one task streamed, split at its tool calls. Never another turn's.

    *check* runs once, when the model has answered for the first time: by then
    the turn has read its session, so it is the moment to ask whether anything
    but the ticket's own message was in it.
    """

    def __init__(self, check: Callable[[], Awaitable[str | None]]) -> None:
        self.parts: list[str] = [""]
        #: The whole text as the turn's end reports it, for a provider that streams none.
        self.whole = ""
        #: Why the answer must not be used.
        self.spoiled: str | None = None
        self._check: Callable[[], Awaitable[str | None]] | None = check

    async def __call__(self, event: Any) -> None:
        kind = getattr(event, "kind", None)
        if kind in ("text_delta", "tool_use_start", "done") and self._check is not None:
            check, self._check = self._check, None
            before, self.spoiled = self.spoiled, "not_checked"  # stays if the check fails
            self.spoiled = before or await check()
        if kind == "text_delta":
            self.parts[-1] += str(event.text)
        elif kind == "tool_use_start" and self.parts[-1]:
            self.parts.append("")
        elif kind == "done":
            self.whole = str(event.text or "")
        elif kind == "steering":
            # Somebody's message was put into the running turn.
            self.spoiled = self.spoiled or WRITTEN_INTO

    def answer(self) -> str:
        from agentos.chat.display_text import strip_assistant_text

        return strip_assistant_text(final_answer(self.parts) or self.whole)


def _a_message(row: dict[str, Any], own: str) -> bool:
    """Whether *row* of a turn's own session is a message to it other than *own*."""
    return row["role"] not in ("assistant", "tool") and row["message_id"] != own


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
            # Not a session: deleting one must not drop a reply still owed.
            dest_session_key=f"work:{ticket['ticket_id']}",
            payload=payload,
        )

    async def stage(self, ticket: Row, payload: dict[str, Any]) -> None:
        delivery = self._delivery(ticket, payload)
        if await self.outbox.stage(delivery):
            # Only the worker sends, so give it the row at once.
            await self.outbox.release(delivery.delivery_id)

    async def drop(self, delivery: str, *, reason: str) -> None:
        await self.outbox.drop(delivery, reason=reason)

    async def hasten(self, delivery: str) -> None:
        await self.outbox.hasten(delivery)

    async def state(self, delivery: str) -> tuple[str, str | None] | None:
        row = await self.outbox.get(delivery)
        return None if row is None else (str(row["state"]), row["reason"])


class _Publications:
    """The publisher's outbox: one row per version, used again when it is approved again."""

    def __init__(self, outbox: DurableOutbox, clock: Callable[[], int]) -> None:
        self.outbox = outbox
        self._clock = clock

    async def owe(self, delivery: str, ticket: Row, payload: Row, *, since_ms: int) -> bool:
        if self._clock() - since_ms >= REPLY_MAX_AGE_S * 1000:
            # The outbox counts from its own first look: a gateway may have been off till then.
            await self.outbox.drop(delivery, reason=DELIVERY_TIMEOUT_REASON)
            return False
        if (row := await self.outbox.get(delivery)) is not None:
            # Else it was left by the approval before this one, whose seven days are not these.
            its_own = int(row["staged_at"] or 0) >= since_ms
            # An approval that is still to come was given by a clock that was ahead. Till
            # then any row that waits does, or it would be a new one, and due, every time.
            if row["state"] == PENDING and (its_own or since_ms > self._clock()):
                return True
            if its_own and row["reason"] == DELIVERY_TIMEOUT_REASON:
                return False
            if row["state"] == PENDING:
                await self.outbox.drop(delivery, reason=NOT_OWED)
            await self.outbox.reopen(delivery, reason=str(row["reason"] or NOT_OWED))
        staged = Delivery(
            delivery_id=delivery,
            source_session_key=ticket["session_key"],
            # Not a session: deleting one must not drop what is still owed.
            dest_session_key=f"work:{ticket['ticket_id']}",
            payload=payload,
        )
        if await self.outbox.stage(staged):
            await self.outbox.release(delivery)  # only the worker sends
        return True

    async def drop(self, delivery: str, *, reason: str) -> None:
        await self.outbox.drop(delivery, reason=reason)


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
    """What the gateway holds: started at boot, asked by ``work.*``, closed at shutdown.

    ``[work]`` is used as it was when the gateway started. Once it differs in
    the live config, or another of :func:`kept_until_restart` does, nothing is
    read, run or posted until the restart that applies the change.
    """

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
        changes_available: bool = CHANGES_AVAILABLE,
        repository: Repository | None = None,
        new_checks: Callable[[], CheckRunner] | None = None,
        change_timeout_s: float | None = None,
    ) -> None:
        """*repository*, *new_checks* and *change_timeout_s* take the place of what
        ``[work]`` says, for a test or a demonstration.
        """
        self._config = config
        self._sessions = session_manager
        self._runtime = task_runtime
        self._safe_mode_active = safe_mode_active
        self._clock = clock
        self._which = which
        self._run_timeout_s = run_timeout_s
        self._changes_available = changes_available
        self.store = WorkStore(storage)
        self.change_store = ChangeStore(storage)
        self._changes = _Changes(broadcast)

        def _outbox(kind: str, on_dropped: DropListener) -> DurableOutbox:
            return DurableOutbox(
                storage,
                kind,
                clock=clock,
                on_dropped=on_dropped,
                backoff_s=REPLY_BACKOFF_S,
                max_pending_age_s=REPLY_MAX_AGE_S,
                ordered_attempts=0,
            )

        outbox = _outbox(KIND, self._reply_expired)
        self._in_use = copy.deepcopy(kept_until_restart(config))
        work = self._in_use[0]
        self.poll_seconds = float(work.github.poll_seconds)
        self.settings = Settings(
            repo=work.github.repo or "",
            account_id=work.github.account_id or 0,
            agent_id=_normalized(work.agent_id) if work.agent_id else "",
            allowed_ids=frozenset(user.id for user in work.github.allowed_users),
            accept_mode=work.accept_mode,
            max_per_day=work.max_runs_per_day,
            change=change_policy(work, available=changes_available),
        )
        if runner is None:
            folder = str(Path(work.github.gh_config_dir or "").expanduser())
            runner = gh.GhProcess(folder, command=(which("gh") or "gh",))
        #: Writes changes, and clears up after them once they are switched off.
        #: ``None``: no repository is configured.
        self.change_runs: ChangeRuns | None = None
        if changes_available and self.settings.repo:
            self._change_timeout_s = change_timeout_s or work.change.run_timeout_minutes * 60.0
            self.change_runs = self._open_changes(work, repository, new_checks)
        #: Where the lines of a change are read. ``None``: nothing has opened one.
        self.repository: ChangeRepository | None = (
            self.change_runs.repository if self.change_runs else None
        )
        github = gh.GitHub(runner, self.settings.repo)
        self.engine = Engine(
            settings=self.settings,
            store=self.store,
            github=github,
            outbox=_Replies(outbox),
            start_turn=self._start_turn,
            cancel_turn=self._cancel_run,
            clean=self._clean,
            hold=self.hold_reason,
            clock=clock,
            changed=self._on_change,
            write_change=self.change_runs.run if self.change_runs else None,
            change_hold=self.change_hold,
            looked=lambda: self.change_runs is None or self.change_runs.looked,
        )
        self.outbox = outbox
        self.worker = OutboxWorker(outbox, self._deliver)
        #: Publishes what the owner approved. There is one wherever something writes changes.
        self.publisher: Publisher | None = None
        if self.change_runs is not None:
            self.publications = _outbox(PUBLISH_KIND, self._publication_expired)
            self.publisher = Publisher(
                settings=self.settings,
                tickets=self.store,
                changes=self.change_store,
                github=gh.GitHub(self._outside_pauses(runner), self.settings.repo),
                git=self.change_runs.repository,
                outbox=_Publications(self.publications, clock),
                stage_reply=self.engine.stage_reply,
                hold=self.change_hold,
                note_limit=self._note_limit,
                clock=clock,
                changed=self._on_change,
            )
            self.publish_worker = OutboxWorker(self.publications, self.publisher.deliver)
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self._start_failed = False
        self._next_poll_ms: int | None = None
        self._last_hold: str | None = None
        #: Whether tickets of an earlier setup were set aside already.
        self._set_aside = False
        #: Failures logged and not over yet: the loops meet them every few seconds.
        self._logged: set[str] = set()
        #: GitHub asked to be left alone until then. For reads and posts alike.
        self._paused_until_ms = 0
        #: The ticket that runs now, its session and its task.
        self._running: tuple[str, str, str] | None = None

    def _open_changes(
        self,
        work: Any,
        repository: Repository | None,
        new_checks: Callable[[], CheckRunner] | None,
    ) -> ChangeRuns:
        """What writes changes. Nothing is made on the disk before a run needs it."""
        from agentos.paths import default_agentos_home, gateway_state_dir
        from agentos.sandbox.sensitive_paths import protect_secret_path

        login = Path(work.github.gh_config_dir or "").expanduser()
        # Beside the database that says which commits stay, and under the folder that one
        # gateway holds at a time: another one would delete what it knows nothing of.
        state = gateway_state_dir(self._config).absolute()
        protect_secret_path(state / "work" / "repos")  # wherever that is
        # Its folders are refused behind a link, so follow one now.
        folder = (state / "work").resolve()
        # Not everything the gateway keeps goes by the same spelling: some of it follows a "~".
        private = [default_agentos_home(), login, state]
        private += [gateway_state_dir(self._config).expanduser()]

        def checks() -> CheckRunner:
            return CheckRunner(
                work.change.check_command,
                timeout_s=work.change.check_timeout_minutes * 60.0,
                read_paths=work.change.check_read_paths,
                private=private,
            )

        return ChangeRuns(
            work,
            folder=folder,
            repository=repository
            or Repository(
                folder / "repos",
                self.settings.repo,
                login=gh_login(self._which("gh") or "gh", str(login)),
            ),
            new_checks=new_checks or checks,
            private=private,
            store=self.store,
            changes=self.change_store,
            turn=self._write_turn,
            settle=self._settle,
            hold=self.change_hold,
            clean=self._clean,
            clock=self._clock,
            which=self._which,
        )

    # ── the one gate ─────────────────────────────────────────────────────────

    def hold_reason(self) -> str | None:
        """Why nothing is read, run or posted right now, or ``None``."""
        try:
            if self._start_failed:
                return "start_failed"
            if kept_until_restart(self._config) != self._in_use:
                if self._config.work.enabled or self._in_use[0].enabled:
                    return "restart_needed"
            reason = blocked_reason(self._config, which=self._which)
        except Exception:  # noqa: BLE001 - a check that cannot be made does not pass
            self._log_once("work.check_failed")
            return "check_failed"
        self._logged.discard("work.check_failed")
        return reason or ("safe_mode" if self._safe_mode_active() else None)

    def change_hold(self) -> str | None:
        """Why no change is written or published right now, or ``None``.

        Answers go on while only this holds. What the machine lacks is what the run loop
        saw last (``ChangeRuns.look``); before its first look nothing is known to.
        """
        work = self._in_use[0]
        reason = setup_reason(work, available=self._changes_available) or self.hold_reason()
        if reason is not None or self.change_runs is None:
            return reason
        left = ticket_tools_left(self._config, work.agent_id, work_tree=self.change_runs.trees)
        return "change_tools_reduced" if left != CHANGE_TOOLS else self.change_runs.held

    def _gate(self) -> str | None:
        """:meth:`hold_reason`, telling clients when it is not what it was the last time."""
        hold = self.hold_reason()
        if hold != self._last_hold:
            self._last_hold = hold
            log.info("work.held" if hold else "work.reading", reason=hold)
            self._changes("source")
        return hold

    async def _ready(self) -> bool:
        """Whether the setup holds. Asked before every read, every run and every post.

        The first time it does, what belongs to an earlier setup is set aside.
        """
        if self._gate() is not None:
            return False
        if not self._set_aside:
            await self.engine.set_aside()
            self._set_aside = True
        return True

    def _log_once(self, event: str) -> None:
        if event not in self._logged:
            self._logged.add(event)
            log.warning(event, exc_info=True)

    # ── loops ────────────────────────────────────────────────────────────────

    async def start(self) -> None:
        if not self._in_use[0].enabled or self._tasks:
            return
        try:
            row = await self.store.source(SOURCE) or {}
            # Not longer than any pause can be: the clock may have been wrong.
            latest = self._clock() + int(gh.MAX_LIMIT_PAUSE_S * 1000)
            self._paused_until_ms = min(int(row.get("paused_until_ms") or 0), latest)
            await self.engine.recover()
            await self.outbox.recover()
            if self.publisher is not None:
                await self.publications.recover()
        except Exception:
            self._start_failed = True
            self._changes("source")
            raise
        self._tasks = [
            asyncio.create_task(self._poll_loop(), name="work-poll"),
            asyncio.create_task(self._run_loop(), name="work-run"),
            asyncio.create_task(self._post_loop(), name="work-post"),
        ]
        if self.publisher is not None:
            # Apart from the replies: a push may take minutes.
            self._tasks.append(asyncio.create_task(self._publish_loop(), name="work-publish"))

    async def close(self) -> None:
        """Stop reading, running and posting. What is unfinished continues at the next start.

        A run under way is cancelled at once: waiting for it would hold the
        shutdown up for an answer that is worked out again anyway. Nor does a
        loop that cannot end, for example because the database is locked.
        """
        left, self._tasks = set(self._tasks), []
        for _ in range(CLOSE_TRIES):
            if left:
                for task in left:
                    task.cancel()
                _ended, left = await asyncio.wait(left, timeout=CLOSE_WAIT_S)
        if left:
            log.warning("work.close_timed_out", tasks=sorted(task.get_name() for task in left))
        self._changes.close()

    @staticmethod
    def _end_if_cancelled() -> None:
        """End the loop that calls this once it was cancelled.

        An error met while a step is cancelled takes the place of the
        cancellation, and what handles errors would let the loop go on.
        """
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise asyncio.CancelledError

    async def _poll_loop(self) -> None:
        while True:
            pause = await self.poll_once()
            self._end_if_cancelled()
            self._next_poll_ms = self._clock() + int(pause * 1000)
            await asyncio.sleep(pause)

    async def poll_once(self) -> float:
        """One read of the source; the seconds to wait before the next one."""
        try:
            if not await self._ready():
                return self.poll_seconds
            if (left := self._pause_left_s()) > 0:
                return left
            await self.engine.poll()
        except (gh.GitHubError, AccountMismatchError) as exc:
            await self._note_limit(exc)
            return await self._failed(str(exc))
        except Exception as exc:  # noqa: BLE001 - the source must never take the gateway down
            log.warning("work.poll_failed", exc_info=True)
            return await self._failed(f"internal: {type(exc).__name__}")
        self._wake.set()
        return self.poll_seconds

    async def _failed(self, error: str) -> float:
        failures = 1
        try:
            failures = await self.store.note_failure(SOURCE, now_ms=self._clock(), error=error)
        except Exception:  # noqa: BLE001 - the database may be what failed
            log.warning("work.failure_not_recorded", exc_info=True)
        self._changes("source")
        longest = max(MAX_BACKOFF_S, self.poll_seconds)
        backoff = min(self.poll_seconds * float(2 ** min(failures, 10)), longest)
        return max(backoff, self._pause_left_s())

    def _pause_left_s(self) -> float:
        return (self._paused_until_ms - self._clock()) / 1000

    def _outside_pauses(self, run: gh.Runner) -> gh.Runner:
        """*run*, but no call while GitHub asks to be left alone.

        A publication takes minutes, and the pause can begin in the middle of it.
        """

        async def _run(args: Sequence[str], stdin: bytes | None) -> gh.GhResult:
            if self._pause_left_s() > 0:
                raise gh.GitHubError(gh.RATE_LIMITED)
            return await run(args, stdin)

        return _run

    async def _note_limit(self, exc: Exception) -> None:
        """Leave GitHub alone for as long as it asked, in every loop and after a restart."""
        if not isinstance(exc, gh.GitHubError) or exc.code != gh.RATE_LIMITED:
            return
        if exc.pause_s is None:
            return  # not GitHub's own word: a pause was on already
        pause_s = max(exc.pause_s, gh.MIN_LIMIT_PAUSE_S)
        until = self._clock() + int(pause_s * 1000)
        self._paused_until_ms = max(self._paused_until_ms, until)
        try:
            await self.store.set_source(
                SOURCE, now_ms=self._clock(), paused_until_ms=self._paused_until_ms
            )
        except Exception:  # noqa: BLE001 - the pause holds all the same, until a restart
            log.warning("work.pause_not_recorded", exc_info=True)

    async def _run_loop(self) -> None:
        while True:
            pause = await self.run_waiting()
            self._end_if_cancelled()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(pause):
                    await self._wake.wait()
            self._wake.clear()

    async def _changes_ready(self) -> None:
        """Before every run, and with none under way: look at the machine, and clear up."""
        if self.change_runs is None:
            return
        try:
            before = self.change_hold()
            # Not while something else holds: a look may start a process.
            if before in (None, self.change_runs.held):
                await self.change_runs.look()
                if self.change_hold() != before:
                    self._changes("source")
            await self.change_runs.tidy()
            self._logged.discard("work.changes_not_ready")
        except Exception:  # noqa: BLE001 - questions are answered all the same
            self._log_once("work.changes_not_ready")

    async def run_waiting(self) -> float:
        """Run every waiting ticket, one after another; the seconds to wait before looking again."""
        try:
            while True:
                await self._changes_ready()
                if not (self._runtime.admitting and await self._ready()):
                    break
                if not await self.engine.run_next():
                    if self.change_runs is not None:
                        await self.change_runs.sweep()
                    break
        except RunSpoiledError as exc:
            log.info("work.run_thrown_away", reason=str(exc))
            self._wake.clear()
        except Exception:  # noqa: BLE001 - the ticket keeps its state; look again later
            log.warning("work.run_failed", exc_info=True)
            # The attempt itself reported changes; they must not cut the pause short.
            self._wake.clear()
        return IDLE_CHECK_S

    async def _post_loop(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.outbox.prune()
            for _ in range(PRUNE_EVERY):
                await self.post_waiting()
                self._end_if_cancelled()
                await asyncio.sleep(POST_CHECK_S)

    async def post_waiting(self) -> None:
        """Post what is due, while the setup holds and GitHub does not ask for a pause."""
        try:
            if await self._ready() and self._pause_left_s() <= 0:
                await self.worker.run_once()
            self._logged.discard("work.post_failed")
        except Exception:  # noqa: BLE001 - the rows stay; look again later
            self._log_once("work.post_failed")

    async def _publish_loop(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.publications.prune()
            for _ in range(PRUNE_EVERY):
                await self.publish_waiting()
                self._end_if_cancelled()
                await asyncio.sleep(POST_CHECK_S)

    async def publish_waiting(self) -> None:
        """Publish what is approved, while changes are not held and GitHub asks for no pause.

        Until the first look at this machine nobody knows whether it holds them, so nothing
        goes out before that. A look ends within a minute, unless a folder of
        ``check_read_paths`` is on a drive that does not answer.

        An approval ends after its seven days all the same (``stage``). Changes may be
        switched off for good, and then nothing else gives the change back to the owner.
        """
        if self.publisher is None or self.change_runs is None:
            return
        try:
            if await self._ready():
                if self.change_hold() is not None or not self.change_runs.looked:
                    await self.publisher.stage()
                elif self._pause_left_s() <= 0:
                    await self.publisher.stage()
                    await self.publish_worker.run_once()
            self._logged.discard("work.publish_failed")
        except Exception:  # noqa: BLE001 - the changes stay approved; look again later
            self._log_once("work.publish_failed")

    def now_ms(self) -> int:
        return self._clock()

    def changed(self, *reasons: str) -> None:
        """Something ``work.*`` shows was written outside the engine."""
        for reason in reasons:
            self._on_change(reason)

    def _on_change(self, reason: str) -> None:
        self._changes(reason)
        if reason == "tickets":
            self._wake.set()
        if reason == "changes" and self.change_runs is not None:
            self.change_runs.untidy = True
            self._wake.set()

    # ── one turn ─────────────────────────────────────────────────────────────

    def _workspace(self) -> Path:
        from agentos.agents.scope import resolve_agent_workspace_dir

        return Path(resolve_agent_workspace_dir(self.settings.agent_id, self._config)).expanduser()

    async def _start_turn(
        self, ticket: Row, events: Sequence[Row], earlier: Sequence[Row]
    ) -> RunResult:
        """The turn that answers, on a message built from the work tables alone."""
        from agentos.safety.injection_guard import wrap_untrusted_boundary

        workspace = self._workspace()
        listing = await asyncio.to_thread(clone_listing, workspace)
        message = ticket_message(
            ticket, events, earlier=earlier, fence=wrap_untrusted_boundary, listing=listing
        )
        return await self._run_turn(ticket, message, workspace)

    async def _write_turn(self, ticket: Row, message: str, work_tree: Path) -> RunResult:
        """The turn that writes a change, in *work_tree*."""
        if not self._runtime.admitting:
            return RunResult(put_back=True)  # the gateway is about to stop
        return await self._run_turn(ticket, message, self._workspace(), work_tree)

    async def _run_turn(
        self, ticket: Row, message: str, workspace: Path, work_tree: Path | None = None
    ) -> RunResult:
        """One turn in a session of its own. *workspace* is the agent's."""
        from agentos.gateway.routing import build_work_route_envelope
        from agentos.session.models import AgentTaskStatus

        ticket_id, session_key = ticket["ticket_id"], ticket["session_key"]
        timeout_s = self._run_timeout_s if work_tree is None else self._change_timeout_s
        envelope = build_work_route_envelope(
            ticket_id=ticket_id,
            session_key=session_key,
            agent_id=self.settings.agent_id,
            work_tree=work_tree,
        )
        if await self._sessions.get_session(session_key) is not None:
            raise RunSpoiledError("session_exists")  # somebody else made it
        await self._sessions.get_or_create(
            session_key,
            agent_id=self.settings.agent_id,
            display_name=f"GitHub: {ticket['repo']}#{ticket['number']} (run {ticket['attempt']})",
        )
        entry = await self._sessions.append_message(
            session_key, role="user", content=message, provenance=envelope.input_provenance
        )

        async def _check() -> str | None:
            """What the turn has read by now that it must not have."""
            if reason := self.hold_reason():
                return reason
            if self._workspace() != workspace:
                return "workspace_changed"
            rows = await self._sessions.read_recent_transcript(session_key, 50)
            own = (entry.message_id, _PROGRESS_ROW)
            if any(not str(row["message_id"]).startswith(own) for row in rows):
                return WRITTEN_INTO
            return None

        text = _TurnText(_check)
        handle = await self._runtime.enqueue(
            envelope,
            entry.content,
            mode="followup",
            run_kind=run_kinds.WORK_TURN,
            no_memory_capture=True,
            persisted_user_message_id=entry.message_id,
            stream_event_sink=text,
            idempotency_key=f"{ticket_id}:{ticket['attempt']}",
        )
        self._running = (ticket_id, session_key, handle.task_id)
        try:
            current = await self.store.ticket(ticket_id)
            if current is None or current["ended_at_ms"] is not None:
                # Stopped before there was a task to cancel.
                await self._cancel_turn(ticket_id)
            record = await self._runtime.wait(handle.task_id, timeout=timeout_s)
        except TimeoutError:
            await self._cancel_turn(ticket_id)
            return RunResult(failed="timed_out")
        except BaseException:
            # Never leave the turn going on its own: the ticket will run again.
            await self._cancel_turn(ticket_id)
            raise
        finally:
            self._running = None
        spoiled = text.spoiled
        failed = (AgentTaskStatus.FAILED, AgentTaskStatus.TIMEOUT, AgentTaskStatus.BLOCKED)
        if spoiled == WRITTEN_INTO and record.status in failed:
            # There is no answer to protect, and a turn that fails writes a row about it.
            spoiled = None
        if work_tree is not None:
            if self.hold_reason() is not None:
                return RunResult(put_back=True)
            if record.status == AgentTaskStatus.SUCCEEDED:
                # Once more, for all of it: somebody may have written later than that.
                rows = await self._sessions.read_transcript(session_key)
                if any(_a_message(row, entry.message_id) for row in rows):
                    spoiled = spoiled or WRITTEN_INTO
        if spoiled := spoiled or self.hold_reason():
            raise RunSpoiledError(spoiled)
        if record.status != AgentTaskStatus.SUCCEEDED:
            return RunResult(failed="run_failed")
        return RunResult(answer=text.answer())

    async def _cancel_run(self, ticket_id: str) -> None:
        """The ticket was stopped: end what runs for it, at whatever step it is."""
        await self._cancel_turn(ticket_id)
        if self.change_runs is not None:
            self.change_runs.cancel(ticket_id)

    async def _cancel_turn(self, ticket_id: str) -> None:
        """Cancel the run of *ticket_id*, if that is what runs now."""
        from agentos.gateway.run_abort import abort_session_runs

        if self._running is None or self._running[0] != ticket_id:
            return
        # Nothing is looked up here: the database may be why the run is given up.
        _ticket, session_key, task_id = self._running
        try:
            await abort_session_runs(
                self._runtime,
                session_key,
                session_manager=self._sessions,
                source="work",
                reason="work_stopped",
                runs=[task_id],
            )
        except Exception:  # noqa: BLE001 - its answer is not used either way
            log.warning("work.cancel_failed", ticket_id=ticket_id, exc_info=True)

    def _clean(self, answer: str, work_tree: Path | None = None) -> str:
        from agentos.redact import redact_sensitive_text

        folders = [(self._workspace(), "", "the workspace")]
        if work_tree is not None:
            folders.append((work_tree, "", "the repository"))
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
        if self._pause_left_s() > 0:
            raise gh.GitHubError(gh.RATE_LIMITED)  # an earlier one of this round was refused
        try:
            await self.engine.deliver(row, report)
        except gh.GitHubError as exc:
            await self._note_limit(exc)
            raise

    async def _settle(self, ticket_id: str) -> str | None:
        """Before another version of a change: what of the earlier ones is public?"""
        assert self.publisher is not None
        return await self.publisher.settle(ticket_id)

    async def _publication_expired(self, row: Row, _reason: str) -> None:
        assert self.publisher is not None
        payload = row["payload"]
        await self.publisher.given_up(str(payload["ticket_id"]), int(payload["attempt"]))

    async def _reply_expired(self, row: Row, _reason: str) -> None:
        payload = row["payload"]
        await self.engine.reply_dropped(
            str(payload["ticket_id"]), int(payload["attempt"]), "reply_not_sent"
        )

    # ── what the owner sees ──────────────────────────────────────────────────

    async def status(self) -> dict[str, Any]:
        row = await self.store.source(SOURCE) or {}
        hold = self.hold_reason()
        held = self.change_hold()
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
            "lastOkAt": last_read_ms(row or None, self.settings.repo),
            "lastError": row.get("last_error"),
            "failures": int(row.get("failures") or 0),
            "nextPollAt": self._next_poll_ms if hold is None and self._tasks else None,
            "change": {
                "state": "ready" if held is None else "off" if held == DISABLED else "blocked",
                "reason": held,
            },
        }

    async def stop_ticket(self, ticket_id: str) -> tuple[Row | None, bool]:
        ticket, stopped = await self.engine.stop(ticket_id, by="operator")
        if stopped and await self.change_store.latest([ticket_id]):
            self._on_change("changes")
        return ticket, stopped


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
