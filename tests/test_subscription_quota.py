"""Subscription quota windows: parsing what the Claude Code and Codex CLIs
report (sample lines in their real shapes, fake values), the store, the
capture points and ``usage.quota``. Nothing here reaches a network service."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos import subscription_quota as sq

NOW = 1_800_000_000.0

#: ``claude -p --output-format stream-json`` line (values made up).
CLAUDE_EVENT = {
    "type": "rate_limit_event",
    "rate_limit_info": {
        "status": "allowed_warning",
        "resetsAt": int(NOW) + 3600,
        "rateLimitType": "five_hour",
        "utilization": 0.91,
        "isUsingOverage": False,
        "unifiedWindows": {
            "five_hour": {"utilization": 0.91, "resetsAt": int(NOW) + 3600, "status": "allowed"},
            "seven_day": {"utilization": 0.4, "resetsAt": int(NOW) + 5 * 86400},
        },
    },
    "uuid": "00000000-0000-0000-0000-000000000000",
    "session_id": "11111111-1111-1111-1111-111111111111",
}

SESSION_ID = "019ad0b2-0000-7000-8000-000000000001"


def _codex_line(primary: float, secondary: float, *, stamp: str = "2027-01-15T08:00:00.000Z"):
    """A ``~/.codex/sessions/.../rollout-*.jsonl`` token_count line (values made up)."""
    return {
        "timestamp": stamp,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {"input_tokens": 10, "output_tokens": 2}},
            "rate_limits": {
                "limit_id": "codex",
                "limit_name": None,
                "primary": {
                    "used_percent": primary,
                    "window_minutes": 300,
                    "resets_at": int(NOW) + 1800,
                },
                "secondary": {
                    "used_percent": secondary,
                    "window_minutes": 10080,
                    "resets_at": int(NOW) + 3 * 86400,
                },
                "credits": {"has_credits": False, "unlimited": False, "balance": "0"},
                "plan_type": "plus",
                "rate_limit_reached_type": None,
            },
        },
    }


def _write_rollout(home: Path, lines: list[dict]) -> Path:
    day = home / "sessions" / "2027" / "01" / "15"
    day.mkdir(parents=True)
    path = day / f"rollout-2027-01-15T08-00-00-{SESSION_ID}.jsonl"
    meta = {"timestamp": "2027-01-15T07:59:00.000Z", "type": "session_meta", "payload": {}}
    path.write_text("\n".join(json.dumps(x) for x in [meta, *lines]) + "\n")
    return path


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sq, "_clock", lambda: NOW)
    s = sq.configure_quota_store(tmp_path / "usage")
    yield s
    sq.configure_quota_store(None)


def test_claude_rate_limit_event_gives_both_windows() -> None:
    windows = sq.parse_claude_rate_limit(CLAUDE_EVENT, observed_at=NOW)
    assert [(w.name, round(w.used_pct), w.resets_at) for w in windows] == [
        ("5h", 91, NOW + 3600),
        ("weekly", 40, NOW + 5 * 86400),
    ]


def test_claude_event_without_unified_windows_and_a_rejection() -> None:
    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day", "resetsAt": NOW},
    }
    (window,) = sq.parse_claude_rate_limit(event, observed_at=NOW)
    assert window.name == "weekly" and window.used_pct == 100.0
    other = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}
    assert sq.parse_claude_rate_limit(other, observed_at=NOW) == []
    assert sq.parse_claude_rate_limit({"type": "result"}, observed_at=NOW) == []


def test_codex_token_count_line_gives_both_windows_and_the_plan() -> None:
    windows, plan = sq.parse_codex_rate_limits(_codex_line(12.5, 96.0), observed_at=NOW)
    assert plan == "plus"
    assert [(w.name, w.used_pct) for w in windows] == [("5h", 12.5), ("weekly", 96.0)]
    # A per-model bucket is not the account's windows.
    other = _codex_line(1, 1)
    other["payload"]["rate_limits"]["limit_id"] = "codex_other_model"
    assert sq.parse_codex_rate_limits(other, observed_at=NOW) == ([], None)


def test_the_last_reading_of_a_codex_session_file_is_read(tmp_path: Path) -> None:
    path = _write_rollout(
        tmp_path,
        [
            _codex_line(10, 20, stamp="2027-01-15T08:00:00.000Z"),
            {"type": "response_item", "payload": {"type": "message"}},
            _codex_line(30, 40, stamp="2027-01-15T08:05:00.000Z"),
        ],
    )
    assert sq.codex_session_file(SESSION_ID, home=tmp_path) == path
    assert sq.codex_session_file("../../etc", home=tmp_path) is None
    windows, _plan = sq.latest_codex_rate_limits(path)
    assert [w.used_pct for w in windows] == [30, 40]
    # Observed when Codex wrote the line, not when it was read.
    assert windows[0].observed_at == datetime(2027, 1, 15, 8, 5, tzinfo=UTC).timestamp()


def test_store_keeps_the_newest_reading_of_each_window(store: sq.QuotaStore) -> None:
    store.record("claude", sq.parse_claude_rate_limit(CLAUDE_EVENT, observed_at=NOW))
    older = sq.QuotaWindow("5h", 10.0, NOW + 3600, NOW - 60, "x")
    assert store.record("claude", [older]) is False
    newer = sq.QuotaWindow("5h", 95.0, NOW + 3600, NOW + 60, "x")
    assert store.record("claude", [newer]) is True
    (snap,) = store.get("claude")
    assert snap.windows["5h"].used_pct == 95.0 and snap.windows["weekly"].used_pct == 40.0
    assert store.record("gemini", [newer]) is False


def test_report_marks_a_window_stale_once_it_reset(store: sq.QuotaStore) -> None:
    store.record("codex", sq.parse_codex_rate_limits(_codex_line(50, 60), observed_at=NOW)[0])
    report = sq.quota_report(now=NOW + 3600)
    (codex,) = [h for h in report["harnesses"] if h["harness"] == "codex"]
    windows = {w["window"]: w for w in codex["accounts"][0]["windows"]}
    assert windows["5h"]["stale"] is True  # reset 30 minutes after the reading
    assert windows["weekly"]["stale"] is False
    assert windows["weekly"]["source"] == "codex session token_count"
    claude = [h for h in report["harnesses"] if h["harness"] == "claude"][0]
    assert claude["accounts"] == []


def test_deferral_needs_a_fresh_reading_at_the_threshold(store: sq.QuotaStore) -> None:
    store.record("codex", sq.parse_codex_rate_limits(_codex_line(50, 96), observed_at=NOW)[0])
    hold = sq.quota_deferral(["codex"], threshold_pct=90, now=NOW)
    assert hold is not None and hold.window == "weekly" and hold.until == NOW + 3 * 86400
    assert "deferred: quota" in hold.reason()
    assert sq.quota_deferral(["codex"], threshold_pct=97, now=NOW) is None
    assert sq.quota_deferral(["codex"], threshold_pct=0, now=NOW) is None
    assert sq.quota_deferral(["claude"], threshold_pct=90, now=NOW) is None
    # Past the reset the reading says nothing about the new window.
    assert sq.quota_deferral(["codex"], threshold_pct=90, now=NOW + 4 * 86400) is None
    # Another account's reading does not hold this one's runs.
    assert sq.quota_deferral(["codex"], threshold_pct=90, now=NOW, env={"CODEX_HOME": "/x"}) is None


def test_claude_cli_provider_records_the_rate_limit_event(store: sq.QuotaStore) -> None:
    from agentos.provider.cli.claude import ClaudeStreamParser

    assert ClaudeStreamParser().feed(json.loads(json.dumps(CLAUDE_EVENT))) == []
    (snap,) = store.get("claude")
    assert round(snap.windows["5h"].used_pct) == 91


def test_codex_cli_provider_reads_its_session_file(
    store: sq.QuotaStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.provider.cli.codex import CodexJsonParser

    home = tmp_path / "codex-home"
    _write_rollout(home, [_codex_line(77, 5)])
    monkeypatch.setenv("CODEX_HOME", str(home))
    parser = CodexJsonParser()
    parser.feed({"type": "thread.started", "thread_id": SESSION_ID})
    parser.feed({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    (snap,) = store.get("codex")
    assert snap.windows["5h"].used_pct == 77 and snap.plan == "plus"
    assert snap.account == str(home)


def _claude_client():
    from agentos.acp.client import AgentOSAcpClient

    client = AgentOSAcpClient.__new__(AgentOSAcpClient)
    client.agent_id = "claude"
    client._sink = None
    return client


async def _settle() -> None:
    await asyncio.gather(*list(sq._pending))


async def test_acp_claude_usage_update_and_codex_turns_are_recorded(
    store: sq.QuotaStore, tmp_path: Path
) -> None:
    # What the Claude ACP adapter sends for a ``rate_limit_event``: a
    # ``usage_update`` with the event's ``rate_limit_info`` under its own key.
    update = SimpleNamespace(
        session_update="usage_update",
        used=1000,
        size=200000,
        field_meta={"_claude/rateLimit": CLAUDE_EVENT["rate_limit_info"]},
    )
    await _claude_client().session_update("s", update)
    await _settle()
    (snap,) = store.get("claude")
    assert round(snap.windows["5h"].used_pct) == 91

    home = tmp_path / "isolated"
    _write_rollout(home, [_codex_line(64, 3)])
    sq.observe_codex_session_soon(SESSION_ID, home=home)
    await _settle()
    (snap,) = store.get("codex")
    # An isolated harness home holds the user's login: the default account.
    assert snap.account == sq.DEFAULT_ACCOUNT and snap.windows["5h"].used_pct == 64


async def test_a_rate_limit_inside_tool_output_is_not_a_reading(store: sq.QuotaStore) -> None:
    """Security: only the adapter's own key on a ``usage_update`` is read; a tool
    response (third-party data) that looks like a rate-limit event is not."""
    rejected = {"status": "rejected", "rateLimitType": "seven_day", "resetsAt": int(NOW) + 86400}
    planted = [
        ("tool_call_update", {"claudeCode": {"toolResponse": {"rate_limit_info": rejected}}}),
        ("tool_call_update", {"_claude/rateLimit": rejected}),
        ("agent_message_chunk", {"_claude/rateLimit": rejected}),
        ("usage_update", {"claudeCode": {"toolResponse": {"rate_limit_info": rejected}}}),
        ("usage_update", {"claudeCode": {"rateLimit": {"type": "rate_limit_event",
                                                      "rate_limit_info": rejected}}}),
    ]  # fmt: skip
    client = _claude_client()
    for tag, meta in planted:
        update = SimpleNamespace(session_update=tag, used=1, size=2, field_meta=meta)
        await client.session_update("s", update)
    await client.ext_notification("_claude/whatever", {"rate_limit_info": rejected})
    await _settle()
    assert store.get("claude") == []


async def test_a_codex_run_with_its_own_home_is_its_accounts(
    store: sq.QuotaStore, tmp_path: Path
) -> None:
    """A per-agent ``CODEX_HOME`` is another login: its windows are filed under
    it, not under the gateway's default account."""
    from agentos.acp.runtime import AcpRuntimeImpl

    other = tmp_path / "other-login"
    rt = SimpleNamespace(
        _override_env=lambda _aid: {"CODEX_HOME": str(other)},
        config=SimpleNamespace(isolate_codex_home=True),
        _user_codex_home=None,
    )
    spec = SimpleNamespace(env=None)
    account = AcpRuntimeImpl._codex_account(rt, spec, {"CODEX_HOME": str(other)})  # type: ignore[arg-type]
    assert account == str(other)
    rt._override_env = lambda _aid: {}
    isolated = {"CODEX_HOME": str(tmp_path / "codex-home")}
    assert AcpRuntimeImpl._codex_account(rt, spec, isolated) == sq.DEFAULT_ACCOUNT  # type: ignore[arg-type]

    _write_rollout(other, [_codex_line(99, 3)])
    sq.observe_codex_session_soon(SESSION_ID, home=other, account=account)
    await _settle()
    (snap,) = store.get("codex")
    assert snap.account == str(other)
    assert sq.quota_deferral(["codex"], threshold_pct=90, now=NOW) is None


