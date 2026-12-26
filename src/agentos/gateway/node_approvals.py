"""Operator approvals of what a node declared. A record, never a grant.

A node (``client_kind: "node"``) declares commands, capabilities and
permissions when it connects (``gateway.rpc_nodes``). The operator's decision
about that declaration is kept here, per paired device: the exact set the
operator approved and the scope tier it implies, or a rejection. A record runs
nothing by itself. It is what ``node.invoke`` (``gateway.node_invoke``)
requires at the moment of each call, beside the node's own declaration and
the gateway's policy.

* **Keyed by the paired device** (``gateway.devices``) whose own key signed
  the node's connection. Nothing else a node presents is stable and proved:
  a connection id lasts one connection, and the client block is whatever the
  peer wrote.
* **The copy in memory decides.** ``<agentos home>/wallets/node-approvals.json``
  (0600) is read once and written only when the gateway changes it.
* **The set is MACed** with a key derived from the vault's ledger seal key, as
  the paired devices are, so a process that can write the file but does not
  know the vault password cannot approve a command. Until the vault has been
  unlocked once nothing can check the MAC, so no approval counts and none can
  be made, rejected or removed. A file that fails the check (edited, sealed
  for another vault, unreadable) approves nothing: its records are dropped
  and the next decision writes a clean set.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import structlog

from agentos.gateway.devices import _vault_seal_key
from agentos.paths import default_agentos_home

log = structlog.get_logger(__name__)

NODE_APPROVALS_FILENAME = "wallets/node-approvals.json"
#: Twice the paired devices there can be: a revoked device's record stays
#: until the operator removes it.
MAX_NODE_APPROVALS = 64
_MAC_LABEL = b"agentos/node-approvals/mac/v1"
_FILE_VERSION = 1

type ApprovalState = Literal["approved", "rejected"]
type ScopeTier = Literal["pairing", "write", "admin"]


class NodeApprovalsLockedError(RuntimeError):
    """The vault has to be unlocked: the approvals are sealed with its key."""


class NodeApprovalsWriteError(RuntimeError):
    """The file could not be written, so nothing was changed."""


class NodeApprovalsFullError(RuntimeError):
    """There are :data:`MAX_NODE_APPROVALS` records already."""


def is_dangerous(command: str) -> bool:
    """Whether *command* is approved only when the operator names it.

    ``clipboard.read``, ``screen.capture``, ``system.run`` and ``camera`` with everything under
    it. Compared without case, so a node cannot spell its way past the rule.
    """
    name = command.lower()
    return name in {"clipboard.read", "screen.capture", "system.run", "camera"} or name.startswith(
        "camera."
    )


def scope_tier(commands: Iterable[str]) -> ScopeTier:
    """The scope a set of approved commands implies; it rises with what is in it."""
    names = {command.lower() for command in commands}
    if "system.run" in names:
        return "admin"
    return "write" if names else "pairing"


@dataclass(frozen=True)
class NodeApproval:
    """What the operator decided for one paired device's node."""

    device_id: str
    state: ApprovalState
    commands: tuple[str, ...]
    caps: tuple[str, ...]
    permissions: dict[str, bool] = field(default_factory=dict)
    #: The tier *commands* imply; ``None`` for a rejection.
    scope: ScopeTier | None = None
    decided_at: int = 0

    def sealed(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "state": self.state,
            "commands": list(self.commands),
            "caps": list(self.caps),
            "permissions": dict(sorted(self.permissions.items())),
            "scope": self.scope,
            "decided_at": self.decided_at,
        }

    def covers(self, declaration: Mapping[str, Any]) -> bool:
        """Whether everything in *declaration* is in this approval.

        A permission the node now reports as granted has to have been
        approved as granted.
        """
        if self.state != "approved":
            return False
        return (
            set(declaration["commands"]) <= set(self.commands)
            and set(declaration["caps"]) <= set(self.caps)
            and all(
                name in self.permissions and (self.permissions[name] or not granted)
                for name, granted in declaration["permissions"].items()
            )
        )


