"""Validate proposals and apply or undo them through the existing APIs.

Nothing here writes memory or skills by its own rules. A memory change goes
through :class:`~agentos.memory.curated.CuratedMemoryStore` (the same scan,
size limit and file lock the ``memory`` tool uses); a skill change writes a
workspace-layer ``SKILL.md`` with the helpers ``skill_create`` / ``skill_edit``
use, after the hub scanner has looked at the text. Bundled, managed and other
read-only layers are never touched: a patch to one of them is refused, as the
tools refuse it.

Applying records what a rollback needs on the proposal itself: the exact memory
entry added or replaced, or the previous ``SKILL.md`` text.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import structlog

from agentos.learning.store import (
    APPLIED,
    PENDING,
    REJECTED,
    UNDONE,
    LearningStore,
    Proposal,
    now_iso,
)
from agentos.memory.atomic_write import atomic_write_text
from agentos.text_encoding import read_text_honouring_bom

log = structlog.get_logger(__name__)

MEMORY_TARGETS: Final = ("memory", "user")
MAX_SKILL_BODY_CHARS: Final = 20_000
MAX_MEMORY_ENTRY_CHARS: Final = 600


class ProposalError(ValueError):
    """A proposal is malformed, unsafe, or cannot be applied."""


def _text(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


def normalize_payload(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Return the cleaned payload for *kind*, or raise :class:`ProposalError`."""
    from agentos.tools.builtin.skill_tools import _SKILL_NAME_RE

    if kind in ("memory_add", "memory_replace"):
        target = _text(payload, "target") or "memory"
        if target not in MEMORY_TARGETS:
            raise ProposalError(f"target must be one of {MEMORY_TARGETS}")
        content = _text(payload, "content")
        if not content:
            raise ProposalError("content is required")
        if len(content) > MAX_MEMORY_ENTRY_CHARS:
            raise ProposalError(f"memory entry over {MAX_MEMORY_ENTRY_CHARS} characters")
        out: dict[str, Any] = {"target": target, "content": content}
        if kind == "memory_replace":
            old = _text(payload, "old_text")
            if not old:
                raise ProposalError("old_text is required")
            out["old_text"] = old
        return out

    if kind in ("skill_create", "skill_patch"):
        name = _text(payload, "name")
        if not _SKILL_NAME_RE.match(name):
            raise ProposalError(f"invalid skill name {name!r}")
        description = _text(payload, "description")
        raw_content = payload.get("content")
        content = raw_content.strip("\n") if isinstance(raw_content, str) else ""
        triggers_raw = payload.get("triggers")
        triggers = (
            [t.strip() for t in triggers_raw if isinstance(t, str) and t.strip()][:10]
            if isinstance(triggers_raw, list)
            else None
        )
        if len(content) > MAX_SKILL_BODY_CHARS:
            raise ProposalError(f"skill body over {MAX_SKILL_BODY_CHARS} characters")
        if kind == "skill_create":
            if not description or not content.strip():
                raise ProposalError("a new skill needs a description and content")
            return {
                "name": name,
                "description": description,
                "content": content,
                "triggers": triggers or [],
            }
        if not (description or content.strip() or triggers is not None):
            raise ProposalError("a patch must change the description, content or triggers")
        patch: dict[str, Any] = {"name": name}
        if description:
            patch["description"] = description
        if content.strip():
            patch["content"] = content
        if triggers is not None:
            patch["triggers"] = triggers
        return patch

    raise ProposalError(f"unknown proposal kind {kind!r}")


def skill_scan_verdict(markdown: str) -> str:
    """``safe`` / ``warning`` / ``dangerous`` from the same scanner skill installs use."""
    from agentos.skills.hub.scanner import scan_skill

    return scan_skill(markdown).verdict


