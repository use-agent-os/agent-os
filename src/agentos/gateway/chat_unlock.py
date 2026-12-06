"""Chat unlocks: one passkey touch lets one browser chat change things, for a while.

With ``[auth.devices] mode = "required"``, a turn a browser's passkey session
starts unsigned runs at Ask (``rpc_sessions.BROWSER_SESSION_TURN_AUTHORITY``):
reads run, every edit and every other command asks. ``chat.unlock``, signed
with the passkey (or ``unlock: true`` on a signed approval answer), unlocks
that one chat for that one browser session: its turns then run at the owner's
``[permissions] mode``, never above it.

* **Keyed narrowly.** An unlock is for ``(device id, device session, chat
  session key)``: another chat, another browser, or another session of the same
  device stays locked. Only the device session's digest is kept, as in
  ``devices.DeviceSessionStore``.
* **In memory only**, bounded, and it ends when the chat has had no turn from
  that browser for ``unlock_idle_minutes`` (sliding), ``unlock_max_hours`` after
  the touch, on ``chat.lock`` or sign-out, when the device session ends or the
  device is revoked or stops standing, when the chat is reset or deleted, and
  at a gateway restart. ``unlock_idle_minutes = 0`` turns unlocking off and,
  once the config change is live, ends every unlock; a lower idle time or
  maximum shortens the live ones (``hold_to_config``).
* **Decided at each tool call.** A turn's ceiling does not carry a higher
  elevation; it carries :attr:`ToolAuthority.unlock`, a token this store issued
  for the browser session and chat, and the tools ask
  (``authority.unlocked_elevation``) at every call whether the chat is unlocked
  now. Locking, an expiry or a revocation bites at the next tool call of a turn
  already running. A token is the same for every turn of one browser session in
  one chat, locked or not, so those turns keep the same standing
  (``task_runtime.same_standing``). Storage never keeps a token
  (``authority.stored_metadata``), so work read back later runs locked.

An unlock lifts the elevation cap and nothing else: the turn is still not the
operator's own (no operator origin, no owner-rooted chain), and every signed
method still needs its own signature.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

from agentos.session.keys import canonicalize_session_key

log = structlog.get_logger(__name__)

#: The event a browser session's connections get when one of its chats locks or unlocks.
CHANGED_EVENT = "chat.unlock.changed"
DEFAULT_IDLE_MINUTES = 15
DEFAULT_MAX_HOURS = 8
#: Bindings (browser session x chat) whose token is held, oldest dropped first.
MAX_BINDINGS = 4096
#: Live unlocks, oldest dropped first (a dropped one is locked).
MAX_UNLOCKS = 256

#: A browser session in one chat: (device id, device session digest, chat session key).
type UnlockKey = tuple[str, str, str]


@dataclass
class _Unlock:
    #: The elevation token of the owner's mode when it was unlocked.
    elevated: str
    created_at: int
    last_used_at: int
    idle_ms: int
    expires_at: int


def _limits(config: Any) -> tuple[int, int]:
    """``(unlock_idle_minutes, unlock_max_hours)`` from a gateway config."""
    devices = getattr(getattr(config, "auth", None), "devices", None)
    idle = getattr(devices, "unlock_idle_minutes", DEFAULT_IDLE_MINUTES)
    most = getattr(devices, "unlock_max_hours", DEFAULT_MAX_HOURS)
    return (
        idle if isinstance(idle, int) and idle >= 0 else DEFAULT_IDLE_MINUTES,
        most if isinstance(most, int) and most > 0 else DEFAULT_MAX_HOURS,
    )


def owner_elevation(config: Any) -> str | None:
    """The elevation token of the owner's configured ``[permissions] mode``."""
    from agentos.permissions import configured_default_elevated

    return configured_default_elevated(config)


def _key(device_id: str, session: str, chat: str) -> UnlockKey:
    return (device_id, session, canonicalize_session_key(chat))


