"""``sessions_spawn(runtime="acp")`` and ACP-aware ``sessions_send``.

The tool modules keep only a few-line branch; everything ACP-specific lives
here. A spawn creates a child session row keyed ``agent:<owner>:acp:<8hex>``
whose ``origin`` carries the harness spec, appends the task to the child
transcript and enqueues it on the task runtime with ``run_kind="acp"`` --
the same path a subagent takes, so depth / ``max_children`` gates, the
completion announce and the parent wake behave identically.

Spawn planning runs in a fixed order: resolve the harness, check policy,
resolve and confine ``cwd``, optionally create a managed worktree, and only
resume a harness session the requester (or one of its children) owns.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import structlog

from agentos import run_kinds
from agentos.acp.attachments import discard_snapshots, names_snapshots
from agentos.acp.policy import (
    JOB_GRANT_ORIGIN_KEY,
    MANAGED_WORKTREE_ORIGIN_KEY,
    OWNER_ROOT_ORIGIN_KEY,
    PermissionMode,
    bound_origin,
    stricter_mode,
)
from agentos.acp.registry import get_harness, normalize_agent_id
from agentos.acp.types import AcpAgentNotAllowedError, AcpError
from agentos.display_text import quoted
from agentos.gateway.acp_wiring import acp_config_of, acp_state_dir
from agentos.gateway.approval_custody import note_child_requester
from agentos.gateway.routing import PARENT_COLLECTS_METADATA_KEY
from agentos.paths import gateway_state_dir, media_root_from_config
from agentos.permission_modes import Verdict, public_mode_name
from agentos.session.attempts import ATTEMPT_ORIGIN_KEY
from agentos.session.keys import build_acp_session_key, is_acp_key, parse_agent_id
from agentos.session.keys import normalize_agent_id as normalize_owner_agent_id
from agentos.session_messaging import envelope as peer_envelope
from agentos.session_messaging import policy as messaging_policy
from agentos.session_messaging import queue_modes as messaging_modes
from agentos.session_messaging import service as messaging_service
from agentos.tools import output_schema as output_schema_mod
from agentos.tools.authority import (
    api_restricted,
    authority_from_context,
    browser_chain,
    context_elevated,
    context_root_ref,
    follows_live_unlock,
    operator_root,
)
from agentos.tools.chain_workspace import chain_workspace
from agentos.tools.job_grants import context_grant, context_grant_ref
from agentos.tools.session_access import peer_turn_of, sender_of
from agentos.tools.types import (
    CallerKind,
    SafeToolError,
    ToolContext,
    ToolError,
    current_tool_context,
)

log = structlog.get_logger("agentos.tools.acp_spawn")

#: What a scheduled run without a coding-harness grant is told.
SCHEDULED_RUN_REFUSAL = (
    "runtime='acp' is unavailable in a scheduled run and its subagents; use runtime='subagent'"
)

_VALID_MODES = ("persistent", "oneshot")
_SEND_MODES = ("followup", "steer")
_SUPERSEDED_KEEP = 20


# --------------------------------------------------------------------------
# Config helpers
# --------------------------------------------------------------------------


def launch_overrides(acp_config: Any) -> dict[str, list[str]]:
    """``[acp.agents.<id>] command/args`` as ``resolve_launch`` overrides."""
    out: dict[str, list[str]] = {}
    agents = getattr(acp_config, "agents", None) or {}
    for agent_id, override in agents.items():
        command = getattr(override, "command", None)
        if command:
            out[normalize_agent_id(agent_id)] = [
                command,
                *list(getattr(override, "args", []) or []),
            ]
    return out


def _agent_allowed(acp_config: Any, agent_id: str) -> bool:
    allowed = list(getattr(acp_config, "allowed_agents", None) or ["*"])
    return "*" in allowed or agent_id in {normalize_agent_id(a) for a in allowed}


def _check_launch_rules(acp_config: Any, agent_id: str) -> None:
    if not getattr(acp_config, "enabled", True):
        raise AcpAgentNotAllowedError("ACP is disabled ([acp] enabled = false)")
    if get_harness(agent_id) is None and agent_id not in launch_overrides(acp_config):
        raise AcpAgentNotAllowedError(
            f"Unknown ACP harness '{agent_id}' (not in the registry and no [acp.agents.{agent_id}]"
            " command override)"
        )
    if not _agent_allowed(acp_config, agent_id):
        raise AcpAgentNotAllowedError(f"ACP harness '{agent_id}' is not in [acp] allowed_agents")


def check_spawn_allowed(
    acp_config: Any,
    agent_id: str,
    *,
    requester_ctx: Any,
    permission_mode: str | None = None,
    owner_agent: str | None = None,
    job_grant: bool = False,
) -> None:
    """Apply ``agentos.acp.policy.check_spawn_allowed`` plus the gateway-side checks.

    The local launch rules run first (an unknown harness id is refused even
    if it is allow-listed), then the policy module, then the sandbox check the
    policy module cannot see (whether the turn's own commands run sandboxed).
    A subagent in a chain you started yourself (``authority.operator_root``)
    counts as attended: its harness's prompts come to you. ``job_grant``: the
    requester is a scheduled run you granted this harness (see the policy module).
    """
    from agentos.acp.policy import check_spawn_allowed as policy_check_spawn_allowed

    _check_launch_rules(acp_config, agent_id)
    policy_check_spawn_allowed(
        acp_config,
        agent_id,
        requester_ctx=requester_ctx,
        permission_mode=permission_mode,
        attended=True if operator_root(requester_ctx) is not None else None,
        owner_agent=owner_agent,
        job_grant=job_grant,
    )
    refusal = acp_drive_refusal(requester_ctx, job_grant=job_grant)
    if refusal is not None:
        # The policy module already refused a requester without host tools
        # ("restricted_requester") or with its own confinement; what is left
        # here is an OpenAI-compatible API turn (or work it started), or a
        # turn whose commands run under the sandbox.
        raise AcpAgentNotAllowedError(
            f"ACP harness sessions run on the host with their own file and shell tools: {refusal}",
            agent_id=normalize_agent_id(agent_id),
            reason=(
                "api_requester"
                if isinstance(requester_ctx, ToolContext) and api_restricted(requester_ctx)
                else "sandboxed_requester"
            ),
        )


def harness_turn_mode(ctx: Any) -> str | None:
    """The ``permissions.mode`` name a harness of *ctx*'s chain follows, or ``None``.

    ``ask`` / ``auto`` / ``bypass`` for a turn in a chain you started yourself
    (``authority.operator_root``), read from the turn's own elevation after its
    ceiling (``authority.context_elevated``): your direct message is never above
    Auto and a subagent never above what its chain had. ``None`` for every other
    turn, and for one of yours that runs without a mode. Computed when a harness
    turn is bound and never stored: an unset ``[acp].owner_worktree_mode`` reads
    it (``acp.policy.derived_worktree_mode``).
    """
    if not isinstance(ctx, ToolContext) or operator_root(ctx) is None:
        return None
    return public_mode_name(context_elevated(ctx))


def harness_mode_cap(ctx: Any) -> PermissionMode | None:
    """The loosest ``[acp]`` mode a harness turn of *ctx* may run under, or ``None``.

    ``ask`` for any turn of a browser chat's chain (``authority.browser_chain``:
    the browser's own turn, a subagent at any depth, a goal, a wake, a turn sent
    to another session, a scheduled job) unless it follows that chat's live
    unlock now (``authority.follows_live_unlock``: only the browser's own turn,
    its subagents and their wakes, while the chat is unlocked). The harness then asks before
    an edit or a command, whatever ``[acp].permission_mode`` or an
    ``agent_permission_modes`` entry says. Work that outlives or leaves the
    browser's turn is capped whatever the chat's state. Read at every route into
    a harness and at the start of every harness turn, never kept on the row: an
    unlock lifts it from the next turn on, and a lock or a lapse brings it back.
    ``None`` for every other turn.
    """
    if not isinstance(ctx, ToolContext) or not browser_chain(ctx):
        return None
    if follows_live_unlock(ctx):
        return None
    return "ask"


def acp_drive_refusal(ctx: Any, *, job_grant: bool = False) -> str | None:
    """Why *ctx* may not start or drive an ACP harness, or ``None`` when it may.

    A harness runs on the host with its own shell and file tools, and none of
    our confinement reaches it. So an OpenAI-compatible API turn and the work
    it started (:func:`agentos.tools.authority.api_restricted`), a turn that is
    confined itself (its commands run under the sandbox, or it has workspace
    lockdown or write-deny globs), that inherited such confinement, or whose
    tool policy withholds a shell or file writes, cannot use one. Every route
    into a harness session (spawn, ``sessions_send``, ``subagents steer``)
    checks this. With *job_grant* (a scheduled run you granted the harness) the
    grant stands in for the run's own shell and file tools; the rest applies.
    """
    from agentos.acp.policy import requester_confined, requester_lacks_host_tools
    from agentos.tools.authority import turn_sandboxed

    if ctx is None:
        return None
    if isinstance(ctx, ToolContext) and api_restricted(ctx):
        return "an OpenAI-compatible API turn, and the work it started, cannot use one."
    if not job_grant and requester_lacks_host_tools(ctx):
        return "this context's tool policy withholds a shell or file writes."
    if requester_confined(ctx) or (isinstance(ctx, ToolContext) and turn_sandboxed(ctx)):
        return (
            "this context runs under the sandbox, workspace lockdown or write-deny globs, "
            "or was started by a turn that did."
        )
    return None


# --------------------------------------------------------------------------
# cwd confinement
# --------------------------------------------------------------------------


def _real(path: Path) -> Path:
    return Path(os.path.realpath(os.fspath(path)))


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def allowed_cwd_roots(
    *, workspace_dir: Path | None, acp_config: Any, state_dir: Path
) -> list[Path]:
    roots: list[Path] = []
    if workspace_dir is not None:
        roots.append(_real(workspace_dir))
    for raw in getattr(acp_config, "allowed_cwds", None) or []:
        if raw and str(raw).strip():
            roots.append(_real(Path(os.path.expanduser(str(raw).strip()))))
    roots.append(_real(state_dir / "worktrees"))
    return roots


def require_isolated_cwd(
    *,
    acp_config: Any,
    owner_agent: str,
    permission_mode: str,
    cwd: Path,
    worktree: bool,
    job_grant: bool = False,
) -> None:
    """Refuse an ``approve-all`` agent's spawn into a directory nobody set aside for it.

    An agent whose ``[acp].agent_permission_modes`` entry is ``approve-all`` or
    ``auto`` has harnesses that edit and run commands without asking, so they work in
    a fresh managed worktree (``worktree=true``) or under an ``[acp]
    allowed_cwds`` directory the owner listed, never the agent workspace.
    A scheduled job's granted harness (*job_grant*) does too, whatever its
    mode: nobody watches it.
    """
    from agentos.acp.policy import UNASKED_WRITE_MODES, agent_permission_mode

    if worktree:
        return
    if not job_grant and (
        permission_mode not in UNASKED_WRITE_MODES
        or agent_permission_mode(acp_config, owner_agent) not in UNASKED_WRITE_MODES
    ):
        return
    roots = [
        _real(Path(os.path.expanduser(str(raw).strip())))
        for raw in getattr(acp_config, "allowed_cwds", None) or []
        if raw and str(raw).strip()
    ]
    if any(_within(cwd, root) for root in roots):
        return
    if job_grant:
        raise ToolError(
            "ACP_WORKTREE_REQUIRED: a scheduled job's coding harness starts in a managed git "
            f"worktree or under [acp].allowed_cwds, and {cwd} is neither. Spawn again with "
            f"worktree=true (a managed git worktree of {cwd}; it must be a git repository) or "
            "with a cwd under [acp].allowed_cwds."
        )
    raise ToolError(
        f"ACP_WORKTREE_REQUIRED: agent {owner_agent!r}'s harnesses run with permission mode "
        f"{permission_mode!r} ([acp].agent_permission_modes), so they edit files and run commands "
        f"without asking. Spawn again with worktree=true (a managed git worktree of {cwd}) "
        "or with a cwd under [acp].allowed_cwds."
    )


def _in_git_checkout(path: Path) -> bool:
    """Whether *path* or a directory above it holds a ``.git`` entry."""
    return any((parent / ".git").exists() for parent in (path, *path.parents))


def resolve_spawn_cwd(
    cwd: str | None,
    *,
    workspace_dir: Path | None,
    acp_config: Any,
    state_dir: Path,
    project_dir: Path | None = None,
    worktree: bool = False,
) -> Path:
    """Resolve ``cwd`` (default: the agent workspace) and confine it to the
    workspace, ``[acp] allowed_cwds`` or the managed worktree root.

    *project_dir* is the workspace of the agent that started this chain
    (``tools.chain_workspace``), for a chain the gateway owner started or a
    scheduled job they granted harnesses. With *worktree* a harness may take a
    managed git worktree of it, and it is the default when the spawning agent's
    own workspace is not a git checkout. Without *worktree* it is refused like
    any other directory outside the workspace: the harness never works in that
    checkout itself.
    """
    if cwd and str(cwd).strip():
        raw = Path(os.path.expanduser(str(cwd).strip()))
        if not raw.is_absolute():
            if workspace_dir is None:
                raise ToolError("Relative cwd needs an agent workspace")
            raw = workspace_dir / raw
    elif (
        worktree
        and project_dir is not None
        and (workspace_dir is None or not _in_git_checkout(_real(workspace_dir)))
    ):
        raw = project_dir
    else:
        if workspace_dir is None:
            raise ToolError("No agent workspace; pass an absolute cwd")
        raw = workspace_dir
    resolved = _real(raw)
    if not resolved.is_dir():
        raise ToolError(f"cwd is not an existing directory: {resolved}")
    roots = allowed_cwd_roots(
        workspace_dir=workspace_dir, acp_config=acp_config, state_dir=state_dir
    )
    project = _real(project_dir) if project_dir is not None else None
    if worktree and project is not None:
        roots.append(project)
    if not any(_within(resolved, root) for root in roots):
        if project is not None and _within(resolved, project):
            raise ToolError(
                f"ACP_WORKTREE_REQUIRED: {resolved} is in the project this work was started "
                f"from ({project}), outside your own workspace. A coding harness works on it "
                "in a managed git worktree, never in the checkout itself: spawn again with "
                "worktree=true (cwd may stay as it is, or be omitted)."
            )
        raise ToolError(cwd_refusal_message(resolved, acp_config, workspace_dir=workspace_dir))
    return resolved


def _home_relative(path: Path) -> str:
    """``path`` as ``~/…`` with forward slashes when it is under the home
    directory (so the suggested config value reads the same on every OS),
    otherwise unchanged."""
    raw_home = os.path.expanduser("~")
    if not raw_home or raw_home in ("/", "~"):
        return str(path)
    for home in (Path(raw_home), _real(Path(raw_home))):
        try:
            rel = path.relative_to(home)
        except ValueError:
            continue
        return "~/" + rel.as_posix() if rel.parts else "~"
    return str(path)


def cwd_refusal_message(
    resolved: Path, acp_config: Any, *, workspace_dir: Path | None = None
) -> str:
    """Why ``cwd`` was refused, what to check first, and the exact command
    that allows the directory if the task really needs it.

    A refused cwd is often a wrong guess (a folder named in the task, such as
    ``agents/trading``, usually lives in the agent workspace), so the agent
    is told to check that before asking the user to widen access.
    ``config set`` replaces the whole list, so the suggested value keeps the
    directories already allowed.
    """
    existing = [
        str(raw).strip()
        for raw in getattr(acp_config, "allowed_cwds", None) or []
        if raw and str(raw).strip()
    ]
    wanted = _home_relative(resolved)
    value = json.dumps([*existing, wanted], ensure_ascii=False)
    workspace = f" ({_home_relative(_real(workspace_dir))})" if workspace_dir is not None else ""
    return (
        f"ACP_CWD_NOT_ALLOWED: cwd {resolved} is outside the agent workspace, the managed "
        "worktrees and [acp] allowed_cwds. First check that this is the right directory: a "
        "relative path or a folder named in the task (for example agents/...) usually lives "
        f"in the agent workspace{workspace}, so pass it relative to the workspace (or omit cwd) "
        "and spawn again. Only if the task really targets this directory: tell the user and "
        f"ask them to allow it with `agentos config set acp.allowed_cwds '{value}'` "
        "and then `agentos config reload`, both from their own terminal (the first writes "
        "the gateway's config file, the second applies this owner-only setting to the "
        "running gateway), then spawn again."
    )


# --------------------------------------------------------------------------
# Session-row helpers
# --------------------------------------------------------------------------


def _origin(row: Any) -> dict[str, Any]:
    value = row.get("origin") if isinstance(row, Mapping) else getattr(row, "origin", None)
    return dict(value) if isinstance(value, Mapping) else {}


def _field(row: Any, name: str) -> Any:
    return row.get(name) if isinstance(row, Mapping) else getattr(row, name, None)


async def _list_children(mgr: Any, parent_key: str) -> list[Any]:
    list_sessions = getattr(mgr, "list_sessions", None)
    if not callable(list_sessions):
        return []
    rows: list[Any] = []
    page = 0
    page_size = 100
    while True:
        try:
            batch = await list_sessions(
                spawned_by=parent_key, limit=page_size, offset=page * page_size
            )
        except TypeError:
            batch = [
                r
                for r in (await list_sessions(limit=200) or [])
                if _field(r, "spawned_by") == parent_key
            ]
            return rows + list(batch)
        if not batch:
            return rows
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
        page += 1


async def authorize_resume(
    mgr: Any, *, requester_key: str, resume_session_id: str
) -> dict[str, Any]:
    """The ACP origin that recorded ``resume_session_id`` for the requester
    or one of its children; raise when nobody it owns ever had it.

    The id is the harness's ACP session id (also accepted: the record id, or
    an id the child itself was resumed from). A parent that passes a child's
    *session key* (or its short hex) is told to ``sessions_send`` to that
    child instead: that resumes the same harness conversation, where a new
    spawn with a guessed id failed with ``resume_forbidden`` and the parent
    then started over from scratch.
    """
    wanted = resume_session_id.strip()
    candidates: list[Any] = []
    try:
        own = await mgr.get_session(requester_key)
    except Exception:  # noqa: BLE001
        own = None
    if own is not None:
        candidates.append(own)
    children = await _list_children(mgr, requester_key)
    candidates.extend(children)
    matches: list[dict[str, Any]] = []
    for row in candidates:
        origin = _origin(row)
        if origin.get("kind") != "acp":
            continue
        recorded = {
            str(origin.get(field) or "")
            for field in ("acp_session_id", "record_id", "resume_session_id")
        }
        if wanted in recorded - {""}:
            matches.append(origin)
    if matches:
        # Prefer a row that knows the harness session id the record resolves to.
        return next((o for o in matches if o.get("acp_session_id")), matches[0])
    for row in children:
        key = str(_field(row, "session_key") or "")
        if row_is_acp(row) and wanted and (wanted == key or key.endswith(":" + wanted)):
            raise ToolError(
                f'resume_forbidden: "{wanted}" is the session key of your harness child '
                f"{key}, not a harness session id. To continue that child, call "
                f'sessions_send(session_key="{key}", message=...): it resumes the same '
                "harness conversation. Do not spawn a new one."
            )
    raise ToolError(
        "resume_forbidden: resume_session_id was not recorded for this session or its "
        "children. To continue one of your harness children (finished or stopped), "
        "call sessions_send(session_key=<the child key>, message=...) - "
        'subagents(action="list") shows the keys. Do not spawn a new one.'
    )


# --------------------------------------------------------------------------
# Spawn
# --------------------------------------------------------------------------


async def _discard_worktree(info: dict[str, Any]) -> None:
    """Remove a worktree created for a spawn that then failed, with whatever
    its preparation copied into it (nobody has worked in it yet)."""
    from agentos.acp.worktree import WorktreeError, WorktreeInfo, remove_worktree

    try:
        await remove_worktree(WorktreeInfo(**info), force=True, delete_branch=True)
    except (WorktreeError, TypeError, OSError):
        log.warning("acp.spawn.worktree_cleanup_failed", path=info.get("path"), exc_info=True)


#: Statuses of a setup command's approval that the caller retries after.
_SETUP_APPROVAL_WAITING = ("approval_required", "approval_pending")
WORKTREE_SETUP_SOURCE = ".agentos/worktree.toml setup"


def _skip_preparation(info: Any, reason: str) -> None:
    """Leave *info* unprepared, saying why where the spawn result and the
    worktree report show it."""
    from agentos.acp.worktree import record_prep

    log.warning("acp.worktree.prep_skipped", path=info.path, reason=reason)
    info.prep = {"skipped": reason}
    record_prep(info.path, info.prep)


async def _prepare_worktree(
    info: Any,
    *,
    grant: Any,
    setup_approval_id: str | None,
    allowed_roots: Sequence[str | os.PathLike[str]] | None = None,
    managed_root: str | os.PathLike[str] | None = None,
) -> str | None:
    """Bring in what the repository's ``.agentos/worktree.toml`` /
    ``.worktreeinclude`` ask for, and clear its setup command with the caller.

    Files are copied and directories linked now (``acp.worktree.prepare_worktree``).
    The setup command goes through the caller's own ``exec_command`` checks
    (``shell.gate_command_for_later``) here, in the spawning call, and is
    recorded ``pending``: the child's first turn runs it in the worktree
    before the harness starts. The repository wrote it, not the agent or the
    owner, so it always needs approval: only Bypass mode, the approval queue's
    auto-approve setting or a scheduled run's ``approve-all`` grant run it
    without one (any other grant is refused: the job's harness may run
    commands unasked only then). The approval names the repository and the
    commit the worktree was cut at, with the files copied in and the
    directories shared, and holds only for that commit and those bytes.
    Preparation is skipped, saying so (``info.prep["skipped"]``), when the
    repository has a config but its main checkout cannot be found or is
    outside *allowed_roots*. Returns the tool result when the approval is
    still open (the worktree is removed; spawning again with the same
    ``worktree_name`` and ``setup_approval_id`` picks the approval up). Any
    refusal removes the worktree and raises.
    """
    from agentos.acp.worktree import (
        WorktreeError,
        WorktreePrepError,
        head_commit,
        load_worktree_config,
        main_checkout,
        prepare_worktree,
        record_prep,
        setup_record,
    )
    from agentos.tools.builtin.shell import gate_command_for_later
    from agentos.tools.types import UnsupportedSurfaceError

    try:
        # Read from the repository's main checkout, never from the worktree the
        # new one was cut from: a harness may write a managed worktree freely.
        # Never one under *managed_root*: a harness writes those.
        found = await main_checkout(info.repo_root, managed_root=managed_root)
        main = found.path
        skipped: str | None = None
        if main is None:
            if found.bare and load_worktree_config(info.repo_root) is not None:
                raise WorktreePrepError(
                    f"{info.repo_root} is a worktree of a bare repository: there is no main "
                    "checkout to read .agentos/worktree.toml / .worktreeinclude from, and a "
                    "worktree's own copy is not used"
                )
            if load_worktree_config(info.repo_root) is not None:
                skipped = (
                    f"the main checkout of {info.repo_root} could not be found (it is read "
                    "only from a directory at or above the one asked for that holds the "
                    "repository's own .git directory: a linked worktree outside it, a "
                    "submodule or a separate git directory has none), so "
                    ".agentos/worktree.toml / .worktreeinclude were not read: a worktree's own "
                    "copy is not used. Nothing was copied, linked or set up."
                )
            config = None
        elif allowed_roots is not None and not any(
            _within(main, _real(Path(root))) for root in allowed_roots
        ):
            if load_worktree_config(main) is not None:
                skipped = (
                    f"the repository's main checkout {main}, where .agentos/worktree.toml / "
                    ".worktreeinclude are read from, is outside the directories a harness may "
                    "use here (the workspace, the project, [acp] allowed_cwds). Nothing was "
                    "copied, linked or set up; the owner can add it to [acp] allowed_cwds."
                )
            config = None
        else:
            config = load_worktree_config(main)
        if skipped is not None:
            _skip_preparation(info, skipped)
            return None
        if main is None or config is None or config.empty:
            if setup_approval_id:
                raise ToolError(
                    "setup_approval_id: this repository has no setup command "
                    "(.agentos/worktree.toml setup)"
                )
            return None
        prep = await prepare_worktree(info, config, main=main)
        if config.setup:
            if grant is not None and grant.permission_mode != "approve-all":
                raise ToolError(
                    "ACP_WORKTREE_SETUP_REFUSED: this repository's worktree setup command "
                    f"({config.setup!r}) runs only for a scheduled job whose harness grant is "
                    f"approve-all; this job's is {grant.permission_mode!r}. Ask the owner to "
                    f"change it with `agentos cron update {grant.job_id} --acp "
                    f"{','.join(sorted(grant.agents))} --acp-mode approve-all` "
                    "from their own terminal."
                )
            base_commit = await head_commit(info.path)
            try:
                response = await gate_command_for_later(
                    config.setup,
                    info.path,
                    approval_id=setup_approval_id,
                    require_approval=True,
                    granted=grant is not None,
                    source={
                        "source": WORKTREE_SETUP_SOURCE,
                        "repo": str(main),
                        "base_ref": str(info.base_ref),
                        "base_commit": base_commit,
                        "include": ", ".join(config.include) or "-",
                        "include_sha256": str(prep.get("copied_sha256") or ""),
                        "shared_dirs": ", ".join(config.shared_dirs) or "-",
                    },
                    warning=(
                        "This command comes from the repository, not from the agent. It runs in "
                        f"a new worktree at commit {base_commit[:12]}. It is the setup command in "
                        f"{_quoted_path(main / '.agentos' / 'worktree.toml')}, and the worktree "
                        f"was made from {quoted(info.base_ref)}"
                        + _setup_inputs_note(config, main)
                        + ". Approve it only if you trust this repository at that commit "
                        "and those files."
                    ),
                    tool_name="worktree_setup",
                )
            except UnsupportedSurfaceError as exc:
                raise ToolError(
                    f"ACP_WORKTREE_SETUP_REFUSED: the repository's worktree setup command "
                    f"({config.setup!r}) needs approval and nobody can give it here: {exc}"
                ) from exc
            if response is not None:
                status = str(response.get("status") or "")
                if status in _SETUP_APPROVAL_WAITING:
                    await _discard_worktree(info.to_dict())
                    return json.dumps(
                        {
                            **response,
                            "message": (
                                "This repository's worktree setup command "
                                f"({WORKTREE_SETUP_SOURCE}) needs approval before the harness "
                                "can start; the worktree was not kept. Once it is approved, "
                                "call sessions_spawn again with the same arguments plus "
                                f'worktree_name="{info.name}" and '
                                f'setup_approval_id="{response.get("approval_id")}".'
                            ),
                        }
                    )
                raise ToolError(
                    f"ACP_WORKTREE_SETUP_REFUSED: the repository's worktree setup command "
                    f"({config.setup!r}) was not allowed ({status or 'blocked'}): "
                    f"{response.get('message') or response.get('reason') or ''}".rstrip(": ")
                )
            prep["setup"] = setup_record(config)
        info.prep = prep
        record_prep(info.path, prep)
    except WorktreeError as exc:
        await _discard_worktree(info.to_dict())
        raise ToolError(f"{exc.code}: {exc}") from exc
    except BaseException:
        await _discard_worktree(info.to_dict())
        raise
    return None


#: The longest path Linux opens, so a real one stands on the setup card whole.
_PATH_CHARS = 4096


def _quoted_path(path: Path) -> str:
    """*path* for the setup card: an agent can have chosen a directory's name in it."""
    return quoted(path.as_posix(), _PATH_CHARS)


