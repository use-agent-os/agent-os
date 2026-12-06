"""Subscription quota windows of the Claude Code and Codex CLIs.

Both CLIs already report, offline, how much of the account's subscription
windows is used: Claude Code emits a ``rate_limit_event`` line in its
``stream-json`` output, and Codex writes a ``token_count`` event with
``rate_limits`` into the session file it keeps under ``~/.codex/sessions``.
AgentOS reads those from the runs it already performs (harness turns and the
subscription CLI providers) and keeps the latest reading per harness and
account in ``<state>/usage/quota.json``. Nothing here calls a network service.

A window's used share only grows until the window resets, so a reading taken
before ``resets_at`` is a lower bound of the share used now; it turns stale
once ``resets_at`` has passed (or, without a reset time, after
:data:`STALE_WITHOUT_RESET_S`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import stat
import tempfile
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

#: Harnesses whose subscription windows are tracked.
QUOTA_HARNESSES = ("claude", "codex")
#: Window names: the rolling session window and the weekly one.
WINDOW_5H = "5h"
WINDOW_WEEKLY = "weekly"
WINDOWS = (WINDOW_5H, WINDOW_WEEKLY)
DEFAULT_ACCOUNT = "default"
#: A reading with no reset time is trusted this long.
STALE_WITHOUT_RESET_S = 6 * 3600
DEFAULT_QUOTA_DEFER_PCT = 90
#: Longest a scheduled run is deferred for a window, whatever its reset says.
MAX_DEFER_S = 7 * 24 * 3600 + 3600
QUOTA_FILE = "quota.json"
_TAIL_BYTES = 256 * 1024
#: A reading may be stamped this far ahead of the local clock; further is junk.
_CLOCK_SKEW_S = 300
#: Latest a window's reset may lie after its reading: the window plus slack.
_WINDOW_RESET_SPAN_S = {"5h": 6 * 3600, "weekly": 8 * 24 * 3600}
#: A used share above this is junk; up to it, it is shown as 100 %.
_MAX_USED_PCT = 1000.0
#: The ``_meta`` key under which the Claude ACP adapter forwards a
#: ``rate_limit_event``'s ``rate_limit_info`` on a ``usage_update``.
CLAUDE_ACP_RATE_LIMIT_META = "_claude/rateLimit"

#: Claude Code ``rateLimitType`` -> window.
_CLAUDE_TYPES = {"five_hour": WINDOW_5H, "seven_day": WINDOW_WEEKLY}


#: The wall clock readings and their checks use (tests set it).
_clock = time.time


@dataclass(slots=True)
class QuotaWindow:
    name: str
    used_pct: float
    resets_at: float | None
    observed_at: float
    source: str

    def stale(self, now: float | None = None) -> bool:
        now = _clock() if now is None else now
        if self.resets_at is not None:
            return now >= self.resets_at
        return now - self.observed_at > STALE_WITHOUT_RESET_S

    def plausible(self, now: float) -> bool:
        """Whether this could be a real reading: a share up to
        :data:`_MAX_USED_PCT`, taken no later than now (give or take clock
        skew), resetting no further after it than the window lasts."""
        if not (0.0 <= self.used_pct <= _MAX_USED_PCT) or not math.isfinite(self.observed_at):
            return False
        if self.observed_at <= 0 or self.observed_at > now + _CLOCK_SKEW_S:
            return False
        span = _WINDOW_RESET_SPAN_S.get(self.name)
        if span is None:
            return False
        return self.resets_at is None or self.resets_at <= self.observed_at + span

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        return {
            "window": self.name,
            "used_pct": round(min(self.used_pct, 100.0), 1),
            "resets_at": self.resets_at,
            "observed_at": self.observed_at,
            "source": self.source,
            "stale": self.stale(now),
        }


@dataclass(slots=True)
class QuotaSnapshot:
    harness: str
    account: str = DEFAULT_ACCOUNT
    windows: dict[str, QuotaWindow] = field(default_factory=dict)
    plan: str | None = None

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        windows = [self.windows[name].to_dict(now) for name in WINDOWS if name in self.windows]
        return {
            "harness": self.harness,
            "account": self.account,
            "plan": self.plan,
            "windows": windows,
            "observed_at": max((w["observed_at"] for w in windows), default=None),
            "stale": all(w["stale"] for w in windows) if windows else True,
        }


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int too large for a float
        return None
    return number if math.isfinite(number) else None


def _epoch(value: Any) -> float | None:
    number = _number(value)
    if number is None or number <= 0:
        return None
    # Some writers use milliseconds.
    return number / 1000.0 if number > 1e12 else number


# --------------------------------------------------------------------------
# Parsers
# --------------------------------------------------------------------------


def parse_claude_rate_limit(event: Mapping[str, Any], *, observed_at: float) -> list[QuotaWindow]:
    """Windows in one Claude Code ``rate_limit_event`` (``stream-json``).

    ``rate_limit_info.utilization`` is the used fraction (0-1, above 1 past the
    cap) of the window named by ``rateLimitType``; ``unifiedWindows`` (when
    present) carries ``five_hour`` and ``seven_day`` together. ``resetsAt`` is
    in epoch seconds. A ``rejected`` status without a utilization counts as
    100 %.
    """
    if event.get("type") != "rate_limit_event":
        return []
    info = event.get("rate_limit_info")
    if not isinstance(info, Mapping):
        return []
    source = "claude stream-json rate_limit_event"
    found: dict[str, QuotaWindow] = {}
    unified = info.get("unifiedWindows")
    if isinstance(unified, Mapping):
        for raw_name, name in _CLAUDE_TYPES.items():
            entry = unified.get(raw_name)
            if not isinstance(entry, Mapping):
                continue
            used = _number(entry.get("utilization"))
            if used is None:
                continue
            found[name] = QuotaWindow(
                name, max(0.0, used * 100), _epoch(entry.get("resetsAt")), observed_at, source
            )
    single = _CLAUDE_TYPES.get(str(info.get("rateLimitType") or ""))
    if single is not None and single not in found:
        used = _number(info.get("utilization"))
        if used is None and info.get("status") == "rejected":
            used = 1.0
        if used is not None:
            found[single] = QuotaWindow(
                single, max(0.0, used * 100), _epoch(info.get("resetsAt")), observed_at, source
            )
    return [found[n] for n in WINDOWS if n in found]


def _codex_window_name(minutes: Any, fallback: str) -> str | None:
    value = _number(minutes)
    if value is None:
        return fallback
    if value <= 24 * 60:
        return WINDOW_5H
    if value <= 8 * 24 * 60:
        return WINDOW_WEEKLY
    return None


def parse_codex_rate_limits(
    event: Mapping[str, Any], *, observed_at: float
) -> tuple[list[QuotaWindow], str | None]:
    """Windows in one Codex ``token_count`` event, and the plan it names.

    Takes a session-file line (``{"type": "event_msg", "payload": {...}}``),
    the payload itself or any object with a ``rate_limits`` member.
    ``primary`` is the short window and ``secondary`` the weekly one (told
    apart by ``window_minutes`` when present); ``used_percent`` is 0-100 and
    ``resets_at`` epoch seconds (``resets_in_seconds`` is also read).
    """
    payload: Mapping[str, Any] = event
    inner = event.get("payload")
    if isinstance(inner, Mapping):
        payload = inner
    msg = payload.get("msg")
    if isinstance(msg, Mapping) and "rate_limits" in msg:
        payload = msg
    limits = payload.get("rate_limits")
    if not isinstance(limits, Mapping):
        return [], None
    if limits.get("limit_id") not in (None, "codex"):
        # A per-model bucket, not the account's subscription windows.
        return [], None
    source = "codex session token_count"
    found: dict[str, QuotaWindow] = {}
    for key, fallback in (("primary", WINDOW_5H), ("secondary", WINDOW_WEEKLY)):
        entry = limits.get(key)
        if not isinstance(entry, Mapping):
            continue
        used = _number(entry.get("used_percent"))
        name = _codex_window_name(entry.get("window_minutes"), fallback)
        if used is None or name is None or name in found:
            continue
        resets_at = _epoch(entry.get("resets_at"))
        if resets_at is None:
            after = _number(entry.get("resets_in_seconds"))
            resets_at = observed_at + after if after is not None and after >= 0 else None
        found[name] = QuotaWindow(name, max(0.0, used), resets_at, observed_at, source)
    plan = limits.get("plan_type")
    return [found[n] for n in WINDOWS if n in found], plan if isinstance(plan, str) else None


def _line_time(obj: Mapping[str, Any], default: float) -> float:
    stamp = obj.get("timestamp")
    if isinstance(stamp, str) and stamp:
        from datetime import datetime

        with contextlib.suppress(ValueError, OverflowError, OSError):
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    return default


def _read_tail(path: str | os.PathLike[str]) -> tuple[bytes, float] | None:
    """The last :data:`_TAIL_BYTES` of a regular file and its mtime. Never a
    symlink (``O_NOFOLLOW``), a device or a FIFO (``O_NONBLOCK``, then
    ``S_ISREG``): the harness writes the directory this is read from."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        start = max(0, st.st_size - _TAIL_BYTES)
        os.lseek(fd, start, os.SEEK_SET)
        chunks: list[bytes] = []
        left = st.st_size - start
        while left > 0:
            chunk = os.read(fd, min(left, 64 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks), st.st_mtime
    except OSError:
        return None
    finally:
        os.close(fd)


def latest_codex_rate_limits(path: str | os.PathLike[str]) -> tuple[list[QuotaWindow], str | None]:
    """The last ``rate_limits`` a Codex session file holds (read from its tail)."""
    read = _read_tail(path)
    if read is None:
        return [], None
    tail, mtime = read
    for raw in reversed(tail.splitlines()):
        if b"rate_limits" not in raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, Mapping):
            continue
        windows, plan = parse_codex_rate_limits(obj, observed_at=_line_time(obj, mtime))
        if windows:
            return windows, plan
    return [], None