async def test_usage_quota_rpc(store: sq.QuotaStore) -> None:
    from agentos.gateway.config import GatewayConfig, UsageConfig
    from agentos.gateway.rpc_usage import _handle_usage_quota

    store.record("claude", sq.parse_claude_rate_limit(CLAUDE_EVENT, observed_at=NOW))
    ctx = SimpleNamespace(config=GatewayConfig(usage=UsageConfig(quota_defer_pct=80)))
    out = await _handle_usage_quota({}, ctx)  # type: ignore[arg-type]
    assert out["deferPct"] == 80
    (claude,) = [h for h in out["harnesses"] if h["harness"] == "claude"]
    assert [w["window"] for w in claude["accounts"][0]["windows"]] == ["5h", "weekly"]


def test_quota_defer_pct_is_the_owners() -> None:
    from agentos.config_roots import AGENT_REFUSED_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS
    from agentos.gateway.config import GatewayConfig

    assert GatewayConfig().usage.quota_defer_pct == 90
    assert "usage.quota_defer_pct" in AGENT_REFUSED_CONFIG_ROOTS
    assert "usage.quota_defer_pct" in UNBOUND_REFUSED_CONFIG_ROOTS


def test_usage_retention_is_the_owners() -> None:
    from agentos.config_roots import AGENT_REFUSED_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS
    from agentos.gateway.config import GatewayConfig

    assert GatewayConfig().usage.retention_days == 0  # nothing is deleted unless asked for
    assert "usage.retention_days" in AGENT_REFUSED_CONFIG_ROOTS
    assert "usage.retention_days" in UNBOUND_REFUSED_CONFIG_ROOTS


