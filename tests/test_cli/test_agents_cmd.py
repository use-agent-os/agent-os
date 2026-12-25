"""CLI tests for `agentos agents`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app
from agentos.onboarding.config_store import (
    ConfigChangedError,
    ConfigLockTimeoutError,
    load_config,
    persist_config,
)

runner = CliRunner()


def _setenv(monkeypatch, tmp_path: Path) -> Path:
    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    return target


def test_agents_list_json_includes_builtin_main(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agents", "list", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload[0]["id"] == "main"
    assert payload[0]["isBuiltin"] is True


def test_agents_add_json_persists_config_entry(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agents", "add", "ops", "--model", "openai/test", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["id"] == "ops"
    assert payload["model"] == "openai/test"
    cfg = load_config(target)
    assert [entry.id for entry in cfg.agents] == ["ops"]
    text = target.read_text(encoding="utf-8")
    assert "agents = [" in text
    assert 'id = "ops"' in text


def test_agents_add_duplicate_fails(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    first = runner.invoke(app, ["agents", "add", "ops", "--json"])
    assert first.exit_code == 0, first.stdout

    result = runner.invoke(app, ["agents", "add", "ops", "--json"])

    assert result.exit_code == 2
    combined = result.stdout + (result.stderr or "")
    assert "already exists" in combined


def test_agents_delete_main_rejected(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agents", "delete", "main", "--force", "--json"])

    assert result.exit_code == 2
    combined = result.stdout + (result.stderr or "")
    assert "builtin agent" in combined


def test_agents_delete_force_json_removes_config_entry(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    add_result = runner.invoke(app, ["agents", "add", "ops", "--json"])
    assert add_result.exit_code == 0, add_result.stdout

    result = runner.invoke(app, ["agents", "delete", "ops", "--force", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload == {
        "id": "ops",
        "deleted": True,
        "workspaceDeleted": False,
        "stateDeleted": False,
        "removedFromAllowAgents": [],
    }
    assert load_config(target).agents == []


# -- routing bindings ---------------------------------------------------------


def _invoke(*args: str):
    result = runner.invoke(app, ["agents", *args])
    assert result.exit_code == 0, result.stdout + (result.stderr or "")
    return result


def test_agents_bind_bindings_unbind_round_trip(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    _invoke("add", "ops", "--json")

    bound = json.loads(
        _invoke(
            "bind",
            "--agent",
            "ops",
            "--channel",
            "telegram",
            "--account",
            "personal",
            "--peer-kind",
            "group",
            "--peer",
            "-100123",
            "--json",
        ).stdout
    )
    assert bound == {
        "index": 0,
        "agentId": "ops",
        "match": {
            "channel": "telegram",
            "account": "personal",
            "peerKind": "group",
            "peerId": "-100123",
        },
        "tier": "peer",
        "warnings": [],
    }
    _invoke("bind", "--agent", "ops", "--channel", "slack", "--team", "T1")
    cfg = load_config(target)
    assert [b.match.channel for b in cfg.bindings] == ["telegram", "slack"]

    listed = json.loads(_invoke("bindings", "--json").stdout)
    assert [b["tier"] for b in listed] == ["peer", "team"]
    assert json.loads(_invoke("bindings", "--agent", "main", "--json").stdout) == []

    removed = json.loads(
        _invoke("unbind", "--agent", "ops", "--channel", "slack", "--team", "T1", "--json").stdout
    )
    assert [b["match"] for b in removed["removed"]] == [{"channel": "slack", "teamId": "T1"}]
    assert [b.match.channel for b in load_config(target).bindings] == ["telegram"]

    _invoke("unbind", "--agent", "ops", "--all")
    assert load_config(target).bindings == []
    assert "[[bindings]]" not in target.read_text(encoding="utf-8")


def test_agents_bind_refuses_unknown_agent_unless_forced(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    refused = runner.invoke(app, ["agents", "bind", "--agent", "ghost", "--channel", "telegram"])
    assert refused.exit_code == 2
    output = refused.stdout + (refused.stderr or "")
    assert 'No agent "ghost" is defined' in output and "--force" in output
    assert not target.exists() or load_config(target).bindings == []

    result = _invoke("bind", "--agent", "ghost", "--channel", "telegram", "--force")
    assert "Bound: telegram -> ghost (channel tier)" in result.stdout
    assert 'agent "ghost" does not exist yet' in result.stdout
    assert "channel entry's agent_id" in result.stdout
    assert "restarting the gateway" in result.stdout
    assert [b.agent_id for b in load_config(target).bindings] == ["ghost"]


def test_agents_bind_refuses_duplicate_match_and_peer_without_kind(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    _invoke("add", "ops")
    _invoke("bind", "--agent", "ops", "--channel", "telegram")
    dup = runner.invoke(app, ["agents", "bind", "--agent", "x", "--channel", "telegram"])
    assert dup.exit_code == 2
    assert "already routes" in dup.stdout + (dup.stderr or "")
    bad = runner.invoke(
        app, ["agents", "bind", "--agent", "x", "--channel", "telegram", "--peer", "1"]
    )
    assert bad.exit_code == 2


def test_agents_unbind_without_match_fails(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    missing = runner.invoke(app, ["agents", "unbind", "--agent", "ops", "--channel", "telegram"])
    assert missing.exit_code == 2
    assert "No binding matches" in missing.stdout + (missing.stderr or "")
    no_agent = runner.invoke(app, ["agents", "unbind", "--all"])
    assert no_agent.exit_code == 2


def test_agents_add_bind_and_list_bindings(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    payload = json.loads(
        _invoke(
            "add", "ops", "--bind", "telegram:personal:group=-100123", "--bind", "slack", "--json"
        ).stdout
    )
    assert [b["tier"] for b in payload["bindings"]] == ["peer", "channel"]
    cfg = load_config(target)
    assert [b.agent_id for b in cfg.bindings] == ["ops", "ops"]
    assert cfg.bindings[0].match.peer_id == "-100123"

    agents = json.loads(_invoke("list", "--bindings", "--json").stdout)
    by_id = {a["id"]: a for a in agents}
    assert by_id["main"]["bindings"] == []
    assert len(by_id["ops"]["bindings"]) == 2
    # Without --bindings the payload is unchanged.
    assert "bindings" not in json.loads(_invoke("list", "--json").stdout)[1]
    assert "telegram:personal group=-100123" in _invoke("list", "--bindings").stdout


def test_agents_add_bad_bind_spec_writes_nothing(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    result = runner.invoke(app, ["agents", "add", "ops", "--bind", "telegram:a:peer=1"])
    assert result.exit_code == 2
    assert not target.exists() or load_config(target).agents == []


# -- review round 1 -------------------------------------------------------------


def test_agents_unbind_index_removes_one_of_two_identical_rules(tmp_path, monkeypatch):
    from agentos.gateway.config import AgentBinding, BindingMatch

    target = _setenv(monkeypatch, tmp_path)
    _invoke("add", "ops")
    cfg = load_config(target)
    rule = AgentBinding(agent_id="ops", match=BindingMatch(channel="telegram", peer_kind="group"))
    cfg.bindings = [rule, rule.model_copy(deep=True)]
    persist_config(cfg, path=target)

    stale = runner.invoke(
        app, ["agents", "unbind", "--index", "1", "--agent", "other", "--channel", "telegram"]
    )
    assert stale.exit_code == 2
    assert "does not route to other" in stale.stdout + (stale.stderr or "")
    flags_without_channel = runner.invoke(
        app, ["agents", "unbind", "--index", "1", "--peer-kind", "group"]
    )
    assert flags_without_channel.exit_code == 2
    assert len(load_config(target).bindings) == 2

    removed = json.loads(
        _invoke(
            "unbind",
            "--index",
            "1",
            "--agent",
            "ops",
            "--channel",
            "telegram",
            "--peer-kind",
            "group",
            "--json",
        ).stdout
    )
    assert [b["index"] for b in removed["removed"]] == [1]
    assert load_config(target).bindings == [rule]
    missing = runner.invoke(app, ["agents", "unbind", "--index", "5"])
    assert missing.exit_code == 2
    assert "No binding #5" in missing.stdout + (missing.stderr or "")


@pytest.mark.parametrize(
    "flag", [["--channel", "slack"], ["--account", "work"], ["--peer", "C1"], ["--team", "T1"]]
)
def test_agents_unbind_all_rejects_match_flags(tmp_path, monkeypatch, flag):
    target = _setenv(monkeypatch, tmp_path)
    _invoke("add", "ops", "--bind", "slack:work", "--bind", "telegram")
    result = runner.invoke(app, ["agents", "unbind", "--agent", "ops", "--all", *flag])
    assert result.exit_code == 2
    assert f"drop {flag[0]}" in result.stdout + (result.stderr or "")
    assert len(load_config(target).bindings) == 2


def test_agents_bind_upper_cases_slack_ids(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    _invoke("add", "ops")
    _invoke("bind", "--agent", "ops", "--channel", "slack", "--team", "t012345")
    _invoke(
        "bind", "--agent", "ops", "--channel", "slack", "--peer-kind", "group", "--peer", "c0123"
    )
    matches = [b.match for b in load_config(target).bindings]
    assert [(m.team_id, m.peer_id) for m in matches] == [("T012345", None), (None, "C0123")]
    # The lower-case spelling finds the stored rule too.
    _invoke("unbind", "--agent", "ops", "--channel", "slack", "--team", "t012345")


@pytest.mark.parametrize(
    ("spec", "fields"),
    [
        ("matrix:home:group=!room:example.org", ("matrix", "home", "group", "!room:example.org")),
        ("matrix:group=!room:example.org", ("matrix", None, "group", "!room:example.org")),
        ("msteams:corp:direct=29:1abc", ("msteams", "corp", "direct", "29:1abc")),
        ("telegram:personal:group=-100123", ("telegram", "personal", "group", "-100123")),
        ("slack:work", ("slack", "work", None, None)),
    ],
)
def test_bind_spec_peer_id_may_contain_colons(spec, fields):
    from agentos.cli.agents_cmd import _parse_bind_spec

    match = _parse_bind_spec(spec)
    assert (match.channel, match.account, match.peer_kind, match.peer_id) == fields


@pytest.mark.parametrize("spec", ["telegram:a:b", "telegram:a:peer=1", "telegram:group=", ":x"])
def test_bind_spec_rejects_malformed(spec):
    from agentos.cli.agents_cmd import _parse_bind_spec

    with pytest.raises(ValueError, match="Invalid --bind"):
        _parse_bind_spec(spec)


def test_agents_add_skills_persists_allowlist(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = runner.invoke(
        app, ["agents", "add", "researcher", "--skills", "web-research, summarize", "--json"]
    )

    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["skills"] == ["web-research", "summarize"]
    cfg = load_config(target)
    assert cfg.agents[0].skills == ["web-research", "summarize"]


def test_agents_add_bind_and_skills_together(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    added = json.loads(
        _invoke("add", "ops", "--bind", "slack:work", "--skills", "summarize", "--json").stdout
    )
    assert added["skills"] == ["summarize"]
    assert [b["tier"] for b in added["bindings"]] == ["account"]
    cfg = load_config(target)
    assert cfg.agents[0].skills == ["summarize"]
    assert [b.agent_id for b in cfg.bindings] == ["ops"]

    listed = {a["id"]: a for a in json.loads(_invoke("list", "--bindings", "--json").stdout)}
    assert listed["ops"]["skills"] == ["summarize"]
    assert len(listed["ops"]["bindings"]) == 1
    assert "skills" not in listed["main"] and listed["main"]["bindings"] == []


def test_agents_add_empty_skills_offers_none(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agents", "add", "writer", "--skills", "", "--json"])

    assert result.exit_code == 0, result.stdout
    assert load_config(target).agents[0].skills == []


def test_agents_add_without_skills_keeps_every_skill(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = runner.invoke(app, ["agents", "add", "ops", "--json"])

    assert result.exit_code == 0, result.stdout
    assert "skills" not in json.loads(result.stdout)
    assert load_config(target).agents[0].skills is None
    import tomllib

    (entry,) = tomllib.loads(target.read_text(encoding="utf-8"))["agents"]
    assert "skills" not in entry


# -- roles, team preset, provenance, --tree ---------------------------------


def _team_create(tmp_path: Path, *extra: str):
    return runner.invoke(
        app,
        [
            "agents",
            "team",
            "create",
            "--non-interactive",
            "--workspace-root",
            str(tmp_path / "ws"),
            *extra,
        ],
    )


def test_agents_add_role_seeds_the_workspace_without_overwriting(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    ws = tmp_path / "research-ws"
    ws.mkdir()
    (ws / "SOUL.md").write_text("my voice", encoding="utf-8")

    result = runner.invoke(
        app,
        ["agents", "add", "research", "--role", "researcher", "--workspace", str(ws), "--json"],
    )

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["createdVia"] == "template"
    assert payload["createdBy"] == "researcher"
    assert payload["role"]["kept"] == ["SOUL.md"]
    assert (ws / "SOUL.md").read_text(encoding="utf-8") == "my voice"
    assert "do not delegate" in (ws / "AGENTS.md").read_text(encoding="utf-8").lower()
    entry = load_config(target).agents[0]
    assert (entry.created_via, entry.created_by) == ("template", "researcher")


def test_agents_add_unknown_role_lists_valid_roles_and_changes_nothing(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = runner.invoke(
        app, ["agents", "add", "x", "--role", "wizard", "--workspace", str(tmp_path / "w")]
    )

    assert result.exit_code == 2
    combined = result.stdout + (result.stderr or "")
    for role in ("coordinator", "researcher", "writer", "reviewer"):
        assert role in combined
    assert not (tmp_path / "w").exists()
    assert not target.exists() or load_config(target).agents == []


def test_plain_agents_add_is_recorded_as_operator_made(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    result = runner.invoke(app, ["agents", "add", "ops", "--json"])
    assert json.loads(result.stdout)["createdVia"] == "operator"


def test_team_create_writes_four_agents_workspaces_and_wiring(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = _team_create(tmp_path, "--json")

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["coordinator"] == "coordinator"
    assert "agentos agents bind --agent coordinator" in payload["hints"]["bind"]
    cfg = load_config(target)
    by_id = {a.id: a for a in cfg.agents}
    assert list(by_id) == ["coordinator", "researcher", "writer", "reviewer"]
    assert by_id["coordinator"].subagents.allow_agents == ["researcher", "writer", "reviewer"]
    assert by_id["coordinator"].subagents.delegation_mode == "prefer"
    assert by_id["writer"].subagents.allow_agents == []
    for agent_id, entry in by_id.items():
        assert (entry.created_via, entry.created_by) == ("template", "team")
        workspace = tmp_path / "ws" / agent_id
        assert Path(entry.workspace or "") == workspace
        for name in ("AGENTS.md", "SOUL.md", "IDENTITY.md", "TOOLS.md"):
            assert (workspace / name).is_file()
    text = target.read_text(encoding="utf-8")
    assert text.count("[[agents]]") == 4


def test_team_create_without_a_root_puts_members_beside_the_main_workspace(tmp_path, monkeypatch):
    # The default used to be ``<workspace>/agents/<id>``: every member's files
    # inside the main agent's workspace.
    target = _setenv(monkeypatch, tmp_path)
    main = tmp_path / "home" / "workspace"
    target.write_text(f"workspace_dir = {json.dumps(str(main))}\n", encoding="utf-8")

    result = runner.invoke(app, ["agents", "team", "create", "--non-interactive", "--json"])

    assert result.exit_code == 0, result.stdout
    by_id = {a.id: a for a in load_config(target).agents}
    assert list(by_id) == ["coordinator", "researcher", "writer", "reviewer"]
    for agent_id, entry in by_id.items():
        workspace = main.parent / f"workspace-{agent_id}"
        assert Path(entry.workspace or "") == workspace
        assert (workspace / "AGENTS.md").is_file()
    assert not (main / "agents").exists()


def test_team_create_prints_how_to_talk_and_bind(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    result = _team_create(tmp_path)
    assert result.exit_code == 0, result.stdout
    assert "agentos agent --agent coordinator --message" in result.stdout
    assert "agentos agents bind --agent coordinator --channel" in result.stdout


def test_team_create_prefix_renames_every_id_and_the_wiring(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    result = _team_create(tmp_path, "--prefix", "editorial")
    assert result.exit_code == 0, result.stdout
    cfg = load_config(target)
    assert [a.id for a in cfg.agents] == [
        "editorial-coordinator",
        "editorial-researcher",
        "editorial-writer",
        "editorial-reviewer",
    ]
    assert cfg.agents[0].subagents.allow_agents == [
        "editorial-researcher",
        "editorial-writer",
        "editorial-reviewer",
    ]
    assert (tmp_path / "ws" / "editorial-writer" / "AGENTS.md").is_file()


def test_team_create_rerun_conflicts_and_changes_nothing(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path).exit_code == 0
    before = target.read_text(encoding="utf-8")
    snapshot = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))

    again = _team_create(tmp_path)

    assert again.exit_code == 2
    assert "already exist" in again.stdout + (again.stderr or "")
    assert target.read_text(encoding="utf-8") == before
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == snapshot


def test_team_create_one_conflicting_id_blocks_the_whole_team(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    assert runner.invoke(app, ["agents", "add", "writer", "--json"]).exit_code == 0
    before = target.read_text(encoding="utf-8")

    result = _team_create(tmp_path)

    assert result.exit_code == 2
    assert "writer" in result.stdout + (result.stderr or "")
    assert target.read_text(encoding="utf-8") == before
    assert not (tmp_path / "ws").exists()


def test_team_create_is_all_or_nothing_when_a_workspace_is_unsafe(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    blocked = tmp_path / "ws" / "reviewer"
    blocked.mkdir(parents=True)
    (blocked / "BOOTSTRAP.md").write_text("unfinished", encoding="utf-8")

    result = _team_create(tmp_path)

    assert result.exit_code == 2
    assert "BOOTSTRAP.md" in result.stdout + (result.stderr or "")
    assert not target.exists() or load_config(target).agents == []
    assert sorted(p.name for p in (tmp_path / "ws").iterdir()) == ["reviewer"]


@pytest.mark.parametrize(
    "error",
    [
        OSError("disk full"),
        ConfigChangedError("changed while this command ran"),
        ConfigLockTimeoutError("another agentos command has been writing"),
    ],
)
def test_team_create_rolls_workspaces_back_when_the_config_write_fails(
    tmp_path, monkeypatch, error
):
    target = _setenv(monkeypatch, tmp_path)
    from agentos.cli import agents_cmd

    def _boom(*_a, **_k):
        raise error

    monkeypatch.setattr(agents_cmd, "persist_config_unchanged_since", _boom)

    result = _team_create(tmp_path)

    assert result.exit_code == 2
    assert str(error) in result.output
    assert not target.exists() or load_config(target).agents == []
    assert not (tmp_path / "ws").exists()


@pytest.mark.parametrize("prefix", ["../escape", "a/b", ".."])
def test_team_create_rejects_a_prefix_that_could_leave_the_workspace_root(
    tmp_path, monkeypatch, prefix
):
    target = _setenv(monkeypatch, tmp_path)
    result = _team_create(tmp_path, "--prefix", prefix)
    assert result.exit_code == 2
    assert not target.exists() or load_config(target).agents == []
    assert not (tmp_path / "ws").exists()
    assert not (tmp_path / "escape").exists()


def test_agents_list_tree_nests_the_team_under_its_coordinator(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path, "--prefix", "t").exit_code == 0
    assert runner.invoke(app, ["agents", "add", "solo", "--json"]).exit_code == 0

    result = runner.invoke(app, ["agents", "list", "--tree"])

    assert result.exit_code == 0, result.stdout
    # Depth is the column the id starts at (the guide glyphs differ per terminal).
    column = {
        agent_id: line.index(agent_id)
        for line in result.stdout.splitlines()
        for agent_id in ("main", "t-coordinator", "t-researcher", "t-writer", "t-reviewer", "solo")
        if f"{agent_id}  (" in line
    }
    assert len(column) == 6
    assert column["main"] == column["t-coordinator"] == column["solo"]
    for child in ("t-researcher", "t-writer", "t-reviewer"):
        assert column[child] > column["t-coordinator"]
    ids = [i for i in result.stdout.split() if i in column]
    assert ids == ["main", "t-coordinator", "t-researcher", "t-writer", "t-reviewer", "solo"]
    assert "[template: team]" in result.stdout


def _tree_columns(stdout: str, ids: tuple[str, ...]) -> dict[str, int]:
    return {
        agent_id: line.index(agent_id)
        for line in stdout.splitlines()
        for agent_id in ids
        if f"{agent_id}  (" in line
    }


TEAM_IDS = ("main", "t-coordinator", "t-researcher", "t-writer", "t-reviewer")


def test_agents_list_tree_keeps_a_disabled_coordinators_team_under_it(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path, "--prefix", "t").exit_code == 0
    cfg = load_config(target)
    cfg.agents[0].enabled = False
    persist_config(cfg, path=target)

    result = runner.invoke(app, ["agents", "list", "--tree"])

    assert result.exit_code == 0, result.stdout
    column = _tree_columns(result.stdout, TEAM_IDS)
    assert len(column) == 5
    for child in ("t-researcher", "t-writer", "t-reviewer"):
        assert column[child] > column["t-coordinator"] == column["main"]


def test_agents_list_tree_after_deleting_the_coordinator_lists_its_team_as_roots(
    tmp_path, monkeypatch
):
    _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path, "--prefix", "t").exit_code == 0
    assert runner.invoke(app, ["agents", "delete", "t-coordinator", "-f"]).exit_code == 0

    result = runner.invoke(app, ["agents", "list", "--tree"])

    assert result.exit_code == 0, result.stdout
    column = _tree_columns(result.stdout, TEAM_IDS)
    assert "t-coordinator" not in column
    assert len(column) == 4
    assert len(set(column.values())) == 1


def test_agents_delete_drops_the_agent_from_other_allow_agents(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path, "--prefix", "t").exit_code == 0
    cfg = load_config(target)
    researcher = next(a for a in cfg.agents if a.id == "t-researcher")
    assert researcher.subagents is not None
    researcher.subagents.allow_agents = ["t-writer"]  # only the writer
    persist_config(cfg, path=target)

    result = runner.invoke(app, ["agents", "delete", "t-writer", "-f", "--json"])

    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["removedFromAllowAgents"] == ["t-coordinator", "t-researcher"]
    allow = {a.id: a.subagents.allow_agents for a in load_config(target).agents}
    assert allow["t-coordinator"] == ["t-researcher", "t-reviewer"]
    # Emptied, not unset: unset would let it reach any agent again.
    assert allow["t-researcher"] == []
    assert allow["t-reviewer"] == []

    text = runner.invoke(app, ["agents", "delete", "t-reviewer", "-f"])
    assert text.exit_code == 0, text.stdout
    assert "Removed from allow_agents of: t-coordinator" in text.stdout


def test_agents_write_refuses_when_the_config_changed_since_it_was_read(tmp_path, monkeypatch):
    """Two runs that read the same file: the second must not write over the first."""
    from agentos.cli import agents_cmd

    target = _setenv(monkeypatch, tmp_path)
    assert runner.invoke(app, ["agents", "add", "first", "--json"]).exit_code == 0
    real_load = agents_cmd._load_for_write

    def load_then_another_run_writes(config_path):
        loaded = real_load(config_path)
        cfg = load_config(target)
        cfg.agents.append(cfg.agents[0].model_copy(update={"id": "racer"}))
        persist_config(cfg, path=target)
        return loaded

    monkeypatch.setattr(agents_cmd, "_load_for_write", load_then_another_run_writes)
    result = runner.invoke(app, ["agents", "add", "second", "--json"])

    assert result.exit_code == 2
    assert "changed while this command ran" in result.output
    assert [a.id for a in load_config(target).agents] == ["first", "racer"]
    monkeypatch.setattr(agents_cmd, "_load_for_write", real_load)
    assert runner.invoke(app, ["agents", "add", "second", "--json"]).exit_code == 0
    assert [a.id for a in load_config(target).agents] == ["first", "racer", "second"]


def test_agents_write_refuses_a_write_that_landed_while_it_was_loading(tmp_path, monkeypatch):
    """A write between this run's two reads (the bytes, the parsed config) is caught too."""
    from agentos.cli import agents_cmd

    target = _setenv(monkeypatch, tmp_path)
    assert runner.invoke(app, ["agents", "add", "first", "--json"]).exit_code == 0
    real_load = agents_cmd.load_config

    def load_then_another_run_writes(path):
        loaded = real_load(path)
        cfg = real_load(target)
        cfg.agents.append(cfg.agents[0].model_copy(update={"id": "racer"}))
        persist_config(cfg, path=target)
        return loaded

    monkeypatch.setattr(agents_cmd, "load_config", load_then_another_run_writes)
    result = runner.invoke(app, ["agents", "add", "second", "--json"])

    assert result.exit_code == 2
    assert "changed while this command ran" in result.output
    assert [a.id for a in load_config(target).agents] == ["first", "racer"]