def codex_home(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    raw = env.get("CODEX_HOME")
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".codex"


def codex_session_file(session_id: str, *, home: Path | None = None) -> Path | None:
    """The Codex session file of *session_id*:
    ``<home>/sessions/YYYY/MM/DD/rollout-<time>-<session id>.jsonl``."""
    if not session_id or not all(c.isalnum() or c == "-" for c in session_id):
        return None
    root = (home or codex_home()) / "sessions"
    cached = _session_files.get((str(root), session_id))
    if cached is not None and cached.is_file():
        return cached
    if not root.is_dir():
        return None
    found = sorted(root.glob(f"*/*/*/rollout-*-{session_id}.jsonl"))
    if not found:
        return None
    if len(_session_files) >= 512:
        _session_files.clear()
    _session_files[(str(root), session_id)] = found[-1]
    return found[-1]


#: ``(sessions dir, session id)`` -> the file found for it last time.
_session_files: dict[tuple[str, str], Path] = {}


def account_for(harness: str, env: Mapping[str, str] | None = None) -> str:
    """Which account a run used, as far as the machine tells: the CLI's own
    config directory when it is moved off the default (``CLAUDE_CONFIG_DIR``,
    ``CODEX_HOME``), else ``default``. Never a credential."""
    env = os.environ if env is None else env
    key = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}.get(harness)
    raw = env.get(key) if key else None
    return os.path.expanduser(raw) if raw else DEFAULT_ACCOUNT


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------