def _names(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("a list of names is expected")
    return tuple(sorted(set(value)))


def _record(item: Any) -> NodeApproval:
    """One record as the file holds it; raises on anything this module did not write."""
    device_id, state = item["device_id"], item["state"]
    permissions = item["permissions"]
    if not isinstance(device_id, str) or not device_id or state not in ("approved", "rejected"):
        raise ValueError("malformed node approval")
    if not isinstance(permissions, dict) or any(
        not isinstance(name, str) or not isinstance(granted, bool)
        for name, granted in permissions.items()
    ):
        raise ValueError("malformed node approval permissions")
    commands = _names(item["commands"])
    scope = scope_tier(commands) if state == "approved" else None
    if item["scope"] != scope or (state == "rejected" and (commands or item["caps"])):
        raise ValueError("a node approval's scope does not match its commands")
    return NodeApproval(
        device_id=device_id,
        state=state,
        commands=commands,
        caps=_names(item["caps"]),
        permissions=dict(permissions),
        scope=scope,
        decided_at=int(item["decided_at"]),
    )


class NodeApprovals:
    """The node approvals of one gateway. Thread-safe; nothing here awaits."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        seal_key: Callable[[], bytes | None] | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._path = path
        self._seal_key = seal_key or _vault_seal_key
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.RLock()
        self._records: dict[str, NodeApproval] = {}
        self._mac: str | None = None
        self._loaded = False
        self._verified = False

    def _file(self) -> Path:
        if self._path is not None:
            return self._path
        return default_agentos_home() / NODE_APPROVALS_FILENAME

    def _drop(self, why: str) -> None:
        log.error("node_approvals.integrity_violation", reason=why, path=str(self._file()))
        self._records.clear()
        self._mac = None

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = self._file().read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            log.error("node_approvals.unreadable", error=str(exc))
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("version") != _FILE_VERSION:
                raise ValueError("unknown node approvals file version")
            records = [_record(item) for item in data["approvals"]]
            if len(records) > MAX_NODE_APPROVALS:
                raise ValueError("too many node approvals")
            self._records = {record.device_id: record for record in records}
            mac = data.get("mac")
            self._mac = mac if isinstance(mac, str) and mac else None
        except (ValueError, TypeError, KeyError) as exc:
            log.error("node_approvals.malformed", error=str(exc))
            self._drop("malformed")

    def _compute_mac(self, seal_key: bytes) -> str:
        key = hmac.new(seal_key, _MAC_LABEL, hashlib.sha256).digest()
        body = json.dumps(
            [record.sealed() for _id, record in sorted(self._records.items())],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hmac.new(key, body, hashlib.sha256).hexdigest()

    def _settle(self) -> bytes | None:
        """Read the file once and check it once; returns the seal key, if there is one now."""
        self._load()
        seal_key = self._seal_key()
        if not self._verified and seal_key is not None:
            if self._records and (
                self._mac is None or not hmac.compare_digest(self._mac, self._compute_mac(seal_key))
            ):
                self._drop("mac_mismatch")
            self._verified = True
        return seal_key

    def _writable(self) -> bytes:
        seal_key = self._settle()
        if seal_key is None or not self._verified:
            raise NodeApprovalsLockedError(
                "Unlock the vault first: node approvals are sealed with its key."
            )
        return seal_key

    # ── Reading ──────────────────────────────────────────────────────────────

    def verified(self) -> bool:
        """Whether the records were checked against the vault's key, so that they count."""
        with self._lock:
            self._settle()
            return self._verified

    def get(self, device_id: Any) -> NodeApproval | None:
        """The decision for *device_id*; ``None`` for none, and for all until verified."""
        with self._lock:
            self._settle()
            if not self._verified or not isinstance(device_id, str):
                return None
            return self._records.get(device_id)

    def list(self) -> list[NodeApproval]:
        with self._lock:
            self._settle()
            if not self._verified:
                raise NodeApprovalsLockedError(
                    "Unlock the vault first: node approvals are sealed with its key."
                )
            return [record for _id, record in sorted(self._records.items())]

    # ── Deciding ─────────────────────────────────────────────────────────────

    def put(
        self,
        device_id: str,
        state: ApprovalState,
        *,
        commands: Iterable[str],
        caps: Iterable[str],
        permissions: Mapping[str, bool],
    ) -> NodeApproval:
        """Record a decision for *device_id*, replacing the one before. Saved, or not made."""
        approved = tuple(sorted(set(commands)))
        capabilities = tuple(sorted(set(caps)))
        if state == "rejected" and (approved or capabilities or permissions):
            raise ValueError("a rejection approves nothing")
        record = NodeApproval(
            device_id=device_id,
            state=state,
            commands=approved,
            caps=capabilities,
            permissions=dict(permissions),
            scope=scope_tier(approved) if state == "approved" else None,
            decided_at=self._clock_ms(),
        )
        with self._lock:
            seal_key = self._writable()
            if device_id not in self._records and len(self._records) >= MAX_NODE_APPROVALS:
                raise NodeApprovalsFullError(
                    f"At most {MAX_NODE_APPROVALS} node approvals are kept. Remove one first."
                )
            self._replace({**self._records, device_id: record}, seal_key)
            log.info("node_approvals.decided", device_id=device_id, state=state, scope=record.scope)
            return record

    def remove(self, device_id: Any) -> bool:
        """Forget the decision for *device_id*; ``False`` when there was none."""
        with self._lock:
            seal_key = self._writable()
            if not isinstance(device_id, str) or device_id not in self._records:
                return False
            self._replace(
                {key: record for key, record in self._records.items() if key != device_id},
                seal_key,
            )
            log.info("node_approvals.removed", device_id=device_id)
            return True

    def _replace(self, records: dict[str, NodeApproval], seal_key: bytes) -> None:
        previous, previous_mac = self._records, self._mac
        self._records = records
        self._mac = self._compute_mac(seal_key)
        if not self._write():
            # A decision that lasts only until the next restart is not a decision.
            self._records, self._mac = previous, previous_mac
            raise NodeApprovalsWriteError(
                "The node approvals file could not be written, so nothing was changed. "
                "Fix the file's directory on the gateway's machine and try again."
            )

    def _write(self) -> bool:
        body = {
            "version": _FILE_VERSION,
            "approvals": [record.sealed() for _id, record in sorted(self._records.items())],
            "mac": self._mac,
        }
        path = self._file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".nodes-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(body, handle, indent=2, sort_keys=True)
                os.chmod(tmp, 0o600)
                os.replace(tmp, path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            log.error("node_approvals.write_failed", error=str(exc), path=str(path))
            return False
        return True


_approvals = NodeApprovals()


def get_node_approvals() -> NodeApprovals:
    return _approvals