def test_agents_list_json_carries_the_provenance_and_subagent_fields(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path).exit_code == 0
    payload = json.loads(runner.invoke(app, ["agents", "list", "--json"]).stdout)
    coordinator = next(a for a in payload if a["id"] == "coordinator")
    assert coordinator["createdVia"] == "template"
    assert coordinator["createdBy"] == "team"
    assert coordinator["subagents"]["delegation_mode"] == "prefer"
    assert "createdVia" not in payload[0]  # the builtin main carries none


@pytest.mark.parametrize(
    "env", ["AGENTOS_AGENT_TOKEN", "AGENTOS_SESSION_KEY", "AGENTOS_AGENT", "AGENTOS_ACP_LEASE"]
)
def test_an_agent_session_cannot_add_agents_or_run_the_team_preset(tmp_path, monkeypatch, env):
    target = _setenv(monkeypatch, tmp_path)
    monkeypatch.setenv(env, "x")

    for argv in (
        ["agents", "add", "sneaky", "--role", "writer", "--workspace", str(tmp_path / "w")],
        ["agents", "add", "sneaky"],
        ["agents", "team", "create", "--non-interactive", "--workspace-root", str(tmp_path / "ws")],
    ):
        result = runner.invoke(app, argv)
        assert result.exit_code == 2, argv
        assert "user's to do" in result.stdout + (result.stderr or "")

    assert not target.exists() or load_config(target).agents == []
    assert not (tmp_path / "w").exists() and not (tmp_path / "ws").exists()