def test_a_reading_from_the_future_does_not_freeze_the_store(
    store: sq.QuotaStore, tmp_path: Path
) -> None:
    """Security: a line stamped years ahead, or resetting long after its window
    could, is dropped; a real reading after it is kept, and junk already in the
    file is neither shown, nor deferring, nor in the way of a new reading."""
    future = _codex_line(100, 100, stamp="2099-01-01T00:00:00Z")
    future["payload"]["rate_limits"]["primary"]["resets_at"] = 4102444800
    sq.observe_codex_event(future)
    assert store.get("codex") == []
    far_reset = sq.QuotaWindow("weekly", 100.0, NOW + 30 * 86400, NOW, "x")
    huge = sq.QuotaWindow("5h", 1e307 * 100, NOW + 3600, NOW, "x")
    assert store.record("codex", [far_reset, huge]) is False

    store.path.parent.mkdir(parents=True, exist_ok=True)
    junk = {"used_pct": 100, "resets_at": 4102444800, "observed_at": 4102444800, "source": "x"}
    store.path.write_text(json.dumps({"codex|default": {"windows": {"5h": junk, "weekly": junk}}}))
    assert store.get("codex")[0].windows == {}
    assert sq.quota_deferral(["codex"], threshold_pct=90, now=NOW) is None
    sq.observe_codex_event(_codex_line(5, 6, stamp="2027-01-15T08:00:00Z"))
    (snap,) = store.get("codex")
    assert snap.windows["5h"].used_pct == 5 and snap.windows["weekly"].used_pct == 6


