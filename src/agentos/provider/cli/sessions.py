"""Which native CLI session continues which AgentOS session.

After a run ends cleanly its native session id is stored under the AgentOS
session key, together with a fingerprint of the transcript the CLI has seen.
The next turn resumes that session only when the transcript still starts
with exactly that conversation; after a compaction, an edit, a fork or a turn
another provider answered in between, the fingerprint no longer matches (or
matches only part of the way) and the caller reseeds what the CLI is missing.

The store is one JSON file under the state directory, written atomically,
capped in size and age. It holds session ids and hashes, never content and
never credentials.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import structlog

from agentos.provider.types import (
    ContentBlockText,
    ContentBlockToolResult,
    ContentBlockToolUse,
    Message,
)

_log = structlog.get_logger("agentos.provider.cli.sessions")

MAX_BINDINGS = 2000
MAX_AGE_S = 30 * 24 * 3600.0
_VERSION = 1
# A request may end with notes that never enter the transcript (hook notes,
# a retry nudge). That many trailing plain user messages may be missing from
# the next turn's transcript without it counting as a different conversation.
_MAX_TRAILING_NOTES = 4


def message_text(message: Message) -> str:
    """The plain text of a message, text blocks joined."""
    if isinstance(message.content, str):
        return message.content
    return "\n".join(block.text for block in message.content if isinstance(block, ContentBlockText))


def _message_digest(message: Message) -> str:
    """Hash of what identifies a message in the conversation.

    Role, text, and the ids and names of tool calls and results. Tool
    arguments and result bodies are left out: the engine may shrink them in
    history, and the ids already pin which call a block is.
    """
    parts: list[Any] = [message.role]
    if isinstance(message.content, str):
        parts.append(["text", message.content])
    else:
        for block in message.content:
            if isinstance(block, ContentBlockText):
                parts.append(["text", block.text])
            elif isinstance(block, ContentBlockToolUse):
                parts.append(["tool_use", block.id, block.name])
            elif isinstance(block, ContentBlockToolResult):
                parts.append(["tool_result", block.tool_use_id])
            else:
                parts.append([block.type])
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def chain_hashes(messages: list[Message]) -> list[str]:
    """``result[n]`` identifies the first ``n`` messages (``result[0]``: none)."""
    chain = [hashlib.sha256(b"agentos-cli-transcript").hexdigest()[:32]]
    for message in messages:
        step = hashlib.sha256((chain[-1] + _message_digest(message)).encode("ascii"))
        chain.append(step.hexdigest()[:32])
    return chain


def text_digest(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:32]


def _is_plain_user(message: Message) -> bool:
    if message.role != "user":
        return False
    if isinstance(message.content, str):
        return True
    return not any(isinstance(block, ContentBlockToolResult) for block in message.content)


@dataclass
class SessionBinding:
    provider_id: str
    session_key: str
    native_id: str
    model: str
    # Transcript prefixes the native session is known to contain: prefix
    # length -> chain hash. More than one because of trailing request notes.
    prefixes: dict[str, str] = field(default_factory=dict)
    # Digest of the reply the CLI gave last, which the transcript must show
    # right after the matched prefix.
    reply_digest: str = ""
    updated_at: float = 0.0


def make_binding(
    *,
    provider_id: str,
    session_key: str,
    native_id: str,
    model: str,
    messages: list[Message],
    reply_text: str,
    now: float | None = None,
) -> SessionBinding:
    """Bind ``native_id`` to the conversation ``messages`` + the CLI's reply."""
    chain = chain_hashes(messages)
    prefixes = {str(len(messages)): chain[-1]}
    length = len(messages)
    for _ in range(_MAX_TRAILING_NOTES):
        if length <= 1 or not _is_plain_user(messages[length - 1]):
            break
        length -= 1
        prefixes[str(length)] = chain[length]
    return SessionBinding(
        provider_id=provider_id,
        session_key=session_key,
        native_id=native_id,
        model=model,
        prefixes=prefixes,
        reply_digest=text_digest(reply_text),
        updated_at=time.time() if now is None else now,
    )


def match_binding(binding: SessionBinding, messages: list[Message], *, model: str) -> int | None:
    """Index of the first message the native session has not seen, or ``None``.

    ``None`` means the session must not be resumed: another model, a
    transcript that no longer starts with the bound conversation, or one
    whose next message is not the reply the CLI gave.
    """
    if binding.model != model:
        return None
    chain = chain_hashes(messages)
    for length in sorted((int(key) for key in binding.prefixes), reverse=True):
        if length >= len(messages) or chain[length] != binding.prefixes[str(length)]:
            continue
        reply = messages[length]
        if reply.role != "assistant" or text_digest(message_text(reply)) != binding.reply_digest:
            return None
        return length + 1
    return None


class SessionBindingStore:
    """JSON-file store of :class:`SessionBinding`, keyed by provider + session."""

    def __init__(
        self,
        path: Path,
        *,
        max_bindings: int = MAX_BINDINGS,
        max_age_s: float = MAX_AGE_S,
    ) -> None:
        self._path = path
        self._max_bindings = max_bindings
        self._max_age_s = max_age_s
        self._lock = threading.Lock()

    @staticmethod
    def _key(provider_id: str, session_key: str) -> str:
        return f"{provider_id}:{session_key}"

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        bindings = data.get("bindings") if isinstance(data, dict) else None
        if not isinstance(bindings, dict) or data.get("version") != _VERSION:
            return {}
        return {k: v for k, v in bindings.items() if isinstance(v, dict)}

    def _save(self, bindings: dict[str, dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".sessions-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": _VERSION, "bindings": bindings}, fh)
            os.replace(tmp, self._path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def get(self, provider_id: str, session_key: str) -> SessionBinding | None:
        with self._lock:
            raw = self._load().get(self._key(provider_id, session_key))
        if raw is None:
            return None
        try:
            binding = SessionBinding(**raw)
        except TypeError:
            return None
        if time.time() - binding.updated_at > self._max_age_s:
            return None
        return binding

    def put(self, binding: SessionBinding) -> None:
        try:
            with self._lock:
                bindings = self._load()
                bindings[self._key(binding.provider_id, binding.session_key)] = asdict(binding)
                cutoff = time.time() - self._max_age_s
                bindings = {
                    k: v for k, v in bindings.items() if float(v.get("updated_at") or 0) >= cutoff
                }
                if len(bindings) > self._max_bindings:
                    newest = sorted(
                        bindings.items(),
                        key=lambda item: float(item[1].get("updated_at") or 0),
                        reverse=True,
                    )
                    bindings = dict(newest[: self._max_bindings])
                self._save(bindings)
        except OSError as exc:
            # Continuity is an optimisation: the next turn starts a new session.
            _log.warning("cli_sessions.save_failed", error=str(exc))

    def drop(self, provider_id: str, session_key: str) -> None:
        try:
            with self._lock:
                bindings = self._load()
                if bindings.pop(self._key(provider_id, session_key), None) is not None:
                    self._save(bindings)
        except OSError as exc:
            _log.warning("cli_sessions.save_failed", error=str(exc))


def default_store() -> SessionBindingStore:
    from agentos.paths import state_dir

    return SessionBindingStore(state_dir("provider_cli", "sessions.json"))