class QuotaStore:
    """Latest windows per harness and account, in ``<dir>/quota.json``."""

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.path = Path(directory) / QUOTA_FILE
        # Turns record from the event loop and from worker threads at once.
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def snapshots(self, now: float | None = None) -> list[QuotaSnapshot]:
        """What is stored, without a window no real reading could give
        (:meth:`QuotaWindow.plausible`)."""
        now = _clock() if now is None else now
        out: list[QuotaSnapshot] = []
        for key, raw in sorted(self._load().items()):
            if not isinstance(raw, Mapping):
                continue
            harness, _, account = key.partition("|")
            snap = QuotaSnapshot(harness, account or DEFAULT_ACCOUNT, plan=raw.get("plan"))
            for name, w in (raw.get("windows") or {}).items():
                if name not in WINDOWS or not isinstance(w, Mapping):
                    continue
                used = _number(w.get("used_pct"))
                observed = _number(w.get("observed_at"))
                if used is None or observed is None:
                    continue
                window = QuotaWindow(
                    name, used, _epoch(w.get("resets_at")), observed, str(w.get("source") or "")
                )
                if window.plausible(now):
                    snap.windows[name] = window
            out.append(snap)
        return out

    def get(self, harness: str, account: str | None = None) -> list[QuotaSnapshot]:
        return [
            s
            for s in self.snapshots()
            if s.harness == harness and (account is None or s.account == account)
        ]

    def record(
        self,
        harness: str,
        windows: Iterable[QuotaWindow],
        *,
        account: str = DEFAULT_ACCOUNT,
        plan: str | None = None,
    ) -> bool:
        """Merge *windows* into the stored reading; an older reading of a window
        never replaces a newer one, and one no real reading could give is
        dropped (:meth:`QuotaWindow.plausible`). Whether anything changed."""
        now = _clock()
        windows = [w for w in windows if w.plausible(now)]
        if harness not in QUOTA_HARNESSES or not windows:
            return False
        with self._lock:
            return self._record_locked(harness, windows, account=account, plan=plan, now=now)

    def _record_locked(
        self,
        harness: str,
        windows: list[QuotaWindow],
        *,
        account: str,
        plan: str | None,
        now: float,
    ) -> bool:
        data = self._load()
        key = f"{harness}|{account}"
        raw_entry = data.get(key)
        entry: dict[str, Any] = raw_entry if isinstance(raw_entry, dict) else {}
        raw_windows = entry.get("windows")
        stored: dict[str, Any] = raw_windows if isinstance(raw_windows, dict) else {}
        changed = False
        for w in windows:
            old = stored.get(w.name)
            old_at = _number(old.get("observed_at")) if isinstance(old, Mapping) else None
            # A stored stamp from the future is junk, not a newer reading.
            if old_at is not None and w.observed_at < old_at <= now + _CLOCK_SKEW_S:
                continue
            stored[w.name] = {
                "used_pct": w.used_pct,
                "resets_at": w.resets_at,
                "observed_at": w.observed_at,
                "source": w.source,
            }
            changed = True
        if not changed:
            return False
        entry["windows"] = stored
        if plan:
            entry["plan"] = plan
        data[key] = entry
        try:
            self._write(data)
        except (OSError, ValueError):
            log.warning("usage.quota.write_failed", path=str(self.path), exc_info=True)
            return False
        log.info(
            "usage.quota.observed",
            harness=harness,
            windows={w.name: round(w.used_pct, 1) for w in windows},
        )
        return True

    def _write(self, data: Mapping[str, Any]) -> None:
        """Replace the file in one step, through a temp file of this write's
        own (0600: it names the CLIs' config directories)."""
        text = json.dumps(data, indent=2, sort_keys=True, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{QUOTA_FILE}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, self.path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)


