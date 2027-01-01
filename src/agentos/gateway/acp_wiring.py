"""Gateway boot / shutdown wiring for the ACP consumer.

The concrete runtime (``agentos.acp.runtime.AcpRuntimeImpl``) and the
permission / elicitation bridges (``agentos.acp.permissions`` /
``agentos.acp.elicitation``) are imported lazily, and their constructors are
called with only the keyword arguments they declare. Anything missing or
failing degrades to "ACP unavailable" with a clear reason; the gateway
always boots.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import os
from pathlib import Path
from typing import Any

import structlog

from agentos.acp.manager import AcpSessionManager, get_acp_manager, set_acp_manager

log = structlog.get_logger("agentos.gateway.acp_wiring")


def acp_config_of(gateway_config: Any) -> Any:
    cfg = getattr(gateway_config, "acp", None) if gateway_config is not None else None
    if cfg is None:
        from agentos.gateway.config import AcpConfig

        cfg = AcpConfig()
    return cfg


def acp_state_dir(gateway_config: Any) -> Path:
    """``[acp].state_dir`` or ``<gateway state>/acp``."""
    acp_cfg = acp_config_of(gateway_config)
    override = getattr(acp_cfg, "state_dir", None)
    if override:
        return Path(os.path.expanduser(str(override)))
    state = getattr(gateway_config, "state_dir", None) if gateway_config is not None else None
    if state:
        return Path(os.path.expanduser(str(state))) / "acp"
    from agentos.paths import state_dir

    return state_dir("acp")


def _construct(factory: Any, candidates: dict[str, Any]) -> Any:
    """Call ``factory`` with the subset of ``candidates`` it accepts by name."""
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):
        return factory()
    named = (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    kwargs = {
        name: value
        for name, value in candidates.items()
        if name in params and params[name].kind in named
    }
    return factory(**kwargs)


def _approval_queue() -> Any:
    try:
        from agentos.application.approval_queue import get_approval_queue

        return get_approval_queue()
    except Exception:  # noqa: BLE001
        return None


def _build_bridge(module_name: str, class_name: str, candidates: dict[str, Any]) -> Any:
    try:
        cls = getattr(importlib.import_module(f"agentos.acp.{module_name}"), class_name)
    except (ImportError, AttributeError):
        return None
    try:
        return _construct(cls, candidates)
    except Exception:  # noqa: BLE001
        log.warning("acp.wiring.bridge_failed", bridge=class_name, exc_info=True)
        return None


def build_acp_manager(config: Any, *, session_manager: Any) -> AcpSessionManager:
    """A manager over the real runtime, or an "unavailable" one explaining why."""
    acp_cfg = acp_config_of(config)
    if not getattr(acp_cfg, "enabled", True):
        return AcpSessionManager(
            None,
            config=acp_cfg,
            session_manager=session_manager,
            unavailable_reason="disabled ([acp] enabled = false)",
        )
    state_dir = acp_state_dir(config)
    queue = _approval_queue()
    common: dict[str, Any] = {
        "config": acp_cfg,
        "acp_config": acp_cfg,
        "gateway_config": config,
        "state_dir": state_dir,
        "queue": queue,
        "approval_queue": queue,
        "session_manager": session_manager,
    }
    permission_bridge = _build_bridge("permissions", "ApprovalQueuePermissionBridge", common)
    elicitation_candidates = dict(common)
    is_unattended = getattr(permission_bridge, "is_unattended", None)
    if callable(is_unattended):
        elicitation_candidates["is_unattended"] = is_unattended
    elicitation_bridge = _build_bridge(
        "elicitation", "ApprovalQueueElicitationBridge", elicitation_candidates
    )
    try:
        runtime_cls = importlib.import_module("agentos.acp.runtime").AcpRuntimeImpl
    except (ImportError, AttributeError) as exc:
        return AcpSessionManager(
            None,
            config=acp_cfg,
            session_manager=session_manager,
            unavailable_reason=f"ACP runtime not installed ({exc})",
        )
    candidates = dict(common)
    candidates.update(
        {
            "permission_bridge": permission_bridge,
            "permissions": permission_bridge,
            "elicitation_bridge": elicitation_bridge,
            "elicitation": elicitation_bridge,
        }
    )
    try:
        runtime = _construct(runtime_cls, candidates)
    except Exception as exc:  # noqa: BLE001 - never crash boot over ACP
        log.warning("acp.wiring.runtime_failed", exc_info=True)
        return AcpSessionManager(
            None,
            config=acp_cfg,
            session_manager=session_manager,
            unavailable_reason=f"ACP runtime failed to start ({type(exc).__name__}: {exc})",
        )
    if permission_bridge is None:
        log.warning("acp.wiring.no_permission_bridge")
    manager = AcpSessionManager(runtime, config=acp_cfg, session_manager=session_manager)
    manager.permission_bridge = permission_bridge
    manager.elicitation_bridge = elicitation_bridge
    manager.idle_blocker = idle_blocker(session_manager=session_manager, approval_queue=queue)
    return manager


def idle_blocker(*, session_manager: Any, approval_queue: Any) -> Any:
    """Why an idle ``persistent`` harness session must keep its process, or ``None``.

    ``AcpSessionManager.hibernate_idle`` asks before it stops one: a turn
    queued or running for it in the task runtime, a delivery of the shared
    outbox written for it and not handed over yet (a reply, its children's
    wake), an approval or question still open for it, or a child it started
    that is still running each keep it. A check that cannot be made counts as
    a reason (nothing is stopped on a guess).
    """

    async def _blocker(session_key: str) -> str | None:
        from agentos.tools.builtin import sessions as sessions_tool

        runtime = sessions_tool._task_runtime
        list_tasks = getattr(runtime, "list", None)
        if callable(list_tasks):
            for row in await list_tasks(session_key=session_key) or []:
                status = getattr(row, "status", None)
                if isinstance(row, dict):
                    status = row.get("status")
                if str(getattr(status, "value", status)) in ("queued", "running"):
                    return "turn_queued"
        if session_manager is not None and await _delivery_owed(session_manager, session_key):
            return "delivery_pending"
        list_pending = getattr(approval_queue, "list_pending", None)
        if callable(list_pending):
            for entry in list_pending() or []:
                params = entry.get("params") if isinstance(entry, dict) else None
                if isinstance(params, dict) and session_key in (
                    params.get("sessionKey"),
                    params.get("session_key"),
                ):
                    return "approval_pending"
        if session_manager is not None:
            if await sessions_tool._count_active_children(session_manager, session_key):
                return "child_running"
        return None

    return _blocker


async def _delivery_owed(session_manager: Any, session_key: str) -> bool:
    """Whether the outbox holds a delivery for *session_key* that is still to be handed over.

    Only one already written (``pending``): a group still ``awaiting`` its
    children is one of them running (``child_running``).
    """
    from agentos.gateway.session_services import get_session_storage
    from agentos.gateway.subagent_wakes import SUBAGENT_WAKE_KIND
    from agentos.session_messaging.outbox import PENDING
    from agentos.session_messaging.replies import KIND as REPLY_KIND

    storage = get_session_storage(session_manager)
    list_rows = getattr(storage, "list_turn_deliveries", None)
    if not callable(list_rows):
        return False
    for kind in (SUBAGENT_WAKE_KIND, REPLY_KIND):
        if await list_rows(kind, PENDING, 1, dest_session_key=session_key):
            return True
    return False


async def reap_stale_leases(config: Any) -> int:
    """Kill harness processes a previous gateway left behind (best effort)."""
    try:
        reaper = importlib.import_module("agentos.acp.process").reap_stale_leases
    except (ImportError, AttributeError):
        return 0
    state_dir = acp_state_dir(config)
    try:
        result = _construct(
            reaper,
            {
                "state_dir": state_dir,
                "acp_state_dir": state_dir,
                "config": acp_config_of(config),
            },
        )
        if inspect.isawaitable(result):
            result = await result
    except Exception:  # noqa: BLE001
        log.warning("acp.wiring.reap_failed", exc_info=True)
        return 0
    if isinstance(result, int):
        return result
    if isinstance(result, dict):
        return len(result.get("terminated") or [])
    try:
        return len(result)  # type: ignore[arg-type]
    except TypeError:
        return 0


async def start_acp(config: Any, *, session_manager: Any) -> AcpSessionManager | None:
    """Gateway boot: reap leftovers, build the manager, publish it."""
    try:
        reaped = await reap_stale_leases(config)
        if reaped:
            log.info("acp.wiring.reaped", count=reaped)
        await _sweep_spawn_snapshots(config)
        manager = build_acp_manager(config, session_manager=session_manager)
    except Exception:  # noqa: BLE001 - ACP must never block gateway boot
        log.warning("acp.wiring.start_failed", exc_info=True)
        return None
    set_acp_manager(manager)
    attach = getattr(session_manager, "attach_harness_closer", None)
    if callable(attach):

        async def close_harness(session_key: str, reason: str) -> None:
            await manager.close(session_key, reason=reason)

        # The cascade of a killed or closed session closes its harness children.
        attach(close_harness)
    log.info(
        "acp.wiring.ready",
        available=manager.available,
        reason=manager.unavailable_reason,
    )
    return manager


def remove_copies_with_sessions(config: Any, storage: Any) -> None:
    """Delete a session's files when the session is removed.

    The files copied out for a harness session, and the attachments stored for
    the session's transcript (:func:`_remove_transcript_material`).

    Wired once to the session storage, where every removal ends
    (``SessionStorage.attach_removal_listener``), whether ACP is available now
    or not: the files may be from an earlier run.
    """
    attach = getattr(storage, "attach_removal_listener", None)
    if not callable(attach):
        return
    from agentos.acp.attachments import remove_session_copies
    from agentos.paths import media_root_from_config
    from agentos.session.models import EARLIER_SESSION_IDS_ORIGIN_KEY

    def remove(session_ids: list[Any]) -> None:
        media_root = media_root_from_config(config)
        for session_id in session_ids:
            remove_session_copies(media_root, session_id)

    async def removed(node: Any) -> None:
        earlier = (node.origin or {}).get(EARLIER_SESSION_IDS_ORIGIN_KEY) or []
        try:
            await asyncio.to_thread(remove, [node.session_id, *earlier])
        finally:
            await _remove_transcript_material(config, storage, node)

    attach(removed)


async def _remove_transcript_material(config: Any, storage: Any, node: Any) -> None:
    """Delete the attachments stored for the removed session *node*, if nothing needs them.

    Only those of its last ``session_id``: what it had before a reset stays,
    because the archive written at the reset refers to it.
    """
    from agentos.attachment_refs import remove_session_material, session_material_dir
    from agentos.paths import media_root_from_config

    folder = await asyncio.to_thread(
        session_material_dir, media_root_from_config(config), node.session_id
    )
    if folder is None:
        return
    if await storage.removed_session_in_use(node.session_key, node.session_id):
        log.info("session.attachments_kept", session_id=node.session_id)
    elif not await asyncio.to_thread(remove_session_material, folder):
        log.warning("session.attachments_not_removed", session_id=node.session_id)


async def _sweep_spawn_snapshots(config: Any) -> None:
    """Delete the image copies of spawns a crashed gateway had queued.

    Before the manager is published, so no spawn of this process is staging.
    """
    from agentos.acp.attachments import snapshot_owner, sweep_spawn_snapshots
    from agentos.paths import gateway_state_dir, media_root_from_config

    def sweep() -> int:
        owner = snapshot_owner(gateway_state_dir(config))
        return sweep_spawn_snapshots(media_root_from_config(config), owner=owner)

    try:
        swept = await asyncio.to_thread(sweep)
    except Exception:  # noqa: BLE001 - a failed sweep must not take ACP down
        log.warning("acp.wiring.snapshot_sweep_failed", exc_info=True)
        return
    if swept:
        log.info("acp.wiring.snapshots_swept", count=swept)


async def stop_acp(manager: AcpSessionManager | None = None) -> None:
    """Gateway shutdown: close every live harness."""
    manager = manager or get_acp_manager()
    if manager is None:
        return
    try:
        await manager.shutdown()
    except Exception:  # noqa: BLE001
        log.warning("acp.wiring.shutdown_failed", exc_info=True)
    finally:
        if get_acp_manager() is manager:
            set_acp_manager(None)
        attach = getattr(getattr(manager, "_session_manager", None), "attach_harness_closer", None)
        if callable(attach):
            attach(None)