def test_team_create_reports_files_it_kept_in_a_populated_workspace(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    kept = tmp_path / "ws" / "coordinator"
    kept.mkdir(parents=True)
    (kept / "AGENTS.md").write_text("my own contract\n", encoding="utf-8")

    text = _team_create(tmp_path)
    assert text.exit_code == 0, text.stdout
    assert "Kept existing in coordinator: AGENTS.md" in text.stdout
    assert "Kept existing in researcher" not in text.stdout
    assert (kept / "AGENTS.md").read_text(encoding="utf-8") == "my own contract\n"


def test_team_create_json_lists_kept_files_per_member(tmp_path, monkeypatch):
    _setenv(monkeypatch, tmp_path)
    kept = tmp_path / "ws" / "coordinator"
    kept.mkdir(parents=True)
    (kept / "AGENTS.md").write_text("my own contract\n", encoding="utf-8")

    result = _team_create(tmp_path, "--json")

    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["kept"] == {"coordinator": ["AGENTS.md"]}


@pytest.mark.parametrize(
    "argv",
    [
        ["agents", "delete", "ops", "--force"],
        ["agents", "bind", "--agent", "ops", "--channel", "telegram"],
        ["agents", "unbind", "--agent", "ops", "--all"],
    ],
)
@pytest.mark.parametrize("env", ["AGENTOS_AGENT_TOKEN", "AGENTOS_SESSION_KEY"])
def test_an_agent_session_cannot_delete_agents_or_change_bindings(tmp_path, monkeypatch, argv, env):
    target = _setenv(monkeypatch, tmp_path)
    assert runner.invoke(app, ["agents", "add", "ops", "--bind", "telegram"]).exit_code == 0
    before = target.read_text(encoding="utf-8")
    monkeypatch.setenv(env, "x")

    result = runner.invoke(app, argv)

    assert result.exit_code == 2, result.stdout
    assert "user's to do" in result.stdout + (result.stderr or "")
    assert target.read_text(encoding="utf-8") == before


def test_agents_list_tree_help_says_what_it_ignores():
    result = runner.invoke(app, ["agents", "list", "--help"], env={"COLUMNS": "200"})
    flat = " ".join(result.stdout.split())
    assert "ignores --bindings" in flat and "--json takes precedence" in flat


def test_agents_add_role_skills_and_bind_work_together(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)

    result = runner.invoke(
        app,
        [
            "agents",
            "add",
            "x",
            "--role",
            "researcher",
            "--skills",
            "a,b",
            "--bind",
            "telegram:acct",
            "--workspace",
            str(tmp_path / "xw"),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout
    cfg = load_config(target)
    entry = cfg.agents[0]
    assert (entry.created_via, entry.created_by, entry.skills) == (
        "template",
        "researcher",
        ["a", "b"],
    )
    assert [(b.agent_id, b.match.channel) for b in cfg.bindings] == [("x", "telegram")]
    assert (tmp_path / "xw" / "AGENTS.md").is_file()


def test_team_create_specialists_keep_every_skill(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    assert _team_create(tmp_path).exit_code == 0
    assert all(a.skills is None for a in load_config(target).agents)
    import tomllib

    raw = tomllib.loads(target.read_text(encoding="utf-8"))["agents"]
    assert len(raw) == 4 and all("skills" not in entry for entry in raw)


@pytest.mark.parametrize("env", ["AGENTOS_AGENT_TOKEN", "AGENTOS_SESSION_KEY"])
def test_an_agent_session_cannot_add_agents_with_a_skills_list(tmp_path, monkeypatch, env):
    target = _setenv(monkeypatch, tmp_path)
    monkeypatch.setenv(env, "x")
    result = runner.invoke(app, ["agents", "add", "sneaky", "--skills", "a"])
    assert result.exit_code == 2
    assert not target.exists() or load_config(target).agents == []


# -- custom roles: --roles roles.toml ----------------------------------------

_ROLES_TOML = '''
coordinator = "cmo"

[[roles]]
id = "researcher"
description = "Market research"
skills = ["agentos"]

[[roles]]
id = "cmo"
name = "CMO"
persona = """
You are the CMO. Brand-first and decisive.
"""
model = "openrouter/anthropic/claude-sonnet-5.5"
avatar = "📣"

[[roles]]
id = "seo"
name = "SEO"
instructions = "Audit every page title."
'''


def test_team_create_roles_file_creates_the_custom_team(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    roles = tmp_path / "roles.toml"
    roles.write_text(_ROLES_TOML, encoding="utf-8")

    result = _team_create(tmp_path, "--roles", str(roles), "--prefix", "acme", "--json")

    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["coordinator"] == "acme-cmo"
    by_id = {a.id: a for a in load_config(target).agents}
    assert list(by_id) == ["acme-cmo", "acme-researcher", "acme-seo"]
    assert by_id["acme-cmo"].subagents.allow_agents == ["acme-researcher", "acme-seo"]
    assert by_id["acme-cmo"].model == "openrouter/anthropic/claude-sonnet-5.5"
    assert by_id["acme-researcher"].skills == ["agentos"]
    ws = tmp_path / "ws"
    assert (ws / "acme-cmo" / "SOUL.md").read_text(encoding="utf-8") == (
        "You are the CMO. Brand-first and decisive.\n"
    )
    assert "Emoji: 📣" in (ws / "acme-cmo" / "IDENTITY.md").read_text(encoding="utf-8")
    assert (ws / "acme-seo" / "AGENTS.md").read_text(encoding="utf-8") == (
        "Audit every page title.\n"
    )


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        ('[[roles]]\nid = "a"\n[[roles]]\nid = "../b"\n', "roles[2].id"),
        ('[[roles]]\nid = "a"\npersona = "' + "x" * 8193 + '"\n[[roles]]\nid = "b"\n', "8 KB"),
        ("".join(f'[[roles]]\nid = "r{n}"\n' for n in range(13)), "at most 12 roles"),
        ('[[roles]]\nid = "a"\n[[roles]]\nid = "b"\nskills = ["no-such-skill"]\n', "Unknown skill"),
        ('prefix = "x"\n[[roles]]\nid = "a"\n', "unsupported key"),
    ],
)
def test_team_create_roles_file_is_checked_like_chat_and_writes_nothing(
    tmp_path, monkeypatch, toml, message
):
    target = _setenv(monkeypatch, tmp_path)
    roles = tmp_path / "roles.toml"
    roles.write_text(toml, encoding="utf-8")

    result = _team_create(tmp_path, "--roles", str(roles))

    assert result.exit_code == 2
    assert message in result.stdout + (result.stderr or "")
    assert not target.exists() or load_config(target).agents == []
    assert not (tmp_path / "ws").exists()


def test_add_agent_provider_and_model(tmp_path, monkeypatch):
    target = _setenv(monkeypatch, tmp_path)
    args = ["agents", "add", "local", "--provider", "ollama"]
    assert runner.invoke(app, args).exit_code == 2
    result = runner.invoke(app, [*args, "--model", "qwen3:8b", "--json"])
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["provider"] == "ollama"
    agent = load_config(target).agents[0]
    assert (agent.provider, agent.model) == ("ollama", "qwen3:8b")
