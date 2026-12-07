"""A completion says which tool calls a child was refused and where a harness left its work."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agentos.gateway.subagent_announce import (
    _announce_to_parent_channel,
    _build_terminal_group_payloads,
    _format_parent_wake_message,
    _report_fields,
    blocked_tools_line,
    format_run_results,
    worktree_lines,
)
from agentos.tools import refusals

REFUSED = {"tool": "write_file", "reason": "requires human approval, but this run is unattended"}
REPORT = {
    "path": "/srv/state/acp/worktrees/abc/acp-1",
    "branch": "acp-1",
    "base_ref": "HEAD",
    "repo_root": "/srv/project",
    "commits": 2,
    "diff_stat": "3 files changed, 10 insertions(+), 2 deletions(-)",
    "uncommitted": 1,
    "merge_command": "git -C /srv/project merge acp-1",
}


def _payload(**extra: Any) -> dict[str, Any]:
    return {
        "type": "subagent_completion",
        "child_session_key": "agent:researcher:subagent:c1",
        "agent_id": "researcher",
        "status": "succeeded",
        "result": {"text": "all done"},
        **extra,
    }


def test_a_run_result_names_the_refused_tools_and_the_worktree() -> None:
    plain = format_run_results([_payload()])
    told = format_run_results(
        [_payload(blocked_tools=[REFUSED, {"tool": "cron", "agent": "tester"}], worktree=REPORT)]
    )

    assert plain.startswith("[Subagents: 1/1 succeeded. Subagent outputs")
    assert "refused" not in plain and "worktree" not in plain
    assert told.startswith("[Subagents: 1/1 succeeded, 1 of them refused tool calls")
    assert (
        "[refused_tools: write_file (requires human approval, but this run is unattended); "
        "tester: cron]" in told
    )
    assert "[worktree=/srv/state/acp/worktrees/abc/acp-1 branch=acp-1 base=HEAD]" in told
    assert "[changes=3 files changed, 10 insertions(+), 2 deletions(-); 2 commit(s)" in told
    assert "[merge_with=git -C /srv/project merge acp-1 (nothing is merged for you)]" in told


def test_a_wake_without_refusals_reads_as_before() -> None:
    wake = _format_parent_wake_message("t1", [_payload()])

    assert "Subagents: 1/1 succeeded\n" in wake
    assert wake.endswith("Mention failed or timed-out children explicitly.")
    assert blocked_tools_line(_payload()) is None and worktree_lines(_payload()) == []


def test_a_clean_worktree_says_no_changes_and_no_uncommitted_line() -> None:
    lines = worktree_lines(
        _payload(worktree={**REPORT, "commits": 0, "diff_stat": "", "uncommitted": 0})
    )

    assert lines[1] == "changes=no changes"
    assert not any(line.startswith("uncommitted=") for line in lines)


def test_a_prepared_worktree_says_what_it_brought_in() -> None:
    prepared = {
        "copied": [".env", "config/local.json"],
        "shared_dirs": ["node_modules"],
        "setup": {"command": "npm ci", "status": "ok", "exit_code": 0},
    }
    lines = worktree_lines(_payload(worktree={**REPORT, "prepared": prepared}))

    assert lines[-1] == "prepared=copied .env, config/local.json; shared node_modules; setup ok"
    assert not any(
        line.startswith("prepared=") for line in worktree_lines(_payload(worktree=REPORT))
    )


def test_a_report_whose_changes_were_not_read_says_so() -> None:
    from agentos.acp.worktree import WORKTREE_REPORT_SKIPPED

    lines = worktree_lines(_payload(worktree={**REPORT, "notice": WORKTREE_REPORT_SKIPPED}))

    assert f"notice={WORKTREE_REPORT_SKIPPED}" in lines
    assert not any(line.startswith("notice=") for line in worktree_lines(_payload(worktree=REPORT)))


def test_a_malformed_record_is_ignored() -> None:
    odd = _payload(blocked_tools=["write_file", {"reason": "no tool"}, 3], worktree="x")

    assert blocked_tools_line(odd) is None and worktree_lines(odd) == []


def test_a_row_read_before_the_childs_own_report_still_has_its_refusals() -> None:
    key = "agent:researcher:subagent:early"
    row = SimpleNamespace(session_key=key, origin={"kind": "subagent"})
    refusals.note_refusal(key, "write_file", REFUSED["reason"])
    try:
        assert _report_fields(row) == {"blocked_tools": [REFUSED]}
    finally:
        assert refusals.take_refusals(key) == [REFUSED]
    assert _report_fields(row) == {}


async def test_a_group_read_while_the_childs_report_moves_its_refusals_still_has_them() -> None:
    """The group's rows are listed, then the child's own announce writes its
    refusals onto its row and drops the record: the stale row has neither."""
    key = "agent:researcher:subagent:racing"
    stale = {
        "session_key": key,
        "spawned_by": "agent:main:cron:job",
        "status": "done",
        "agent_id": "researcher",
        "origin": {"kind": "subagent", "parent_task_id": "t1"},
    }
    fresh = {**stale, "origin": {**stale["origin"], "blocked_tools": [REFUSED]}}
    current = {"row": stale}

    class _Sessions:
        async def list_sessions(self, **_kwargs: Any) -> list[Any]:
            rows = [current["row"]]
            # The child's announce lands between this read and its use.
            current["row"] = fresh
            refusals.take_refusals(key)
            return rows

        async def get_session(self, session_key: str) -> Any:
            return current["row"] if session_key == key else None

    refusals.note_refusal(key, REFUSED["tool"], REFUSED["reason"])
    try:
        payloads = await _build_terminal_group_payloads(
            parent_session_key="agent:main:cron:job",
            parent_task_id="t1",
            session_manager=_Sessions(),
        )
    finally:
        refusals.take_refusals(key)

    assert payloads is not None and payloads[0].get("blocked_tools") == [REFUSED]
    assert "1 of them refused tool calls" in _format_parent_wake_message("t1", payloads)


async def test_the_chat_notice_names_the_refused_tools_without_the_reasons() -> None:
    sent: list[Any] = []

    class _Adapter:
        async def send(self, message: Any) -> None:
            sent.append(message)

    parent = SimpleNamespace(last_channel="tg", last_to="42", last_thread_id=None)
    manager = SimpleNamespace(get=lambda name: _Adapter() if name == "tg" else None)

    # A reason can name a path on the host, a job or a config key.
    detail = "ACP_CWD_NOT_ALLOWED: /srv/secret-project is outside [acp] allowed_cwds"
    blocked = [
        REFUSED,
        {"tool": "sessions_spawn", "reason": detail, "agent": "tester"},
        {"tool": "write_file", "reason": "another reason"},
    ]
    payload = _payload(blocked_tools=blocked)

    await _announce_to_parent_channel(payload, parent=parent, channel_manager=manager)
    await _announce_to_parent_channel(_payload(), parent=parent, channel_manager=manager)

    assert sent[0].content.endswith("Refused tool calls: write_file, sessions_spawn")
    for reason in (REFUSED["reason"], detail, "secret-project", "allowed_cwds"):
        assert reason not in sent[0].content
    assert "Refused" not in sent[1].content
    # The reasons stay where the parent and the console read them.
    assert REFUSED["reason"] in str(blocked_tools_line(payload))
    assert "tester: sessions_spawn (ACP_CWD_NOT_ALLOWED" in str(blocked_tools_line(payload))


def test_refusals_are_bounded_and_deduplicated() -> None:
    key = "agent:researcher:subagent:many"
    try:
        for index in range(refusals.MAX_PER_SESSION + 5):
            refusals.note_refusal(key, f"tool_{index}", "x" * 1000)
        refusals.note_refusal(key, "tool_0", "x" * 1000)
        kept = refusals.peek_refusals(key)
        assert len(kept) == refusals.MAX_PER_SESSION
        assert all(len(entry["reason"]) <= 300 for entry in kept)
    finally:
        refusals.take_refusals(key)
    assert refusals.peek_refusals(key) == []