class ChatUnlocks:
    """Unlocks and the tokens that name them, in memory, by device-session digest only."""

    def __init__(self, *, clock_ms: Callable[[], int] | None = None) -> None:
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.Lock()
        self._tokens: OrderedDict[UnlockKey, str] = OrderedDict()
        self._keys: dict[str, UnlockKey] = {}
        self._unlocks: OrderedDict[UnlockKey, _Unlock] = OrderedDict()

    def now_ms(self) -> int:
        """This store's clock (epoch ms): the status object's ``now``."""
        return self._clock_ms()

    def reset(self) -> None:
        with self._lock:
            self._tokens.clear()
            self._keys.clear()
            self._unlocks.clear()

    def token_for(self, device_id: str, session: str, chat: str) -> str:
        """The token naming this browser session in this chat; the same one while held."""
        key = _key(device_id, session, chat)
        with self._lock:
            token = self._tokens.get(key)
            if token is not None:
                self._tokens.move_to_end(key)
                return token
            token = secrets.token_hex(16)
            self._tokens[key] = token
            self._keys[token] = key
            while len(self._tokens) > MAX_BINDINGS:
                # The oldest binding with no unlock: many chats from one browser
                # never lock another's (live unlocks are far fewer than bindings).
                old_key = next(k for k in self._tokens if k not in self._unlocks)
                self._keys.pop(self._tokens.pop(old_key), None)
            return token

    def _live(self, key: UnlockKey, now: int) -> _Unlock | None:
        """The unlock for *key* if it has not lapsed; a lapsed one is dropped. Under the lock."""
        unlock = self._unlocks.get(key)
        if unlock is None:
            return None
        if now - unlock.last_used_at >= unlock.idle_ms or now >= unlock.expires_at:
            del self._unlocks[key]
            return None
        return unlock

    def unlock(
        self,
        device_id: str,
        session: str,
        chat: str,
        *,
        config: Any,
        mode: str | None = None,
        idle_minutes: object = None,
        max_hours: object = None,
    ) -> dict[str, Any] | None:
        """Unlock *chat* for this browser session; ``None`` when unlocking is off.

        *mode*, *idle_minutes* and *max_hours* are the terms the person signed
        for: the unlock grants no more than the mode and lasts no longer than
        either limit, even when the owner raised them since the terms were
        checked (an approval answer is checked before it is awaited).
        """
        from agentos.permission_modes import elevation_from_public
        from agentos.tools.authority import elevation_rank

        idle, most = _limits(config)
        if isinstance(idle_minutes, int) and not isinstance(idle_minutes, bool):
            idle = max(0, min(idle, idle_minutes))
        if isinstance(max_hours, int) and not isinstance(max_hours, bool) and max_hours > 0:
            most = min(most, max_hours)
        elevated = owner_elevation(config)
        if idle == 0 or elevated is None:
            return None
        if mode is not None:
            try:
                signed = elevation_from_public(mode)
            except ValueError:
                return None
            if elevation_rank(signed) < elevation_rank(elevated):
                elevated = signed
        key = _key(device_id, session, chat)
        now = self._clock_ms()
        self.token_for(*key)
        with self._lock:
            self._unlocks[key] = _Unlock(
                elevated=elevated,
                created_at=now,
                last_used_at=now,
                idle_ms=idle * 60_000,
                expires_at=now + most * 3_600_000,
            )
            self._unlocks.move_to_end(key)
            while len(self._unlocks) > MAX_UNLOCKS:
                self._unlocks.popitem(last=False)
        log.info("chat_unlock.unlocked", device_id=device_id, session_key=key[2])
        return self.status(device_id, session, chat, config=config)

    def touch(self, device_id: str, session: str, chat: str) -> None:
        """A turn from this browser in this chat: the idle limit starts again."""
        key = _key(device_id, session, chat)
        now = self._clock_ms()
        with self._lock:
            unlock = self._live(key, now)
            if unlock is not None:
                unlock.last_used_at = now

    def lock(self, device_id: str, session: str, chat: str) -> bool:
        """Lock *chat* for this browser session; whether it was unlocked."""
        with self._lock:
            return self._unlocks.pop(_key(device_id, session, chat), None) is not None

    def status(self, device_id: str, session: str, chat: str, *, config: Any) -> dict[str, Any]:
        """The wire status of *chat* for this browser session (``chat.unlock.status``)."""
        key = _key(device_id, session, chat)
        now = self._clock_ms()
        with self._lock:
            unlock = self._live(key, now)
            snapshot = (
                (
                    _granted(unlock.elevated, config),
                    unlock.last_used_at + unlock.idle_ms,
                    unlock.expires_at,
                )
                if unlock is not None
                else None
            )
        if snapshot is not None and not _device_session_live(device_id, session):
            self.lock(device_id, session, chat)
            snapshot = None
        return status_payload(key[2], config, applies=True, unlocked=snapshot, now=now)

    def elevation(self, token: str | None) -> str | None:
        """The owner's mode an unlock named by *token* grants now, or ``None`` when locked.

        Checked at each tool call: the unlock must not have lapsed, the device
        session must still be live and its device still standing. Capped at the
        owner's configured mode as it is now, when the gateway's config is known.
        """
        if not token:
            return None
        with self._lock:
            key = self._keys.get(token)
            unlock = self._live(key, self._clock_ms()) if key is not None else None
            elevated = unlock.elevated if unlock is not None else None
        if key is None or elevated is None:
            return None
        if not _device_session_live(key[0], key[1]):
            self.end(lambda k: k == key)
            return None
        from agentos.tools.builtin import control

        if control._gateway_config is not None:
            return _granted(elevated, control._gateway_config)
        return elevated

    def hold_to(self, config: Any) -> tuple[list[UnlockKey], list[UnlockKey]]:
        """Hold every live unlock to the settings *config* has now (a config change).

        ``unlock_idle_minutes = 0``, or no owner mode to unlock to, ends them
        all; a lower idle time or maximum shortens each (the maximum counted
        from its touch). ``(ended, shortened)``.
        """
        idle, most = _limits(config)
        off = idle == 0 or owner_elevation(config) is None
        now = self._clock_ms()
        shortened: list[UnlockKey] = []
        with self._lock:
            ended = list(self._unlocks) if off else []
            for key in ended:
                del self._unlocks[key]
            for key, unlock in list(self._unlocks.items()):
                idle_ms = min(unlock.idle_ms, idle * 60_000)
                expires_at = min(unlock.expires_at, unlock.created_at + most * 3_600_000)
                if (idle_ms, expires_at) == (unlock.idle_ms, unlock.expires_at):
                    continue
                unlock.idle_ms, unlock.expires_at = idle_ms, expires_at
                if self._live(key, now) is None:
                    ended.append(key)
                else:
                    shortened.append(key)
        if ended:
            log.info("chat_unlock.ended", count=len(ended), reason="config")
        return ended, shortened

    def end(self, which: Callable[[UnlockKey], bool]) -> list[UnlockKey]:
        """Lock every chat whose key *which* matches; the keys that were unlocked."""
        with self._lock:
            ended = [key for key in self._unlocks if which(key)]
            for key in ended:
                del self._unlocks[key]
        if ended:
            log.info("chat_unlock.ended", count=len(ended))
        return ended

    def end_device(self, device_id: str) -> list[UnlockKey]:
        return self.end(lambda key: key[0] == device_id)

    def end_device_session(self, session: str) -> list[UnlockKey]:
        return self.end(lambda key: key[1] == session)

    def end_chat(self, chat: str) -> list[UnlockKey]:
        canonical = canonicalize_session_key(chat)
        return self.end(lambda key: key[2] == canonical)

    def settle(self) -> list[UnlockKey]:
        """Lock every chat whose device no longer stands or whose session has ended."""
        with self._lock:
            keys = list(self._unlocks)
        gone = {key for key in keys if not _device_session_live(key[0], key[1])}
        return self.end(lambda key: key in gone) if gone else []


