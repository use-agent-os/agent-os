from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from agentos.cli import learning_cmd
from agentos.cli.skills_cmd import skills_app
from agentos.learning import store as store_mod
from agentos.learning.store import Proposal

from .conftest import make_skill

runner = CliRunner()


@pytest.fixture
def cli(env, monkeypatch):
    config = type(
        "Cfg",
        (),
        {
            "memory": type(
                "M",
                (),
                {
                    "source": "state",
                    "curated_memory_char_limit": 4000,
                    "curated_user_char_limit": 2000,
                },
            )(),
            "state_dir": str(env.tmp / "state"),
            "learning": type("L", (), {"curator": type("C", (), {"stale_days": 30})()})(),
        },
    )()
    monkeypatch.setattr("agentos.cli.skills_cmd._offline_loader", lambda: (env.loader, config))
    monkeypatch.setattr(store_mod, "learning_dir", lambda: env.tmp / "learning")
    monkeypatch.setattr("agentos.learning.curator.learning_dir", lambda: env.tmp / "learning")
    monkeypatch.setattr("agentos.learning.curator.archive_dir", lambda: env.tmp / "archive")
    # The CLI builds its own applier; route memory to the fixture's directory.
    monkeypatch.setattr(
        "agentos.agents.scope.resolve_agent_memory_source_dir",
        lambda *a, **k: env.tmp / "mem",
    )
    return env


def _propose(env, **payload):
    p = Proposal(
        kind="skill_create",
        payload={"name": "cli-skill", "description": "d", "content": "body", "triggers": []}
        | payload,
        reason="r",
    )
    env.store.save(p)
    return p


def test_list_apply_undo_roundtrip(cli):
    p = _propose(cli)
    out = runner.invoke(skills_app, ["learned"])
    assert out.exit_code == 0 and p.id in out.output

    out = runner.invoke(skills_app, ["learned", "apply", p.id[:6]])
    assert out.exit_code == 0, out.output
    assert cli.loader.get_by_name("cli-skill") is not None

    out = runner.invoke(skills_app, ["learned", "--status", "applied", "--json"])
    assert [r["id"] for r in json.loads(out.output)] == [p.id]

    out = runner.invoke(skills_app, ["learned", "undo", p.id])
    assert out.exit_code == 0, out.output
    assert cli.loader.get_by_name("cli-skill") is None


def test_reject_and_unknown_id(cli):
    p = _propose(cli)
    assert runner.invoke(skills_app, ["learned", "reject", p.id]).exit_code == 0
    assert runner.invoke(skills_app, ["learned", "apply", p.id]).exit_code == 1
    assert runner.invoke(skills_app, ["learned", "show", "zzzz"]).exit_code == 1


def test_memory_proposal_applies_through_cli(cli):
    p = Proposal(kind="memory_add", payload={"target": "user", "content": "Likes CLI"}, reason="r")
    cli.store.save(p)
    out = runner.invoke(skills_app, ["learned", "apply", p.id])
    assert out.exit_code == 0, out.output
    store = cli.memory_store_for("main")
    store.load_from_disk()
    assert store.entries_for("user") == ["Likes CLI"]


def test_curator_commands(cli, monkeypatch):
    make_skill(cli.skills, "stale-one")
    out = runner.invoke(skills_app, ["stale", "--json"])
    assert out.exit_code == 0 and json.loads(out.output) == []
    assert runner.invoke(skills_app, ["archive", "stale-one"]).exit_code == 1  # not stale
    assert runner.invoke(skills_app, ["archive", "stale-one", "--force"]).exit_code == 0
    assert cli.loader.get_by_name("stale-one") is None
    assert runner.invoke(skills_app, ["restore", "stale-one"]).exit_code == 0
    assert cli.loader.get_by_name("stale-one") is not None
    assert runner.invoke(skills_app, ["pin", "stale-one"]).exit_code == 0
    assert runner.invoke(skills_app, ["archive", "stale-one", "--force"]).exit_code == 1
    assert runner.invoke(skills_app, ["pin", "stale-one", "--unpin"]).exit_code == 0
    assert runner.invoke(skills_app, ["pin", "no-such-skill"]).exit_code == 1


def test_module_registers_commands():
    names = {c.name or c.callback.__name__ for c in skills_app.registered_commands}
    assert {"stale", "archive", "restore", "pin"} <= names
    assert learning_cmd.learned_app is not None
