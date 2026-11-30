"""File-backed state of the learning review: proposals and their undo records.

One JSON file per proposal under ``<state>/learning/proposals``. A proposal is
the unit a person approves, rejects or undoes, so it carries everything needed
to do any of the three: the change itself, the reason the reviewer gave, and —
once applied — the previous version of whatever it touched.

Plain files rather than a database table: the volume is tiny, the CLI must read
them without a running gateway, and an operator can inspect or delete one by
hand. Writes are atomic so a crash never leaves a half-written proposal.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import structlog

from agentos.memory.atomic_write import atomic_write_text
from agentos.paths import default_agentos_home

log = structlog.get_logger(__name__)

KINDS: Final = ("memory_add", "memory_replace", "skill_create", "skill_patch")
PENDING: Final = "pending"
APPLIED: Final = "applied"
REJECTED: Final = "rejected"
UNDONE: Final = "undone"
STATUSES: Final = (PENDING, APPLIED, REJECTED, UNDONE)

_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def learning_dir() -> Path:
    return default_agentos_home() / "learning"


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass
class Proposal:
    """One change the reviewer suggested."""

    kind: str
    payload: dict[str, Any]
    reason: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = PENDING
    agent_id: str = "main"
    session_key: str = ""
    created_at: str = field(default_factory=now_iso)
    decided_at: str = ""
    #: What a rollback needs; set when the proposal is applied.
    undo: dict[str, Any] | None = None
    #: Why the last apply or undo attempt did nothing, for the operator.
    note: str = ""

    @property
    def title(self) -> str:
        p = self.payload
        if self.kind in ("skill_create", "skill_patch"):
            return str(p.get("name", ""))
        text = str(p.get("content", ""))
        return text if len(text) <= 80 else text[:77] + "..."

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Proposal:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


class LearningStore:
    """Reads and writes proposals under one directory."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root if root is not None else learning_dir()

    @property
    def proposals_dir(self) -> Path:
        return self.root / "proposals"

    def _path(self, proposal_id: str) -> Path:
        if not _ID_RE.match(proposal_id):
            raise ValueError(f"invalid proposal id: {proposal_id!r}")
        return self.proposals_dir / f"{proposal_id}.json"

    def save(self, proposal: Proposal) -> None:
        self.proposals_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            self._path(proposal.id),
            json.dumps(proposal.to_dict(), indent=2, ensure_ascii=False),
        )

    def get(self, proposal_id: str) -> Proposal | None:
        try:
            raw = self._path(proposal_id).read_text(encoding="utf-8")
            return Proposal.from_dict(json.loads(raw))
        except (OSError, ValueError, TypeError):
            return None

    def resolve(self, prefix: str) -> Proposal | None:
        """Find a proposal by a unique id prefix (what the CLI prints is short)."""
        prefix = prefix.strip().lower()
        if not prefix:
            return None
        matches = [p for p in self.list() if p.id.startswith(prefix)]
        return matches[0] if len(matches) == 1 else None

    def list(self, status: str | None = None) -> list[Proposal]:
        out: list[Proposal] = []
        if not self.proposals_dir.is_dir():
            return out
        for path in self.proposals_dir.glob("*.json"):
            try:
                out.append(Proposal.from_dict(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError):
                log.warning("learning.proposal_unreadable", path=path.name)
        out.sort(key=lambda p: (p.created_at, p.id))
        return [p for p in out if status is None or p.status == status]

    def delete(self, proposal_id: str) -> None:
        self._path(proposal_id).unlink(missing_ok=True)

    def add_pending(self, proposal: Proposal, *, max_pending: int) -> bool:
        """Store *proposal* as a draft unless an equal one is already waiting.

        Past *max_pending* the oldest drafts are dropped, so an unattended
        install that never reviews its drafts does not grow without bound.
        """
        pending = self.list(PENDING)
        if any(p.kind == proposal.kind and p.payload == proposal.payload for p in pending):
            return False
        self.save(proposal)
        overflow = len(pending) + 1 - max_pending
        for old in pending[: max(0, overflow)]:
            self.delete(old.id)
        return True