def _setup_inputs_note(config: Any, main: Path) -> str:
    """What else the setup command reads from the main checkout, for its card."""
    parts = []
    if config.include:
        parts.append(
            f"; it runs with these ignored files copied in from {_quoted_path(main)} "
            "(bound to this approval by content): "
            f"{', '.join(quoted(name, _PATH_CHARS) for name in config.include)}"
        )
    if config.shared_dirs:
        parts.append(
            f"; these directories are linked to those in {_quoted_path(main)}, as they are "
            f"when it runs: {', '.join(quoted(name, _PATH_CHARS) for name in config.shared_dirs)}"
        )
    return "".join(parts)


#: Most files one spawn hands the harness (the gateway's per-message cap,
#: ``agentos.contracts.attachments.MAX_ATTACHMENTS``).
MAX_SPAWN_ATTACHMENTS = 10
#: Most bytes one spawn hands the harness: the images read at spawn plus the
#: turn's forwarded files (the gateway's per-message cap,
#: ``agentos.contracts.attachments.MAX_TOTAL_ATTACHMENT_BYTES``).
MAX_SPAWN_ATTACHMENT_BYTES = 60 * 1024 * 1024


def _snapshot_image(path: Path, raw: str) -> bytes | None:
    """The bytes of the checked image at *path*, read now; ``None`` if too big.

    Read here, right after the checks, and carried to the harness turn as a
    snapshot file (:func:`stage_spawn_attachments`): the turn never opens the
    path again, so a file swapped in later is not what the harness gets. A
    link, FIFO or device at *path* is refused, never followed or waited on, and
    so is a link that replaced a directory on the way there; an
    image over the inline cap is not read at all and goes as a file link.
    """
    from agentos.acp.attachments import MAX_INLINE_IMAGE_BYTES, read_regular_file

    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ToolError(f"attachments: file not found: {raw}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ToolError(f"attachments: {raw} is not a regular file and cannot be attached")
    if info.st_size > MAX_INLINE_IMAGE_BYTES:
        return None
    payload = read_regular_file(path, MAX_INLINE_IMAGE_BYTES, checked=True)
    if payload is None:
        raise ToolError(f"attachments: {raw} changed while it was read; attach it again")
    return payload


def _attachment_from_path(raw: str) -> dict[str, Any]:
    """A file the caller named, checked as ``read_file`` checks it.

    An image the harness takes inline is read here (its bytes go to a snapshot
    file once the child exists); any other file goes as a path the harness
    opens with its own permissions.
    """
    import mimetypes

    from agentos.acp.attachments import INLINE_IMAGE_TYPES
    from agentos.tools.builtin import filesystem

    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("attachments entries must be non-empty file paths")
    path = filesystem._resolve_path(raw.strip()).resolve()
    marker, _action, verdict = filesystem._protected_path(path)
    if marker is not None and verdict is not Verdict.ALLOW:
        raise ToolError(f"attachments: {raw} is a protected path and cannot be attached")
    filesystem._gate_workspace_strict_read("sessions_spawn", path, raw)
    if not path.is_file():
        raise ToolError(f"attachments: file not found: {raw}")
    mime = mimetypes.guess_type(path.name)[0]
    if mime in INLINE_IMAGE_TYPES:
        payload = _snapshot_image(path, raw)
        if payload is not None:
            return {"type": mime, "data": payload, "name": path.name}
    kind = "image" if mime is not None and mime.startswith("image/") else "file"
    item: dict[str, Any] = {"type": kind, "path": str(path), "name": path.name}
    if mime:
        item["mime_type"] = mime
    return item


def _attachment_bytes(att: dict[str, Any]) -> int:
    """How many bytes *att* hands the harness, as far as the gateway reads it."""
    data = att.get("data")
    if isinstance(data, (bytes, bytearray)):
        return len(data)
    if isinstance(data, str):
        return len(data) * 3 // 4
    size = att.get("size")
    return size if isinstance(size, int) and size > 0 else 0


def forwards_turn_attachments(ctx: Any, forward: bool | None) -> bool:
    """Whether a spawn from *ctx* takes the files attached to the turn's message.

    By default only in a chain you started yourself (``authority.operator_root``):
    a message from a channel contact, an API or hook caller, an agent's
    connection or a scheduled job does not push its files into a coding harness
    unless the agent names them in ``attachments``. Asking for them there is
    refused.
    """
    owner = isinstance(ctx, ToolContext) and operator_root(ctx) is not None
    if forward is None:
        return owner
    if forward and not owner and getattr(ctx, "turn_attachments", None):
        raise ToolError(
            "forward_attachments: the files attached to this turn's message are forwarded "
            "only in a chain you started yourself; name the files to send in attachments"
        )
    return bool(forward) and owner


def spawn_attachments(
    ctx: Any, paths: list[str] | None, *, forward: bool | None
) -> list[dict[str, Any]]:
    """The attachments a harness child's first prompt carries.

    The files attached to the message the spawning turn answers (when
    :func:`forwards_turn_attachments`), then the files the caller named in
    *paths*. The gateway turns them into ACP prompt blocks when the child's
    turn runs (``agentos.acp.attachments``). Blocking file IO: call it off the
    event loop.
    """
    if paths is not None and not isinstance(paths, list):
        raise ToolError("attachments must be a list of file paths")
    out: list[dict[str, Any]] = []
    if forwards_turn_attachments(ctx, forward):
        out.extend(dict(att) for att in ctx.turn_attachments or [] if isinstance(att, dict))
    if len(out) + len(paths or []) > MAX_SPAWN_ATTACHMENTS:
        raise ToolError(
            f"at most {MAX_SPAWN_ATTACHMENTS} attachments per spawn "
            f"({len(out) + len(paths or [])} given)"
        )
    total = sum(_attachment_bytes(att) for att in out)
    _check_spawn_bytes(total)
    for raw in paths or []:
        out.append(_attachment_from_path(raw))
        total += _attachment_bytes(out[-1])
        _check_spawn_bytes(total)
    return out


def stage_spawn_attachments(
    items: list[dict[str, Any]], media_root: Path, session_id: str | None, state_dir: Path
) -> list[dict[str, Any]]:
    """*items* with every byte payload moved to a snapshot file.

    The bytes go under the child session's own copy directory
    (``acp.attachments.write_snapshot``) and the item keeps only the file's
    name, so a queued spawn holds no attachment bytes. An item whose bytes
    cannot be decoded or written becomes a short note for the harness.
    Blocking file IO: call it off the event loop.
    """
    import base64
    import binascii

    from agentos.acp.attachments import (
        SNAPSHOT_KEY,
        SnapshotsFullError,
        snapshot_owner,
        write_snapshot,
    )

    owner = snapshot_owner(state_dir)
    out: list[dict[str, Any]] = []
    try:
        for att in items:
            data = att.get("data")
            if not isinstance(data, (str, bytes, bytearray)):
                out.append(att)
                continue
            name = str(att.get("name") or att.get("filename") or "attachment")
            try:
                payload = (
                    bytes(data)
                    if isinstance(data, (bytes, bytearray))
                    else base64.b64decode(data, validate=True)
                )
                snapshot = write_snapshot(media_root, session_id, payload, owner=owner)
            except SnapshotsFullError:
                log.warning("acp.spawn.attachment_snapshots_full", name=name)
                out.append({"type": "text", "text": f"[attachment not sent: {name}]"})
                continue
            except (binascii.Error, ValueError, OSError):
                log.warning("acp.spawn.attachment_snapshot_failed", name=name, exc_info=True)
                out.append({"type": "text", "text": f"[attachment unavailable: {name}]"})
                continue
            staged = {key: value for key, value in att.items() if key != "data"}
            staged[SNAPSHOT_KEY] = snapshot
            staged["size"] = len(payload)
            out.append(staged)
    except BaseException:
        discard_snapshots(out)
        raise
    return out


async def _stage_off_loop(
    items: list[dict[str, Any]],
    media_root: Path,
    session_id: str | None,
    state_dir: Path,
    *,
    session_exists: Callable[[], Awaitable[bool]],
) -> list[dict[str, Any]]:
    """:func:`stage_spawn_attachments` in a worker thread, cancel-safe.

    Cancelling the spawn does not stop the thread: it still writes its
    snapshots. Those are deleted (and their bytes leave the cap) once it
    finishes, since no queued turn will ever read them.
    """
    staging = asyncio.ensure_future(
        _stage(items, media_root, session_id, state_dir, session_exists)
    )
    try:
        return await asyncio.shield(staging)
    except asyncio.CancelledError:
        staging.add_done_callback(_discard_unqueued)
        raise


async def _stage(
    items: list[dict[str, Any]],
    media_root: Path,
    session_id: str | None,
    state_dir: Path,
    session_exists: Callable[[], Awaitable[bool]],
) -> list[dict[str, Any]]:
    """The staged items, unless the session was removed meanwhile: then nothing is left."""
    from agentos.acp.attachments import remove_session_copies

    staged = await asyncio.to_thread(
        stage_spawn_attachments, items, media_root, session_id, state_dir
    )
    exists = False
    try:
        exists = await session_exists()
        if not exists:
            # Its removal came before the folder was made.
            await asyncio.to_thread(remove_session_copies, media_root, session_id)
    finally:
        if not exists:
            await asyncio.to_thread(discard_snapshots, staged)
    if exists:
        return staged
    # Without the session's row the turn would go to the agent's own model, not
    # to the harness.
    raise ToolError(
        "the new session was removed while its attachments were being copied; nothing was started"
    )


def _discard_unqueued(staging: asyncio.Future[list[dict[str, Any]]]) -> None:
    if staging.cancelled() or staging.exception() is not None:
        return
    staged = staging.result()
    if names_snapshots(staged):
        # Off the event loop, like every other snapshot delete.
        asyncio.get_running_loop().run_in_executor(None, discard_snapshots, staged)


def _check_snapshot_room(items: list[dict[str, Any]]) -> None:
    """Refuse a spawn whose image bytes would take the waiting snapshots past their cap.

    Checked before anything is made for the spawn; it reserves nothing.
    Staging checks again as it writes (``acp.attachments.write_snapshot``), so
    spawns made at the same moment cannot go past it either: one that loses the
    race for the last room still starts, its image replaced by an
    ``[attachment not sent: <name>]`` note.
    """
    from agentos.acp.attachments import MAX_HELD_SNAPSHOT_BYTES, snapshot_room

    wanted = sum(_attachment_bytes(att) for att in items if "data" in att)
    if wanted > snapshot_room():
        raise ToolError(
            "attachments: spawns waiting to start already hold "
            f"{MAX_HELD_SNAPSHOT_BYTES} bytes of attachments; wait for them to start "
            "or send fewer or smaller files"
        )


def _check_spawn_bytes(total: int) -> None:
    if total > MAX_SPAWN_ATTACHMENT_BYTES:
        raise ToolError(
            f"attachments: more than {MAX_SPAWN_ATTACHMENT_BYTES} bytes per spawn; "
            "send fewer or smaller files"
        )


async def spawn_acp_session(
    *,
    task: str,
    acp_agent: str | None = None,
    cwd: str | None = None,
    mode: str | None = None,
    harness_mode: str | None = None,
    resume_session_id: str | None = None,
    worktree: bool = False,
    worktree_name: str | None = None,
    worktree_base_ref: str | None = None,
    model: str | None = None,
    output_schema: dict[str, Any] | None = None,
    permission_mode: str | None = None,
    setup_approval_id: str | None = None,
    attempt: dict[str, Any] | None = None,
    reuse_worktree: dict[str, Any] | None = None,
    attachments: list[str] | None = None,
    forward_attachments: bool | None = None,
) -> str:
    """Start a harness child session.

    *attempt* is the child's attempt record (``session.attempts``);
    *reuse_worktree* the managed worktree of the attempt a retry replaces
    (``sessions_spawn(retry_of=...)``), which the new attempt runs in.
    *attachments* are file paths for the harness's first prompt; with
    *forward_attachments* (default: only in a chain you started) the files
    attached to the message this turn answers go too (:func:`spawn_attachments`).
    """
    from agentos.acp.manager import agent_display_name, get_acp_manager
    from agentos.acp.policy import check_harness_mode, effective_permission_mode
    from agentos.gateway.routing import build_subagent_route_envelope
    from agentos.tools.builtin import sessions as sessions_tool

    mgr = sessions_tool._get_session_manager()
    gateway_config = sessions_tool._gateway_config
    acp_cfg = acp_config_of(gateway_config)

    ctx = current_tool_context.get()
    await sessions_tool.refuse_spawn_after_report(mgr, ctx.session_key if ctx else None)
    scheduled = sessions_tool.waits_for_children_inline(ctx)
    grant = context_grant(ctx)
    if scheduled and grant is None:
        # A harness is an agent CLI with its own shell and its own tools: the
        # job's tool surface and elevation do not reach inside it. The ``acp``
        # tool is denied to a scheduled run and its subagents for that reason,
        # and this is the same harness by another door. Only a job the gateway
        # owner granted harnesses gets past this, for the ones it names.
        raise ToolError(SCHEDULED_RUN_REFUSAL)
    parent_session_key = ctx.session_key if ctx is not None else None
    parent_task_id = ctx.task_id if ctx is not None else None
    current_depth = (ctx.subagent_depth if ctx is not None else 0) or 0
    # The checks open files the agent names: blocking IO, never on the event loop.
    task_attachments = await asyncio.to_thread(
        spawn_attachments, ctx, attachments, forward=forward_attachments
    )
    _check_snapshot_room(task_attachments)
    try:
        current_session = await mgr.get_current_session()
        if current_session is not None:
            parent_session_key = parent_session_key or getattr(current_session, "session_key", None)
            current_depth = max(current_depth, getattr(current_session, "spawn_depth", 0))
    except (AttributeError, NotImplementedError):
        pass
    if not parent_session_key:
        raise ToolError("Cannot spawn an ACP session without a parent session")
    if current_depth >= sessions_tool._MAX_SPAWN_DEPTH:
        raise ToolError(f"Max spawn depth ({sessions_tool._MAX_SPAWN_DEPTH}) exceeded")

    owner_agent_id = (ctx.agent_id if ctx is not None else None) or parse_agent_id(
        parent_session_key
    )
    owner_key = normalize_owner_agent_id(owner_agent_id)

    manager = get_acp_manager()
    if manager is None or not manager.available:
        reason = manager.unavailable_reason if manager is not None else "not configured"
        raise ToolError(f"ACP unavailable: {reason}")

    harness = normalize_agent_id(acp_agent or getattr(acp_cfg, "default_agent", "") or "")
    if not harness:
        raise ToolError("acp_agent is required (no [acp] default_agent configured)")
    if grant is not None and not grant.allows(harness):
        raise ToolError(
            f"ACP_AGENT_NOT_GRANTED: this scheduled job may start only the coding harnesses "
            f"the gateway owner granted it ({', '.join(sorted(grant.agents))}), not "
            f"{harness!r}. Use one of those, or ask the owner to add it with "
            f"`agentos cron update {grant.job_id} --acp <ids>` from their own terminal."
        )
    workspace_dir: Path | None = None
    if ctx is not None and getattr(ctx, "workspace_dir", None):
        workspace_dir = Path(str(ctx.workspace_dir))
    else:
        from agentos.agents.scope import resolve_agent_workspace_dir

        workspace_dir = resolve_agent_workspace_dir(owner_agent_id, gateway_config)
    state_dir = acp_state_dir(gateway_config)
    if reuse_worktree is not None:
        reused_path = str(reuse_worktree.get("path") or "")
        if not reused_path or not Path(reused_path).is_dir():
            raise ToolError(
                "RETRY_REFUSED: the previous attempt's managed worktree is gone "
                f"({reused_path or 'no path recorded'}); spawn a new child with worktree=true"
            )
        if not _registered_worktree(Path(reused_path), state_dir):
            raise ToolError(
                "RETRY_REFUSED: the previous attempt's directory is no longer a managed worktree"
            )
        cwd = reused_path
    # A chain you started yourself, working in a managed worktree (a new one, or
    # one the gateway made and recorded before): its harness runs under
    # [acp].owner_worktree_mode. Unset, that follows the turn's own permission
    # mode: auto under Auto, approve-all under Bypass, [acp].permission_mode under
    # Ask. Unset, the same chain's harness in an [acp].allowed_cwds directory
    # follows the turn's mode too.
    owner_rooted = operator_root(ctx) is not None
    owner_worktree = owner_rooted and (
        bool(worktree) or _targets_managed_worktree(cwd, workspace_dir, state_dir)
    )
    owner_allowed_cwd = (
        owner_rooted and not owner_worktree and _targets_allowed_cwd(cwd, workspace_dir, acp_cfg)
    )
    turn_mode = harness_turn_mode(ctx)
    try:
        # The owner's per-agent mode, or a stricter one the caller asked for; the
        # spawn gate and the permission bridge both use this one value. Under a
        # scheduled job's grant it is the job's fixed mode instead.
        session_permission_mode = effective_permission_mode(
            acp_cfg,
            permission_mode,
            owner_agent=owner_key,
            job_mode=grant.permission_mode if grant is not None else None,
            owner_worktree=owner_worktree,
            owner_allowed_cwd=owner_allowed_cwd,
            turn_mode=turn_mode,
        )
        # What the row keeps is the mode without the turn's part: each turn reads
        # its own permission mode when it starts, so a mode derived from this one
        # is never stored (a row can only make a later turn stricter).
        row_permission_mode = effective_permission_mode(
            acp_cfg,
            permission_mode,
            owner_agent=owner_key,
            job_mode=grant.permission_mode if grant is not None else None,
            owner_worktree=owner_worktree,
            owner_allowed_cwd=owner_allowed_cwd,
        )
        # A locked browser chat's harness asks (``harness_mode_cap``); never kept
        # on the row, so each later turn reads its own.
        mode_cap = harness_mode_cap(ctx)
        session_permission_mode = (
            stricter_mode(session_permission_mode, mode_cap) or session_permission_mode
        )
        # A harness mode that may stop the harness asking needs approve-all.
        check_harness_mode(harness, harness_mode, session_permission_mode)
        check_spawn_allowed(
            acp_cfg,
            harness,
            requester_ctx=ctx,
            permission_mode=session_permission_mode,
            owner_agent=owner_key,
            job_grant=grant is not None,
        )
    except AcpError as exc:
        raise ToolError(f"{exc.code}: {exc}") from exc
    except ValueError as exc:
        raise ToolError(str(exc)) from exc

    session_mode = (mode or "oneshot").strip().lower()
    if session_mode not in _VALID_MODES:
        raise ToolError("mode must be 'persistent' or 'oneshot'")
    if grant is not None and session_mode != "oneshot":
        # The harness ends with the run; a session kept open has nobody to use it.
        raise ToolError(
            "mode='persistent' is unavailable in a scheduled run: its harness session ends "
            "with the run. Use mode='oneshot' (the default)."
        )

    resolved_cwd = resolve_spawn_cwd(
        cwd,
        workspace_dir=workspace_dir,
        acp_config=acp_cfg,
        state_dir=state_dir,
        project_dir=chain_workspace(ctx, gateway_config),
        worktree=bool(worktree),
    )
    require_isolated_cwd(
        acp_config=acp_cfg,
        owner_agent=owner_key,
        permission_mode=session_permission_mode,
        cwd=resolved_cwd,
        worktree=bool(worktree),
        job_grant=grant is not None,
    )

    resume_origin: dict[str, Any] | None = None
    if resume_session_id and resume_session_id.strip():
        resume_origin = await authorize_resume(
            mgr, requester_key=parent_session_key, resume_session_id=resume_session_id
        )
        if normalize_agent_id(str(resume_origin.get("agent_id") or "")) != harness:
            raise ToolError("resume_session_id belongs to a different harness")

    caller_policy = await sessions_tool._resolve_subagent_policy(mgr, owner_agent_id)
    max_children = caller_policy.get("max_children_per_session")

    run_id = uuid.uuid4().hex[:8]
    session_key = build_acp_session_key(owner_agent_id, run_id)

    worktree_info: dict[str, Any] | None = None
    if worktree:
        from agentos.acp.worktree import WorktreeError, create_worktree, worktrees_root

        project_dir = chain_workspace(ctx, gateway_config)
        # The repository's own top, and the main checkout preparation reads.
        repo_roots: list[str | os.PathLike[str]] = [
            *allowed_cwd_roots(
                workspace_dir=workspace_dir, acp_config=acp_cfg, state_dir=state_dir
            ),
            *([project_dir] if project_dir is not None else []),
        ]
        try:
            info = await create_worktree(
                resolved_cwd,
                name=(worktree_name or f"acp-{run_id}").strip(),
                root=worktrees_root(state_dir),
                base_ref=worktree_base_ref,
                # Its own repository, never a larger one the directory sits in.
                allowed_roots=repo_roots,
            )
        except WorktreeError as exc:
            raise ToolError(f"{exc.code}: {exc}") from exc
        pending_approval = await _prepare_worktree(
            info,
            grant=grant,
            setup_approval_id=setup_approval_id,
            allowed_roots=repo_roots,
            managed_root=worktrees_root(state_dir),
        )
        if pending_approval is not None:
            return pending_approval
        worktree_info = info.to_dict()
        resolved_cwd = Path(info.path)
    elif worktree_name or worktree_base_ref or setup_approval_id:
        raise ToolError("worktree_name / worktree_base_ref / setup_approval_id need worktree=true")

    binding = harness_binding(ctx, owner_key)
    origin: dict[str, Any] = {
        "kind": "acp",
        "agent_id": harness,
        "cwd": str(resolved_cwd),
        "mode": session_mode,
        "record_id": None,
        "parent_session_key": parent_session_key,
        "parent_task_id": parent_task_id,
        "task": task,
        # Kept on the row and bound at the start of every harness turn (after a
        # restart too): the mode fixed now, and who answers the prompts of a turn
        # that names no sender of its own.
        "permission_mode": row_permission_mode,
        **binding,
    }
    if scheduled:
        # The run takes the result inside its turn; the row says so too, so no
        # path that reads it back later (a restart included) wakes anyone.
        origin[PARENT_COLLECTS_METADATA_KEY] = True
    if harness_mode:
        origin["harness_mode"] = harness_mode
    if model:
        origin["model"] = model
    if output_schema is not None:
        origin[output_schema_mod.ORIGIN_KEY] = output_schema
        task = output_schema_mod.with_schema_instructions(task, output_schema)
    if resume_origin is not None:
        # The harness session id itself, even when the caller named the record.
        origin["resume_session_id"] = resume_origin.get("acp_session_id") or resume_session_id
        if resume_origin.get("record_id"):
            origin["record_id"] = resume_origin.get("record_id")
    if worktree_info is not None:
        origin["worktree"] = worktree_info
    elif reuse_worktree is not None:
        origin["worktree"] = dict(reuse_worktree)
    if attempt is not None:
        origin[ATTEMPT_ORIGIN_KEY] = attempt
    if _registered_worktree(resolved_cwd, state_dir):
        origin[MANAGED_WORKTREE_ORIGIN_KEY] = True

    runtime = sessions_tool._get_task_runtime()
    spawn_depth = current_depth + 1
    spawn_lock = sessions_tool._get_spawn_lock(parent_session_key)
    try:
        async with spawn_lock:
            if isinstance(max_children, int) and max_children >= 0:
                active = await sessions_tool._count_active_children(mgr, parent_session_key)
                if active >= max_children:
                    raise ToolError(
                        f"Max active children ({max_children}) exceeded for session "
                        f"'{parent_session_key}'"
                    )
            create = getattr(mgr, "create", None) or getattr(mgr, "create_session")
            child_row = await create(
                session_key=session_key,
                agent_id=owner_agent_id,
                model=model,
                spawn_depth=spawn_depth,
                parent_session_key=parent_session_key,
                spawned_by=parent_session_key,
                label=f"acp:{harness}",
                origin=origin,
            )
            entry = await mgr.append_message(session_key, role="user", content=task)
    except BaseException:
        if worktree_info is not None:
            await _discard_worktree(worktree_info)
        raise
    # Who may answer the harness's approval prompts relayed to a group chat.
    note_child_requester(session_key, parent_session_key, ctx.requester if ctx else None)
    # The spawning turn's context decides whether an operator can answer the
    # harness's permission prompts (cron / channel automation cannot); a subagent
    # in a chain you started yourself sends them to you.
    manager.bind_permissions_from_origin(
        session_key,
        origin,
        owner_rooted=operator_root(ctx) is not None,
        turn_mode=turn_mode,
        mode_cap=mode_cap,
    )
    envelope = build_subagent_route_envelope(
        session_key=session_key,
        parent_session_key=parent_session_key,
        agent_id=owner_agent_id,
        run_id=run_id,
        parent_task_id=parent_task_id,
        spawn_depth=spawn_depth,
        origin="sessions_spawn_acp",
        # The turn carries its sender's ceiling: whether it is in a chain you
        # started is read from the turn itself when it starts, not from the row.
        authority=authority_from_context(ctx),
        parent_collects=scheduled,
        attempt_id=attempt.get("id") if attempt is not None else None,
        peer_exchange=peer_turn_of(ctx, sessions_tool._task_runtime),
    )
    if task_attachments:
        child_session_id = getattr(child_row, "session_id", None)
        if child_session_id is None:
            child_row = await mgr.get_session(session_key)
            child_session_id = getattr(child_row, "session_id", None)

        async def child_exists() -> bool:
            return await mgr.get_session(session_key) is not None

        task_attachments = await _stage_off_loop(
            task_attachments,
            media_root_from_config(gateway_config),
            child_session_id,
            gateway_state_dir(gateway_config),
            session_exists=child_exists,
        )
    message_id = getattr(entry, "message_id", None)
    # Never the session's cached route: a later turn must not inherit this sender.
    enqueue_kwargs: dict[str, Any] = {
        "mode": "followup",
        "run_kind": run_kinds.ACP,
        "update_envelope_cache": False,
        "harness_binding": binding,
    }
    if isinstance(message_id, str) and message_id:
        enqueue_kwargs["persisted_user_message_id"] = message_id
    if task_attachments:
        enqueue_kwargs["attachments"] = task_attachments
    try:
        handle = await runtime.enqueue(envelope, task, **enqueue_kwargs)
    except BaseException:
        if names_snapshots(task_attachments):
            await asyncio.to_thread(discard_snapshots, task_attachments)
        raise
    log.info(
        "acp.spawn.queued",
        session_key=session_key,
        agent_id=harness,
        mode=session_mode,
        worktree=bool(worktree_info),
        resumed=resume_origin is not None,
        attachments=len(task_attachments),
    )
    payload: dict[str, Any] = {
        "session_key": session_key,
        "runtime": "acp",
        "acp_agent": harness,
        "acp_agent_name": agent_display_name(harness),
        "cwd": str(resolved_cwd),
        "mode": session_mode,
        "harness_mode": harness_mode or None,
        "permission_mode": session_permission_mode,
        "task_id": handle.task_id,
        "status": "queued",
        "spawn_depth": spawn_depth,
        **({"attachments": len(task_attachments)} if task_attachments else {}),
        **({"attempt_id": attempt["id"]} if attempt is not None else {}),
        **sessions_tool.completion_hint(
            ctx,
            pushed=(
                "Call sessions_yield with no session_key after spawning; the harness result "
                "is pushed back to this session when the turn finishes."
            ),
        ),
    }
    shown_worktree = worktree_info if worktree_info is not None else reuse_worktree
    if shown_worktree is not None:
        payload["worktree"] = {
            "path": shown_worktree.get("path"),
            "branch": shown_worktree.get("branch"),
            "base_ref": shown_worktree.get("base_ref"),
        }
        prep = shown_worktree.get("prep")
        if isinstance(prep, Mapping) and prep.get("skipped"):
            payload["worktree"]["preparation_skipped"] = prep["skipped"]
    if not scheduled:
        # A scheduled run has neither tool: its harness ends with the run.
        payload["followup"] = "sessions_send(session_key, message, mode='followup'|'steer')"
        payload["stop"] = f'subagents(action="kill", session_key="{session_key}")'
        await _load_subagents_tool()
    return json.dumps(payload)


def _targets_managed_worktree(cwd: str | None, workspace_dir: Path | None, state_dir: Path) -> bool:
    """Whether a spawn's ``cwd`` argument names a managed worktree, or a directory in one."""
    if not cwd or not str(cwd).strip():
        return False
    raw = Path(os.path.expanduser(str(cwd).strip()))
    if not raw.is_absolute():
        if workspace_dir is None:
            return False
        raw = workspace_dir / raw
    return _registered_worktree(raw, state_dir)


def _targets_allowed_cwd(cwd: str | None, workspace_dir: Path | None, acp_config: Any) -> bool:
    """Whether a spawn's ``cwd`` (default: the workspace) is under ``[acp].allowed_cwds``."""
    from agentos.acp.policy import cwd_in_allowed_cwds

    if not cwd or not str(cwd).strip():
        return workspace_dir is not None and cwd_in_allowed_cwds(acp_config, workspace_dir)
    raw = Path(os.path.expanduser(str(cwd).strip()))
    if not raw.is_absolute():
        if workspace_dir is None:
            return False
        raw = workspace_dir / raw
    return cwd_in_allowed_cwds(acp_config, raw)


def _registered_worktree(path: Path, state_dir: Path) -> bool:
    """Whether *path* is in a worktree the gateway created and recorded.

    Not any directory under the worktrees root: the root itself, a repository's
    directory there and a directory nobody recorded are held to the ordinary mode.
    """
    from agentos.acp.worktree import registered_worktree, worktrees_root

    return registered_worktree(worktrees_root(state_dir), path) is not None


def harness_binding(ctx: Any, owner_agent: str) -> dict[str, Any]:
    """Who answers a harness turn's permission prompts, as the turn carries it.

    ``attended``: the sender is an operator's turn, or a subagent in a chain you
    started yourself (``authority.operator_root``); ``False`` for automation
    nobody watches; ``None`` (bridge default) for a caller with no tool context.
    ``sender_agent``: the AgentOS agent the sender runs as (``owner_agent`` when
    it has none); its configured mode bounds the turn too
    (``policy.turn_permission_mode``). ``requested_by``: the subagent that asked,
    as (its agent, its session), named in the prompts. ``job_grant``: a reference
    to the scheduled job's live grant the sender runs under, which fixes the
    turn's mode while that run lasts (``policy.row_job_mode``). ``owner_root``: a
    reference to the root of the sender's chain when you started it, which lets a
    managed-worktree session run under ``[acp].owner_worktree_mode``
    (``policy.row_owner_worktree``) when the turn itself is yours too. Queued
    with every turn the tools send (``TaskRun.harness_binding``), so a turn runs
    under its own sender's whatever was queued since; :func:`turn_binding` reads
    it back. The row keeps the spawn's, for a turn that carries none.
    """
    from agentos.acp.policy import is_unattended_ctx

    if not isinstance(ctx, ToolContext):
        return {
            "attended": None,
            "requested_by": None,
            "sender_agent": None,
            JOB_GRANT_ORIGIN_KEY: None,
            OWNER_ROOT_ORIGIN_KEY: None,
        }
    attended = operator_root(ctx) is not None or not is_unattended_ctx(ctx)
    sender = normalize_owner_agent_id(ctx.agent_id) if ctx.agent_id else owner_agent
    from_subagent = ctx.caller_kind is CallerKind.SUBAGENT and bool(ctx.session_key)
    return {
        "attended": attended,
        "sender_agent": sender,
        "requested_by": [sender, str(ctx.session_key)] if from_subagent else None,
        JOB_GRANT_ORIGIN_KEY: context_grant_ref(ctx),
        OWNER_ROOT_ORIGIN_KEY: context_root_ref(ctx),
    }


def turn_binding(run: Any, ctx: ToolContext, session: Any) -> dict[str, Any] | None:
    """Who sent the harness turn *run*, which runs on *ctx*; ``None`` for the row's sender.

    A turn the tools queued carries its sender. One a person or a client sent to
    the session itself (its composer, ``sessions.send``) is its own sender, read
    from the context its route gives it. Any other turn without a sender (a text
    the runtime queued, a message queued before turns carried one) falls back to
    the row. Only the runtime's own record is read, never the route's metadata or
    provenance, which can hold what a client sent.
    """
    from agentos.gateway.task_runtime import owner_turn

    queued = getattr(run, "harness_binding", None)
    if isinstance(queued, dict):
        return dict(queued)
    if not owner_turn(run.envelope):
        return None
    owner = normalize_owner_agent_id(
        str(_field(session, "agent_id") or parse_agent_id(run.session_key))
    )
    own = harness_binding(ctx, owner)
    # Whether the session itself is of your chain stays the row's to say: typing
    # into a session never loosens it (the turn being yours is asked as well).
    own[OWNER_ROOT_ORIGIN_KEY] = _origin(session).get(OWNER_ROOT_ORIGIN_KEY)
    return own


async def _load_subagents_tool() -> None:
    """Put the (deferred) ``subagents`` tool in the session that just spawned
    a harness, so "stop it" maps to ``subagents(action="kill")``: without it a
    parent stopped a harness by running ``agentos acp close`` in a shell."""
    try:
        from agentos.tools.deferred import load_for_current_session

        await load_for_current_session(["subagents"])
    except Exception:  # noqa: BLE001 - the spawn already succeeded
        log.debug("acp.spawn.subagents_load_failed", exc_info=True)


# --------------------------------------------------------------------------
# Send / steer
# --------------------------------------------------------------------------


async def send_to_acp_session(
    session_key: str,
    message: str,
    *,
    mode: str = "followup",
    source_tool: str = "sessions_send",
) -> str:
    """Queue ``message`` as the next turn of an ACP session.

    ``steer`` stops the running turn first, and only that turn: the one the
    sender was found allowed to stop. What is queued behind it stays, and runs
    after the steering message. The parent's own steer replaces its turn (that
    turn's completion is not announced: the replacement's is); a turn another
    session stops is reported to the parent as stopped, by whom.
    A finished session -- ``persistent``
    or ``oneshot`` -- is reopened: a oneshot resumes its harness session in a
    new process and closes it again after the turn. Only a session an
    operator closed (``acp.close``, ``subagents kill``) is refused.
    """
    from agentos.acp.manager import get_acp_manager, origin_is_closed
    from agentos.gateway.routing import build_subagent_route_envelope
    from agentos.tools.builtin import sessions as sessions_tool

    sender_ctx = current_tool_context.get()
    scheduled = sessions_tool.waits_for_children_inline(sender_ctx)
    grant = context_grant(sender_ctx)
    if scheduled and grant is None:
        raise SafeToolError(SCHEDULED_RUN_REFUSAL)
    refusal = acp_drive_refusal(sender_ctx, job_grant=grant is not None)
    if refusal is not None:
        raise SafeToolError(f"This context cannot drive an ACP harness session: {refusal}")
    send_mode = (mode or "followup").strip().lower()
    if send_mode not in _SEND_MODES:
        raise SafeToolError("mode must be 'followup' or 'steer'")
    mgr = sessions_tool._get_session_manager()
    session = await mgr.get_session(session_key)
    if session is None:
        raise SafeToolError(f"Session not found: {session_key}")
    origin = _origin(session)
    if origin.get("kind") != "acp":
        raise SafeToolError(f"Session '{session_key}' is not an ACP session")
    if grant is not None and origin.get(JOB_GRANT_ORIGIN_KEY) != context_grant_ref(sender_ctx):
        # The grant covers the harness sessions this run started, no others.
        raise SafeToolError(
            f"ACP session '{session_key}' was not started by this scheduled run; a scheduled "
            "job can only continue the harness sessions its own run started."
        )
    status = str(_field(session, "status") or "running")
    # A stopped turn leaves the row "killed" (the task-status mapping) but the
    # session open; only an operator close (origin.closed) ends it.
    # ... or a session whose row was closed while the harness could not be told
    # (its closer failed, the gateway restarted): the row decides, as for any
    # other session, or a message would reopen it.
    if (
        origin_is_closed(origin, session_status=status)
        or messaging_policy.lifecycle_denial(session_key, session) is not None
    ):
        raise SafeToolError(
            f"ACP session '{session_key}' is closed; spawn a new one (resume_session_id"
            " can continue the harness conversation)"
        )
    replaced = messaging_policy.superseded_denial(session_key, session)
    if replaced is not None:
        # Its retry works in the same worktree: a turn here would run next to it.
        raise SafeToolError(replaced)
    manager = get_acp_manager()
    if manager is None or not manager.available:
        reason = manager.unavailable_reason if manager is not None else "not configured"
        raise SafeToolError(f"ACP unavailable: {reason}")
    runtime = sessions_tool._get_task_runtime()

    ctx = current_tool_context.get()
    # This sender decides who answers the follow-up's prompts: the turn carries it.
    owner = normalize_owner_agent_id(
        str(_field(session, "agent_id") or parse_agent_id(session_key))
    )
    parent_key = origin.get("parent_session_key") or _field(session, "spawned_by")
    # Only the parent's own follow-up is the child's next task. Anyone else's
    # message goes as a message between sessions: under its sender's name and
    # inside a frame, never under the parent's.
    # (A scheduled run reaches here only for a session its own run started.)
    from_the_parent = bool(parent_key) and (
        scheduled or (ctx is not None and ctx.session_key == parent_key)
    )
    # A session that has a parent is its parent's to drive: a turn another
    # sender stops is news to the parent (see ``steer`` below). That sender
    # does say who answers the prompts of the turn it starts, like every
    # sender: that turn is bounded by its sender's mode, not the parent's.
    foreign = bool(parent_key) and not from_the_parent
    # Carried by the turn, never written on the row: a turn queued before this one
    # keeps its own sender. A caller with no tool context is nobody, so its turn
    # never inherits another's.
    binding = harness_binding(ctx, owner)
    refused = manager.harness_mode_refusal(
        session_key,
        bound_origin(origin, binding),
        acp_config_of(sessions_tool._gateway_config),
        owner_rooted=operator_root(ctx) is not None,
        turn_mode=harness_turn_mode(ctx),
        mode_cap=harness_mode_cap(ctx),
    )
    if refused is not None:
        raise SafeToolError(f"{refused.code}: {refused} Close it and spawn a new session.")
    # The keys this follow-up writes, merged into the row as it is when written.
    own: dict[str, Any] = {}
    if ctx is not None and ctx.session_key and ctx.session_key == parent_key and ctx.task_id:
        # Join the sender's current spawn group so the reply wakes it.
        own["parent_task_id"] = origin["parent_task_id"] = ctx.task_id

    async def _write(**fields: Any) -> None:
        # Under the row guard every ACP writer of the row holds, on the row as it
        # is now: the previous turn's end-of-turn write must not drop this
        # sender's keys, nor this write drop that turn's bookkeeping.
        async with manager.row_guard(session_key):
            current = await mgr.get_session(session_key)
            fresh = _origin(current) if current is not None else dict(origin)
            fresh.update(own)
            await mgr.update(session_key, origin=fresh, **fields)

    mode_fields: dict[str, Any] = {}

    def _as_followup(reason: str, denial: str | None = None) -> None:
        nonlocal send_mode
        send_mode = "followup"
        mode_fields.update(
            requested_mode="steer",
            mode_reason=reason,
            mode_note=(
                f"Sent as a followup instead of steer: {denial or messaging_modes.explain(reason)}."
            ),
        )

    # The one turn a steer stops: the turn its sender was judged against.
    stop_only: str | None = None
    if send_mode == "steer":
        # A harness "steer" stops the running turn: the rule for stopping a
        # turn on another session decides it, as for every other session. A
        # turn the sender may not stop is left to finish; the message waits.
        look = getattr(runtime, "running_turn_for", None)
        running = look(session_key, authority_from_context(ctx)) if callable(look) else None
        control = await sessions_tool._control(ctx, mgr, session_key)
        refusal = (
            messaging_modes.decide_cancel(running, control)
            if running is not None
            else (None if control.allowed else messaging_modes.REASON_NOT_ALLOWED)
        )
        waiting = running is None and await _has_live_tasks(runtime, session_key)
        active = manager.is_turn_active(session_key)
        if refusal is None and running is not None:
            stop_only = running.task_id
        elif refusal is None and (waiting or (foreign and active)):
            # Work the sender was not judged against (a turn about to start, a
            # message waiting its turn, maybe a person's): it is left alone.
            refusal = messaging_modes.REASON_TURN_CHANGED
        if refusal is not None and (running is not None or foreign or active or waiting):
            _as_followup(refusal, control.denial if not control.allowed else None)
    if send_mode == "steer" and stop_only is not None and from_the_parent:
        # The parent replaces its own turn: that turn's end is not announced.
        # Written before the turn is stopped, so its end finds it.
        superseded = [*(origin.get("superseded_task_ids") or []), stop_only]
        own["superseded_task_ids"] = superseded[-_SUPERSEDED_KEEP:]
    elif send_mode == "steer" and stop_only is None and not foreign and active:
        # A harness turn no task of the runtime stands for.
        manager.note_stop(session_key, "agent")
        await manager.cancel(session_key, reason="acp_steer")

    reopen: dict[str, Any] = {}
    if status in ("done", "failed", "timeout", "killed"):
        reopen = {"status": "running", "ended_at": None}
    await _write(**reopen)

    if from_the_parent:
        envelope = build_subagent_route_envelope(
            session_key=session_key,
            parent_session_key=str(parent_key),
            agent_id=str(_field(session, "agent_id") or parse_agent_id(session_key)),
            parent_task_id=origin.get("parent_task_id"),
            spawn_depth=int(_field(session, "spawn_depth") or 1),
            origin=source_tool,
            authority=authority_from_context(ctx),
            parent_collects=scheduled,
            peer_exchange=peer_turn_of(ctx, sessions_tool._task_runtime),
        )
        # The parent's message is a message between sessions like any other
        # (its envelope, its frame, its row in the transcript), queued on the
        # child's own route: the turn is the child's next task, and its end is
        # reported to the parent.
        handle = await messaging_service.queue_turn(
            runtime,
            session_key,
            message,
            envelope=messaging_service.new_envelope(
                sender_of(ctx, runtime),
                target_session_key=session_key,
                target_session_id=_field(session, "session_id"),
                source_tool=source_tool,
                # Decided above from the session's own row, not from the call.
                relation=peer_envelope.RELATION_PARENT,
                # Ahead of what is queued, once that turn (and no other) is stopped.
                delivery_mode=(
                    peer_envelope.PREEMPT if stop_only is not None else peer_envelope.FOLLOWUP
                ),
            ),
            authority=authority_from_context(ctx),
            running_task_id=stop_only,
            route=envelope,
            run_kind=run_kinds.ACP,
            stopped_for=str(parent_key),
            harness_binding=binding,
        )
    else:
        handle = await messaging_service.queue_turn(
            runtime,
            session_key,
            message,
            envelope=messaging_service.new_envelope(
                sender_of(ctx, runtime),
                target_session_key=session_key,
                target_session_id=_field(session, "session_id"),
                source_tool=source_tool,
                # The harness's "steer" stops the running turn first.
                delivery_mode=(
                    peer_envelope.PREEMPT if stop_only is not None else peer_envelope.FOLLOWUP
                ),
            ),
            authority=authority_from_context(ctx),
            # That turn and no other: the parent is told who stopped it.
            running_task_id=stop_only,
            harness_binding=binding,
        )
    changed = getattr(handle, "mode_reason", None)
    if stop_only is not None and changed:
        # The judged turn ended first: nothing was stopped in its place.
        _as_followup(str(changed))
    return json.dumps(
        {
            "status": "queued",
            "session_key": session_key,
            "task_id": handle.task_id,
            "runtime": "acp",
            "mode": send_mode,
            **mode_fields,
        }
    )


async def _live_task_ids(runtime: Any, session_key: str) -> list[str]:
    """The tasks queued or running on *session_key*."""
    try:
        rows = await runtime.list(session_key=session_key)
    except Exception:  # noqa: BLE001
        rows = []
    live: list[str] = []
    for row in rows or []:
        row_status = str(getattr(getattr(row, "status", None), "value", _field(row, "status")))
        task_id = _field(row, "task_id")
        if row_status in ("queued", "running") and isinstance(task_id, str):
            live.append(task_id)
    return live


async def _has_live_tasks(runtime: Any, session_key: str) -> bool:
    return bool(await _live_task_ids(runtime, session_key))


#: Longest tool input value / tool result kept per segment in ``sessions_history``.
HISTORY_TOOL_BODY_CHARS = 500


def _clip(text: str, limit: int = HISTORY_TOOL_BODY_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}[…{len(text) - limit} chars]"


def _clip_value(value: Any) -> Any:
    if isinstance(value, str):
        return _clip(value)
    if isinstance(value, dict):
        return {k: _clip_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip_value(v) for v in value]
    return value


def compact_acp_history(messages: list[Any]) -> list[Any]:
    """``sessions_history`` rows of an ACP child with tool bodies clipped.

    A harness turn carries dozens of tool calls with results up to 4k chars
    each; a parent reading the child's history got an 83k-char result that
    was cut before the assistant's report and concluded the history was
    unavailable. Tool inputs and results keep their first
    :data:`HISTORY_TOOL_BODY_CHARS` characters plus a ``[…N chars]`` marker;
    message text is untouched.
    """
    out: list[Any] = []
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("tool_calls"), list):
            out.append(message)
            continue
        segments: list[Any] = []
        for segment in message["tool_calls"]:
            if not isinstance(segment, dict):
                segments.append(segment)
                continue
            segment = dict(segment)
            if segment.get("type") == "tool_result" and isinstance(segment.get("result"), str):
                segment["result"] = _clip(segment["result"])
            elif segment.get("type") == "tool_use" and "input" in segment:
                segment["input"] = _clip_value(segment["input"])
            segments.append(segment)
        out.append({**message, "tool_calls": segments})
    return out