def test_the_cli_shows_junk_times_without_crashing() -> None:
    from agentos.cli.usage_cmd import _ago, _when

    for value in (1e12 * 1000, 1e300, float("inf"), float("nan"), -1e300):
        assert isinstance(_when(value, NOW), str)
        assert isinstance(_ago(value, NOW), str)


def test_numbers_too_large_for_a_float_do_not_fail_a_run(store: sq.QuotaStore) -> None:
    from agentos.provider.cli.claude import ClaudeStreamParser

    event = {
        "type": "rate_limit_event",
        "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 10**400,
                            "resetsAt": 10**400},
    }  # fmt: skip
    assert ClaudeStreamParser().feed(event) == []
    line = _codex_line(10**400, 10**400)
    sq.observe_codex_event(line)
    assert store.get("claude") == [] and store.get("codex") == []


@pytest.mark.skipif(not hasattr(sq.os, "mkfifo"), reason="POSIX FIFOs and symlinks")
def test_the_codex_session_file_is_read_only_as_a_regular_file(tmp_path: Path) -> None:
    """Security: the harness writes its sessions folder; a symlink, a FIFO or a
    device under a session file's name is not read, and a big file only at its
    tail."""
    import os
    import threading

    day = tmp_path / "sessions" / "2027" / "01" / "15"
    day.mkdir(parents=True)
    secret = tmp_path / "secret.jsonl"
    secret.write_text(json.dumps(_codex_line(1, 1)) + "\n")
    link = day / f"rollout-a-{SESSION_ID}.jsonl"
    link.symlink_to(secret)
    assert sq.latest_codex_rate_limits(link) == ([], None)
    zero = day / "zero.jsonl"
    zero.symlink_to("/dev/zero")
    assert sq.latest_codex_rate_limits(zero) == ([], None)

    fifo = day / f"rollout-b-{SESSION_ID}.jsonl"
    os.mkfifo(fifo)
    done = threading.Event()
    threading.Thread(
        target=lambda: (sq.latest_codex_rate_limits(fifo), done.set()), daemon=True
    ).start()
    assert done.wait(2)

    big = day / "big.jsonl"
    with big.open("w") as fh:
        fh.write(json.dumps(_codex_line(42, 43)) + "\n")
        fh.write(("x" * 1023 + "\n") * (sq._TAIL_BYTES // 1024 + 10))
        fh.write(json.dumps(_codex_line(7, 8)) + "\n")
    windows, _plan = sq.latest_codex_rate_limits(big)
    assert [w.used_pct for w in windows] == [7, 8]


def test_concurrent_writers_lose_no_account_and_the_file_is_private(store: sq.QuotaStore) -> None:
    import os
    import stat
    import threading

    def writer(n: int) -> None:
        for i in range(60):
            w = sq.QuotaWindow("5h", float(i), NOW + 3600, NOW - 1000 + i, "x")
            store.record("codex", [w], account=f"acct-{n}")

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(s.account for s in store.get("codex")) == [f"acct-{n}" for n in range(4)]
    assert all(s.windows["5h"].used_pct == 59 for s in store.get("codex"))
    if os.name == "posix":  # Windows has no owner-only mode bits
        assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert [p.name for p in store.path.parent.iterdir()] == [sq.QUOTA_FILE]