class ProposalApplier:
    """Applies, rejects and undoes proposals against live memory and skills."""

    def __init__(
        self,
        store: LearningStore,
        *,
        memory_store_for: Callable[[str], Any] | None,
        loader: Any | None,
    ) -> None:
        self._store = store
        self._memory_store_for = memory_store_for
        self._loader = loader

    # -- apply --------------------------------------------------------------

    def apply(self, proposal: Proposal) -> Proposal:
        """Apply *proposal*; raises :class:`ProposalError` and leaves it pending."""
        if proposal.status != PENDING:
            raise ProposalError(f"proposal {proposal.id} is {proposal.status}, not pending")
        payload = normalize_payload(proposal.kind, proposal.payload)
        if proposal.kind in ("memory_add", "memory_replace"):
            undo = self._apply_memory(proposal, payload)
        elif proposal.kind == "skill_create":
            undo = self._apply_skill_create(payload)
        else:
            undo = self._apply_skill_patch(payload)
        proposal.payload = payload
        proposal.status = APPLIED
        proposal.undo = undo
        proposal.decided_at = now_iso()
        self._store.save(proposal)
        log.info("learning.applied", id=proposal.id, kind=proposal.kind)
        return proposal

    def _memory(self, agent_id: str) -> Any:
        if self._memory_store_for is None:
            raise ProposalError("curated memory is not available")
        store = self._memory_store_for(agent_id)
        store.load_from_disk()
        return store

    def _apply_memory(self, proposal: Proposal, payload: dict[str, Any]) -> dict[str, Any]:
        store = self._memory(proposal.agent_id)
        target, content = payload["target"], payload["content"]
        changes: list[dict[str, str]] = []
        if proposal.kind == "memory_add":
            result = store.add(target, content, changes=changes)
        else:
            result = store.replace(target, payload["old_text"], content, changes=changes)
        if not result.get("success"):
            raise ProposalError(str(result.get("error") or "memory write refused"))
        if not changes:
            # Already present: nothing changed, so there is nothing to undo.
            return {"kind": "noop"}
        change = changes[0]
        if change["action"] == "add":
            return {"kind": "memory_add", "target": target, "entry": change["entry"]}
        return {
            "kind": "memory_replace",
            "target": target,
            "entry": change["entry"],
            "old_entry": change["old_entry"],
        }

    def _skill_loader(self) -> Any:
        if self._loader is None:
            raise ProposalError("skill loader not available")
        return self._loader

    def _skills_dir(self) -> Path:
        loader = self._skill_loader()
        if loader.workspace_dir is None:
            raise ProposalError("no workspace skill directory configured")
        return Path(loader.workspace_dir)

    def _apply_skill_create(self, payload: dict[str, Any]) -> dict[str, Any]:
        from agentos.tools.builtin.skill_tools import _render_skill_md

        name = payload["name"]
        root = self._skills_dir()
        if self._skill_loader().get_by_name(name) is not None:
            raise ProposalError(f"skill {name!r} already exists")
        markdown = _render_skill_md(
            name, payload["description"], payload["content"], payload["triggers"] or None
        )
        if skill_scan_verdict(markdown) == "dangerous":
            raise ProposalError("the skill scanner flagged this content as dangerous")
        skill_dir = root / name
        skill_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(skill_dir / "SKILL.md", markdown)
        self._skill_loader().invalidate_cache()
        return {"kind": "skill_create", "name": name, "text": markdown}

    def _apply_skill_patch(self, payload: dict[str, Any]) -> dict[str, Any]:
        from agentos.tools.builtin.skill_tools import _MUTABLE_LAYERS, _update_skill_md

        name = payload["name"]
        if self._loader is None:
            raise ProposalError("skill loader not available")
        existing = self._loader.get_by_name(name)
        if existing is None:
            raise ProposalError(f"skill {name!r} not found")
        if existing.layer not in _MUTABLE_LAYERS:
            raise ProposalError(
                f"skill {name!r} is in layer {existing.layer.value!r}; only workspace skills "
                "can be changed"
            )
        path = Path(existing.file_path)
        previous = read_text_honouring_bom(path)
        updated = _update_skill_md(
            previous,
            name=name,
            description=payload.get("description"),
            content=payload.get("content"),
            triggers=payload.get("triggers"),
        )
        if updated == previous:
            raise ProposalError("the patch changes nothing")
        if skill_scan_verdict(updated) == "dangerous":
            raise ProposalError("the skill scanner flagged this content as dangerous")
        atomic_write_text(path, updated)
        self._loader.invalidate_cache()
        return {
            "kind": "skill_patch",
            "name": name,
            "previous": previous,
            "text": updated,
            "path": str(path),
        }

    # -- reject / undo ------------------------------------------------------

    def reject(self, proposal: Proposal) -> Proposal:
        if proposal.status != PENDING:
            raise ProposalError(f"proposal {proposal.id} is {proposal.status}, not pending")
        proposal.status = REJECTED
        proposal.decided_at = now_iso()
        self._store.save(proposal)
        return proposal

    def undo(self, proposal: Proposal, *, force: bool = False) -> Proposal:
        """Revert an applied proposal.

        A change someone edited afterwards is not reverted unless *force*: a
        rollback must not silently discard a later human edit.
        """
        if proposal.status != APPLIED or not proposal.undo:
            raise ProposalError(f"proposal {proposal.id} is {proposal.status}, not applied")
        record = proposal.undo
        kind = record.get("kind")
        if kind == "memory_add":
            self._undo_memory_add(proposal, record, force)
        elif kind == "memory_replace":
            self._undo_memory_replace(proposal, record)
        elif kind == "skill_create":
            self._undo_skill_create(record, force)
        elif kind == "skill_patch":
            self._undo_skill_patch(record, force)
        elif kind != "noop":
            raise ProposalError(f"cannot undo a {kind!r} record")
        proposal.status = UNDONE
        proposal.decided_at = now_iso()
        self._store.save(proposal)
        log.info("learning.undone", id=proposal.id, kind=proposal.kind)
        return proposal

    def _undo_memory_add(self, proposal: Proposal, record: dict[str, Any], force: bool) -> None:
        store = self._memory(proposal.agent_id)
        result = store.remove_exact(record["target"], [record["entry"]])
        if not result.get("success"):
            raise ProposalError(str(result.get("error") or "memory write refused"))

    def _undo_memory_replace(self, proposal: Proposal, record: dict[str, Any]) -> None:
        store = self._memory(proposal.agent_id)
        if record["entry"] not in store.entries_for(record["target"]):
            raise ProposalError("the replaced entry has since been edited or removed")
        result = store.replace(record["target"], record["entry"], record["old_entry"])
        if not result.get("success"):
            raise ProposalError(str(result.get("error") or "memory write refused"))

    def _undo_skill_create(self, record: dict[str, Any], force: bool) -> None:
        skill_dir = self._skills_dir() / record["name"]
        path = skill_dir / "SKILL.md"
        if not path.exists():
            return
        if not force and path.read_text(encoding="utf-8") != record["text"]:
            raise ProposalError("the skill was edited after it was created; use --force")
        shutil.rmtree(skill_dir)
        self._skill_loader().invalidate_cache()

    def _undo_skill_patch(self, record: dict[str, Any], force: bool) -> None:
        path = Path(record["path"])
        if not path.exists():
            raise ProposalError("the skill file is gone")
        if not force and path.read_text(encoding="utf-8") != record["text"]:
            raise ProposalError("the skill was edited after the patch; use --force")
        atomic_write_text(path, record["previous"])
        if self._loader is not None:
            self._loader.invalidate_cache()