_store: QuotaStore | None = None


def configure_quota_store(directory: str | os.PathLike[str] | None) -> QuotaStore | None:
    """Set (or clear) the process-wide store the capture points write to."""
    global _store
    _store = QuotaStore(directory) if directory is not None else None
    return _store


def get_quota_store() -> QuotaStore | None:
    return _store


def record_windows(
    harness: str,
    windows: Iterable[QuotaWindow],
    *,
    account: str | None = None,
    plan: str | None = None,
) -> None:
    """Capture point: never raises, a no-op without a configured store."""
    store = _store
    if store is None:
        return
    try:
        store.record(harness, windows, account=account or account_for(harness), plan=plan)
    except Exception:  # noqa: BLE001 - quota capture must not fail a run
        log.warning("usage.quota.record_failed", harness=harness, exc_info=True)


def observe_claude_line(obj: Mapping[str, Any], *, account: str | None = None) -> None:
    """Record a Claude Code ``stream-json`` line when it is a ``rate_limit_event``."""
    if obj.get("type") != "rate_limit_event":
        return
    try:
        windows = parse_claude_rate_limit(obj, observed_at=_clock())
    except Exception:  # noqa: BLE001 - quota capture must not fail a run
        log.warning("usage.quota.parse_failed", harness="claude", exc_info=True)
        return
    record_windows("claude", windows, account=account)


def observe_codex_event(obj: Mapping[str, Any], *, account: str | None = None) -> None:
    """Record a Codex event (``exec --json`` line or session-file line) carrying ``rate_limits``."""
    try:
        windows, plan = parse_codex_rate_limits(obj, observed_at=_line_time(obj, _clock()))
    except Exception:  # noqa: BLE001 - quota capture must not fail a run
        log.warning("usage.quota.parse_failed", harness="codex", exc_info=True)
        return
    if windows:
        record_windows("codex", windows, account=account, plan=plan)


