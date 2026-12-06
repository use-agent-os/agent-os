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


async def test_acp_claude_meta_and_codex_turns_are_recorded(
    store: sq.QuotaStore, tmp_path: Path
) -> None:
    from agentos.acp.client import AgentOSAcpClient

    client = AgentOSAcpClient.__new__(AgentOSAcpClient)
    client.agent_id = "claude"
    client._sink = None
    update = SimpleNamespace(
        session_update="agent_message_chunk",
        field_meta={"claudeCode": {"rateLimit": CLAUDE_EVENT}},
    )
    await client.session_update("s", update)
    assert store.get("claude")

    home = tmp_path / "isolated"
    _write_rollout(home, [_codex_line(64, 3)])
    sq.observe_codex_session_soon(SESSION_ID, home=home)
    await asyncio.gather(*list(sq._pending))
    (snap,) = store.get("codex")
    # An isolated harness home holds the user's login: the default account.
    assert snap.account == sq.DEFAULT_ACCOUNT and snap.windows["5h"].used_pct == 64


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