def _granted(elevated: str, config: Any) -> str | None:
    """What an unlock captured at *elevated* grants now: never above the owner's mode now."""
    from agentos.permissions import within_owner_mode

    return elevated if within_owner_mode(elevated, config) else owner_elevation(config)


def _device_session_live(device_id: str, session: str) -> bool:
    """Whether *session* is a live session of *device_id*, and the device still stands."""
    from agentos.gateway.devices import get_device_registry

    registry = get_device_registry()
    return (
        registry.sessions.device_of(session) == device_id
        and registry.standing(device_id) is not None
    )


def status_payload(
    chat: str,
    config: Any,
    *,
    applies: bool,
    unlocked: tuple[str | None, int, int] | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """The status object of ``chat.unlock.status`` and ``chat.unlock.changed``.

    *unlocked* is ``(elevation, idle expiry ms, absolute expiry ms)`` while
    unlocked. ``mode`` is what an unlock runs the chat at now: the owner's mode
    (``ask`` when the owner's config gives none). ``now`` is the gateway's
    clock, so a browser counts down from the difference and never compares
    the gateway's times with its own clock. ``available`` says whether an
    unlock would be granted now; it can be false while one still runs.
    """
    from agentos.permission_modes import public_mode_name

    idle, most = _limits(config)
    owner = owner_elevation(config)
    elevated = unlocked[0] if unlocked is not None else owner
    return {
        "sessionKey": chat,
        "applies": applies,
        "unlocked": unlocked is not None,
        "mode": public_mode_name(elevated) or "ask",
        "idleExpiresAt": unlocked[1] if unlocked is not None else None,
        "expiresAt": unlocked[2] if unlocked is not None else None,
        "idleMinutes": idle,
        "maxHours": most,
        "available": applies and idle > 0 and owner is not None,
        "now": now if now is not None else get_chat_unlocks().now_ms(),
    }


def announce(keys: list[UnlockKey], config: Any) -> None:
    """Tell each browser session whose chat in *keys* just locked (``chat.unlock.changed``)."""
    if not keys:
        return
    from agentos.gateway.websocket import post_to_device_session

    for _device_id, session, chat in keys:
        post_to_device_session(session, CHANGED_EVENT, status_payload(chat, config, applies=True))


def lock_chat(chat: str) -> None:
    """A chat that is reset or deleted locks for every browser that unlocked it.

    The one hook every way a chat starts over or goes away calls
    (``SessionManager`` reset and delete, the session runtime-state eviction,
    ``sessions.reset`` / ``sessions.delete`` / ``sessions.send`` with
    ``intent: "reset_same_key"``). Never raises.
    """
    try:
        from agentos.tools.builtin import control

        announce(get_chat_unlocks().end_chat(chat), control._gateway_config)
    except Exception:
        log.warning("chat_unlock.lock_chat_failed", session_key=chat, exc_info=True)


def hold_to_config(config: Any) -> None:
    """A config change went live: hold every unlock to it, and tell the browsers."""
    store = get_chat_unlocks()
    ended, shortened = store.hold_to(config)
    announce(ended, config)
    if not shortened:
        return
    from agentos.gateway.websocket import post_to_device_session

    for device_id, session, chat in shortened:
        post_to_device_session(
            session, CHANGED_EVENT, store.status(device_id, session, chat, config=config)
        )


_store = ChatUnlocks()


def get_chat_unlocks() -> ChatUnlocks:
    return _store


__all__ = [
    "CHANGED_EVENT",
    "ChatUnlocks",
    "UnlockKey",
    "announce",
    "get_chat_unlocks",
    "hold_to_config",
    "lock_chat",
    "owner_elevation",
    "status_payload",
]