def observe_codex_session(
    session_id: str | None,
    *,
    home: str | os.PathLike[str] | None = None,
    account: str | None = None,
) -> None:
    """After a Codex run: read the windows its session file recorded. *home* is
    the ``CODEX_HOME`` the run used (an isolated harness home holds a copy of
    the user's login, so the reading is still the user's account); *account*
    is the account the run used (default: this process's)."""
    if _store is None or not session_id:
        return
    try:
        path = codex_session_file(session_id, home=Path(home) if home else None)
        if path is None:
            return
        windows, plan = latest_codex_rate_limits(path)
    except Exception:  # noqa: BLE001
        log.warning("usage.quota.codex_read_failed", exc_info=True)
        return
    if windows:
        record_windows("codex", windows, account=account, plan=plan)


def _soon(fn: Any, /, *args: Any, **kwargs: Any) -> None:
    """Run *fn* off the event loop when one runs (it reads and writes files)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        fn(*args, **kwargs)
        return
    task = loop.create_task(asyncio.to_thread(fn, *args, **kwargs))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


def observe_codex_session_soon(
    session_id: str | None,
    *,
    home: str | os.PathLike[str] | None = None,
    account: str | None = None,
) -> None:
    """:func:`observe_codex_session` off the event loop when one runs."""
    if _store is None or not session_id:
        return
    _soon(observe_codex_session, session_id, home=home, account=account)


_pending: set[asyncio.Task[None]] = set()


def claude_rate_limit_in(session_update: str, meta: Any) -> dict[str, Any] | None:
    """The ``rate_limit_event`` the Claude ACP adapter forwards: a
    ``usage_update`` whose ``_meta`` holds the event's ``rate_limit_info``
    under :data:`CLAUDE_ACP_RATE_LIMIT_META`. Nothing else in ``_meta`` is
    read: other members carry tool output, which a third party writes."""
    if session_update != "usage_update" or not isinstance(meta, Mapping):
        return None
    info = meta.get(CLAUDE_ACP_RATE_LIMIT_META)
    if not isinstance(info, Mapping):
        return None
    return {"type": "rate_limit_event", "rate_limit_info": dict(info)}


def observe_claude_update(session_update: str, meta: Any) -> None:
    """Record the Claude Code rate-limit reading a harness ``session/update``
    carries (:func:`claude_rate_limit_in`), off the event loop."""
    if _store is None:
        return
    event = claude_rate_limit_in(session_update, meta)
    if event is not None:
        _soon(observe_claude_line, event)


# --------------------------------------------------------------------------
# Queries
# --------------------------------------------------------------------------


def quota_report(store: QuotaStore | None = None, *, now: float | None = None) -> dict[str, Any]:
    """``usage.quota``: every harness, with its accounts' windows."""
    store = store or _store
    now = _clock() if now is None else now
    snaps = store.snapshots(now) if store is not None else []
    harnesses = []
    for harness in QUOTA_HARNESSES:
        accounts = [s.to_dict(now) for s in snaps if s.harness == harness]
        harnesses.append({"harness": harness, "accounts": accounts})
    return {"harnesses": harnesses, "now": now}


@dataclass(frozen=True, slots=True)
class QuotaDeferral:
    harness: str
    window: str
    used_pct: float
    until: float

    def reason(self) -> str:
        return f"deferred: quota ({self.harness} {self.window} window at {self.used_pct:.0f}% used)"


def quota_deferral(
    harnesses: Iterable[str],
    *,
    threshold_pct: float,
    store: QuotaStore | None = None,
    now: float | None = None,
    env: Mapping[str, str] | None = None,
) -> QuotaDeferral | None:
    """Whether a run on *harnesses* should wait: a fresh window of any of them,
    for the account this process runs them with, at or over *threshold_pct*
    (0 disables). Until its reset, bounded by :data:`MAX_DEFER_S`; a stale or
    unknown reading (or one without a reset time) never defers."""
    store = store or _store
    if store is None or threshold_pct <= 0:
        return None
    now = _clock() if now is None else now
    wanted = {h for h in harnesses if h in QUOTA_HARNESSES}
    worst: QuotaDeferral | None = None
    for snap in store.snapshots(now):
        if snap.harness not in wanted or snap.account != account_for(snap.harness, env):
            continue
        for w in snap.windows.values():
            if w.stale(now) or w.used_pct < threshold_pct or w.resets_at is None:
                continue
            until = min(w.resets_at, now + MAX_DEFER_S)
            if worst is None or until > worst.until:
                worst = QuotaDeferral(snap.harness, w.name, w.used_pct, until)
    return worst