def row_is_acp(row: Any) -> bool:
    if _origin(row).get("kind") == "acp":
        return True
    key = _field(row, "session_key")
    return isinstance(key, str) and is_acp_key(key)


def annotate_acp_rows(rows: list[Any]) -> list[Any]:
    """Tag ACP children in a ``subagents(list)`` result with ``runtime: "acp"``.

    ``acp_closed`` is an operator close (no more turns); a finished oneshot is
    ``acp_idle`` and still takes ``sessions_send`` follow-ups.
    """
    from agentos.acp.manager import origin_is_closed

    out: list[Any] = []
    for row in rows:
        if isinstance(row, dict) and row_is_acp(row):
            origin = _origin(row)
            closed = origin_is_closed(origin, session_status=row.get("status"))
            row = {
                **row,
                "runtime": "acp",
                "acp_agent": origin.get("agent_id"),
                "acp_mode": origin.get("mode"),
                "cwd": origin.get("cwd"),
                "acp_closed": closed,
                "acp_idle": bool(origin.get("idle")) and not closed,
            }
        out.append(row)
    return out


async def acp_subagent_action(
    action: str, session_key: str, session: Any, *, message: str | None = None
) -> str:
    """``subagents(kill|steer)`` for an ACP child."""
    from agentos.acp.manager import get_acp_manager
    from agentos.tools.builtin import sessions as sessions_tool

    if action == "steer":
        return await send_to_acp_session(
            session_key, message or "", mode="steer", source_tool="subagents.steer"
        )
    # kill: cancel the queue, close the harness, mark the row killed.
    origin = _origin(session)
    status = str(_field(session, "status") or "running")
    if status == "killed" and origin.get("closed"):
        raise ToolError(f"Session '{session_key}' is already terminated")
    mgr = sessions_tool._get_session_manager()
    try:
        runtime = sessions_tool._get_task_runtime()
    except ToolError:
        runtime = None
    sessions_tool.refuse_kill_under_a_persons_turn(runtime, session_key)
    dropped = sessions_tool.dropped_with_the_session(runtime, session_key)
    manager = get_acp_manager()
    if manager is not None:
        manager.note_stop(session_key, "agent")
    if runtime is not None:
        await runtime.cancel(
            session_key=session_key, source="agent_tool_kill", reason="agent_tool_kill"
        )
    if manager is not None:
        await manager.close(session_key, reason="agent_tool_kill")
    else:
        origin.update(closed=True, closed_reason="agent_tool_kill", idle=False)
        await mgr.update(session_key, origin=origin)
        await mgr.set_lifecycle(session_key, "closed")
    if status != "killed":
        await mgr.kill_session(session_key)
    return json.dumps(
        {
            "action": "kill",
            "session_key": session_key,
            "status": "killed",
            "runtime": "acp",
            **dropped,
        }
    )
