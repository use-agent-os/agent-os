"""CLI tests for `agentos agents`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentos.cli.main import app
from agentos.onboarding.config_store import load_config, persist_config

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
