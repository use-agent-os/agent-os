"""Remembered consoles: the proofs a browser keeps after the operator unlocked it once.

``operator.unlock.redeem`` exchanges a single-use unlock nonce for a **session proof**. The
console stores it and presents it as ``auth.operatorProof`` on every connect, so the operator
unlocks a browser once, not once per gateway start. This module is where those proofs live.

* Only the SHA-256 digest of a proof is kept, in memory and in the gateway database
  (``operator_proofs``): ``id``, ``label`` (a short name for the browser), created and last-used
  times, and the expiry. The proof itself is shown to the browser once and never stored here.
* A proof lives ``[setup] console_remember_days`` (default 30) **after its last use**: each
  connect that presents it slides the expiry forward. An expired proof is not the operator's.
  Sliding never extends it past :data:`MAX_LIFETIME_DAYS` (90) from when it was created: a
  browser that is used every day still has to be unlocked again after that.
* At most :data:`MAX_PROOFS` are kept; a new one evicts the least recently used.
* Lookup is in memory (the WebSocket handshake is synchronous); writes reach the database
  through :meth:`OperatorProofStore.flush`, which the handlers await and a presented proof
  schedules at most once a minute for its last-used time.
* Any connection the gateway recognizes as an agent's never gets this far: the agent surface
  decides that first (token, process and exec window all outrank a proof), and listing and
  revoking are refused to every agent binding, ``unbound`` included.

The trade-off: a remembered browser's storage can be read by any process running as the same
OS user, and while the proof is valid that is the operator's standing on this gateway. That
includes a detached process of that user that is not a descendant of an agent's exec (the
agent surface recognizes an agent by its token, its process tree and its exec window, and
cannot tell a process an agent left running from the user's own). Forget the browser
(console) or run ``agentos console --lock-all`` to end it; ``--lock-all`` also works while
the gateway is stopped, by deleting the stored rows.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

log = structlog.get_logger(__name__)

DAY_MS = 24 * 60 * 60 * 1000
DEFAULT_LIFETIME_DAYS = 30
#: A proof never outlives this many days from its creation, however often it is used.
MAX_LIFETIME_DAYS = 90
MAX_PROOFS = 32
MAX_LABEL_CHARS = 64
#: A presented proof writes its new last-used time at most this often.
TOUCH_PERSIST_MS = 60 * 1000


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def clean_label(raw: Any) -> str:
    """A short, printable name for a browser; anything else becomes ``Browser``."""
    text = " ".join(str(raw or "").split())
    text = "".join(ch for ch in text if ch.isprintable())[:MAX_LABEL_CHARS].strip()
    return text or "Browser"


@dataclass
class _Proof:
    id: str
    digest: str
    label: str
    created_at: int
    last_used_at: int
    expires_at: int
    persisted_used_at: int = 0

    def view(self, *, current: bool = False) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "createdAt": self.created_at,
            "lastUsedAt": self.last_used_at,
            "expiresAt": self.expires_at,
            "current": current,
        }


class OperatorProofStore:
    """The remembered consoles of one gateway. Never stores a proof, only its digest."""

    def __init__(
        self,
        *,
        clock_ms: Callable[[], int] | None = None,
        lifetime_days: Callable[[], int] | None = None,
    ) -> None:
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lifetime_days = lifetime_days or (lambda: DEFAULT_LIFETIME_DAYS)
        self._proofs: OrderedDict[str, _Proof] = OrderedDict()
        self._storage: Any = None
        self._unsaved: set[str] = set()
        self._dirty: set[str] = set()
        self._gone: set[str] = set()
        self._flush_lock: asyncio.Lock | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    # ── Setup ────────────────────────────────────────────────────────────────

    def configure(self, *, lifetime_days: Callable[[], int]) -> None:
        self._lifetime_days = lifetime_days

    def bind_storage(self, storage: Any) -> None:
        self._storage = storage

    async def load(self) -> int:
        """Load the unexpired proofs from the database (gateway boot); returns how many."""
        if self._storage is None:
            return 0
        now = self._now()
        await self._storage.delete_operator_proofs(expired_before=now)
        self._proofs.clear()
        loaded: list[_Proof] = []
        for row in await self._storage.list_operator_proofs():
            expires_at = self._cap(row["created_at"], row["expires_at"])
            if expires_at <= now:
                continue
            proof = _Proof(
                id=row["id"],
                digest=row["digest"],
                label=row["label"],
                created_at=row["created_at"],
                last_used_at=row["last_used_at"],
                expires_at=expires_at,
                persisted_used_at=row["last_used_at"],
            )
            loaded.append(proof)
        # Least recently used first, so eviction order survives a restart.
        for proof in sorted(loaded, key=lambda p: (p.last_used_at, p.id)):
            self._proofs[proof.digest] = proof
        return len(self._proofs)

    def reset(self) -> None:
        """Forget everything in memory (tests); the database is untouched."""
        self._proofs.clear()
        self._unsaved.clear()
        self._dirty.clear()
        self._gone.clear()

    # ── Proofs ───────────────────────────────────────────────────────────────

    def _now(self) -> int:
        return self._clock_ms()

    def _lifetime_ms(self) -> int:
        try:
            days = int(self._lifetime_days())
        except (TypeError, ValueError):
            days = DEFAULT_LIFETIME_DAYS
        return max(1, days) * DAY_MS

    def _cap(self, created_at: int, expires_at: int) -> int:
        """*expires_at*, held to the absolute maximum lifetime from *created_at*."""
        return min(expires_at, created_at + MAX_LIFETIME_DAYS * DAY_MS)

    def mint(self, label: Any = None) -> str:
        """A new proof for a browser the operator just unlocked; shown to it once."""
        proof = secrets.token_urlsafe(32)
        now = self._now()
        record = _Proof(
            id=f"op_{secrets.token_hex(6)}",
            digest=_digest(proof),
            label=clean_label(label),
            created_at=now,
            last_used_at=now,
            expires_at=self._cap(now, now + self._lifetime_ms()),
        )
        self._proofs[record.digest] = record
        self._unsaved.add(record.id)
        while len(self._proofs) > MAX_PROOFS:
            _digest_key, oldest = self._proofs.popitem(last=False)
            self._unsaved.discard(oldest.id)
            self._gone.add(oldest.id)
        self._schedule_flush()
        return proof

    def _find(self, presented: Any) -> _Proof | None:
        if not isinstance(presented, str) or not presented or len(presented) > 256:
            return None
        candidate = _digest(presented)
        for digest, proof in self._proofs.items():
            if hmac.compare_digest(digest, candidate):
                return proof
        return None

    def is_valid(self, presented: Any) -> bool:
        """Whether *presented* is a live proof; a live one slides its expiry forward."""
        proof = self._find(presented)
        if proof is None:
            return False
        now = self._now()
        if proof.expires_at <= now:
            self._drop(proof)
            return False
        proof.last_used_at = now
        proof.expires_at = self._cap(proof.created_at, now + self._lifetime_ms())
        self._proofs.move_to_end(proof.digest)  # least recently used goes first when full
        if now - proof.persisted_used_at >= TOUCH_PERSIST_MS:
            self._dirty.add(proof.id)
            self._schedule_flush()
        return True

    def _drop(self, proof: _Proof) -> None:
        self._proofs.pop(proof.digest, None)
        self._unsaved.discard(proof.id)
        self._dirty.discard(proof.id)
        self._gone.add(proof.id)
        self._schedule_flush()

    def revoke(self, presented: Any) -> bool:
        """End the proof a browser presents (it forgets itself)."""
        proof = self._find(presented)
        if proof is None:
            return False
        self._drop(proof)
        return True

    def revoke_id(self, proof_id: Any) -> bool:
        """End one remembered browser by the id the list shows."""
        for proof in self._proofs.values():
            if proof.id == proof_id:
                self._drop(proof)
                return True
        return False

    def revoke_all(self) -> int:
        count = len(self._proofs)
        for proof in list(self._proofs.values()):
            self._drop(proof)
        return count

    def list(self, current: Any = None) -> list[dict[str, Any]]:
        """The live remembered browsers, newest first; *current* marks the caller's own."""
        now = self._now()
        mine = self._find(current)
        live = [p for p in self._proofs.values() if p.expires_at > now]
        return [
            p.view(current=mine is not None and p.id == mine.id)
            for p in sorted(live, key=lambda p: (p.created_at, p.id), reverse=True)
        ]

    def lifetime_days(self) -> int:
        return self._lifetime_ms() // DAY_MS

    def __len__(self) -> int:
        return len(self._proofs)

    # ── Persistence ──────────────────────────────────────────────────────────

    def _schedule_flush(self) -> None:
        if self._storage is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.flush())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def flush(self) -> None:
        """Write the new, touched and revoked proofs to the database."""
        storage = self._storage
        if storage is None:
            return
        if self._flush_lock is None:
            self._flush_lock = asyncio.Lock()
        async with self._flush_lock:
            try:
                for proof_id in sorted(self._gone):
                    await storage.delete_operator_proof(proof_id)
                self._gone.clear()
                by_id = {p.id: p for p in self._proofs.values()}
                for proof_id in sorted(self._unsaved):
                    proof = by_id.get(proof_id)
                    if proof is not None:
                        await storage.insert_operator_proof(_row(proof))
                        proof.persisted_used_at = proof.last_used_at
                self._unsaved.clear()
                for proof_id in sorted(self._dirty):
                    proof = by_id.get(proof_id)
                    if proof is not None and proof_id not in self._unsaved:
                        await storage.touch_operator_proof(
                            proof.id, proof.last_used_at, proof.expires_at
                        )
                        proof.persisted_used_at = proof.last_used_at
                self._dirty.clear()
            except Exception as exc:  # noqa: BLE001 - memory still decides; retry on the next write
                log.warning("operator_proofs.flush_failed", error=str(exc))


def _row(proof: _Proof) -> dict[str, Any]:
    return {
        "id": proof.id,
        "digest": proof.digest,
        "label": proof.label,
        "created_at": proof.created_at,
        "last_used_at": proof.last_used_at,
        "expires_at": proof.expires_at,
    }


__all__ = [
    "DAY_MS",
    "DEFAULT_LIFETIME_DAYS",
    "MAX_LIFETIME_DAYS",
    "MAX_PROOFS",
    "OperatorProofStore",
    "clean_label",
]
