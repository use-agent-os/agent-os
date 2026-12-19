"""``agentos skills learned preferences``: consent, review, revoke and clear."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentos.cli import learning_cmd
from agentos.cli.skills_cmd import skills_app
from agentos.learning import preferences as prefs_mod
from agentos.learning.preferences import PreferenceLearner

runner = CliRunner()


def _run(*args: str, input: str | None = None):
    return runner.invoke(skills_app, ["learned", "preferences", *args], input=input)


@pytest.fixture
def learner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PreferenceLearner:
    monkeypatch.setattr(prefs_mod, "learning_dir", lambda: tmp_path / "learning")
    monkeypatch.delenv("AGENTOS_SESSION_KEY", raising=False)
    return PreferenceLearner()


@pytest.fixture
def at_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(learning_cmd, "_owner_at_terminal", lambda: None)


def _suggest(learner: PreferenceLearner, text: str = "keep it short") -> str:
    for sid in ("s1", "s2", "s3"):
        learner.observe(agent_id="main", session_id=sid, text=text)
    (item,) = learner.items()
    return item.id


def test_status_is_off_by_default(learner):
    out = _run("--json")
    assert out.exit_code == 0, out.output
    status = json.loads(out.output)
    assert isinstance(status.pop("revision"), str)
    assert status == {
        "enabled": False,
        "activatedAt": "",
        "items": [],
        "suppressed": {},
    }
    assert "off" in _run().output


def test_enable_refuses_without_an_interactive_terminal(learner):
    out = _run("enable", "--yes")
    assert out.exit_code == 1
    assert "interactive terminal" in out.output
    assert learner.is_enabled() is False


def test_enable_refuses_from_inside_an_agent_turn(learner, monkeypatch):
    monkeypatch.setenv("AGENTOS_SESSION_KEY", "agent:main:main")
    for args in (("enable", "--yes"), ("clear", "--yes")):
        out = _run(*args)
        assert out.exit_code == 1 and "inside an agent turn" in out.output
    assert learner.is_enabled() is False


def test_enable_needs_an_explicit_yes(learner, at_terminal):
    out = _run("enable", input="n\n")
    assert out.exit_code == 1 and learner.is_enabled() is False
    out = _run("enable", input="y\n")
    assert out.exit_code == 0, out.output
    assert learner.is_enabled() is True


def test_review_edit_accept_revoke_flow(learner, at_terminal):
    assert _run("enable", "--yes").exit_code == 0
    item_id = _suggest(learner)

    listed = json.loads(_run("--json").output)
    assert [(i["id"], i["status"], i["count"]) for i in listed["items"]] == [
        (item_id, "pending", 3)
    ]
    shown = _run("show", item_id[:4])
    assert shown.exit_code == 0 and "concise, bullets" in shown.output

    out = _run("edit", item_id, "--variant", "anything goes")
    assert out.exit_code == 1 and "variant must be one of" in out.output
    out = _run("edit", item_id, "--variant", "bullets", "--json")
    assert json.loads(out.output)["variant"] == "bullets"

    out = _run("accept", item_id, "--yes", "--json")
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["status"] == "accepted"
    assert "bullet points" in (learner.context_block("main") or "")

    out = _run("revoke", item_id, "--json")
    assert json.loads(out.output)["status"] == "revoked"
    assert learner.context_block("main") is None
    assert json.loads(_run("--json").output)["suppressed"] == {"main": ["reporting.style"]}


def test_accept_refuses_without_a_terminal_or_while_off(learner, at_terminal, monkeypatch):
    learner.enable()
    item_id = _suggest(learner)
    monkeypatch.setattr(learning_cmd, "_owner_at_terminal", lambda: "no terminal")
    out = _run("accept", item_id, "--yes")
    assert out.exit_code == 1 and learner.context_block("main") is None
    monkeypatch.setattr(learning_cmd, "_owner_at_terminal", lambda: None)
    learner.disable()
    learner.enable()
    item_id = _suggest(learner)
    assert _run("disable").exit_code == 0
    assert _run("accept", item_id, "--yes").exit_code == 1


def test_accept_refuses_a_suggestion_that_changed_while_confirming(
    learner, at_terminal, monkeypatch
):
    # Review (#4470): accept confirmed the shown text, then accepted whatever
    # was there by then.
    learner.enable()
    item_id = _suggest(learner)

    def edit_meanwhile(prompt: str, default: bool = False) -> bool:
        learner.edit(item_id, "bullets")
        return True

    monkeypatch.setattr(learning_cmd.typer, "confirm", edit_meanwhile)
    out = _run("accept", item_id)
    assert out.exit_code == 1
    assert "changed since" in " ".join(out.output.split())
    (item,) = learner.items()
    assert (item.status, item.variant) == ("pending", "bullets")
    assert learner.context_block("main") is None
    # Confirming what is there now accepts it.
    monkeypatch.setattr(learning_cmd.typer, "confirm", lambda prompt, default=False: True)
    out = _run("accept", item_id, "--json")
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["variant"] == "bullets"


def test_reenable_refuses_when_the_listed_preferences_changed(learner, at_terminal, monkeypatch):
    learner.enable()
    item_id = _suggest(learner)
    learner.accept(item_id)
    learner.disable()

    def revoke_meanwhile(prompt: str, default: bool = False) -> bool:
        learner.revoke(item_id)
        return True

    monkeypatch.setattr(learning_cmd.typer, "confirm", revoke_meanwhile)
    out = _run("enable")
    assert out.exit_code == 1 and "changed since" in " ".join(out.output.split())
    assert learner.is_enabled() is False


def test_dismiss_then_unknown_ids(learner, at_terminal):
    learner.enable()
    item_id = _suggest(learner)
    out = _run("dismiss", item_id)
    assert out.exit_code == 0 and "dismissed" in out.output
    assert _run("accept", item_id, "--yes").exit_code == 1
    assert _run("show", "ffff").exit_code == 1


def test_disable_keeps_decisions_and_clear_removes_everything(learner, at_terminal):
    learner.enable()
    learner.accept(_suggest(learner))
    out = _run("disable", "--json")
    assert json.loads(out.output) == {"enabled": False}
    assert learner.context_block("main") is None
    assert [i.status for i in learner.items()] == ["accepted"]

    assert _run("clear", input="n\n").exit_code == 1
    assert learner.path.exists()
    out = _run("clear", "--yes", "--json")
    assert json.loads(out.output) == {"cleared": True, "enabled": False}
    assert not learner.path.exists()


def test_reenable_lists_the_accepted_preferences_that_apply_again(learner, at_terminal):
    learner.enable()
    item_id = _suggest(learner)
    learner.accept(item_id)
    learner.disable()
    out = _run("enable", input="n\n")
    assert out.exit_code == 1 and not learner.is_enabled()
    flat = " ".join(out.output.split())
    assert "apply again" in flat and item_id in flat
    assert learner.items()[0].instruction in flat
    # A first activation has nothing to list.
    learner.clear()
    out = _run("enable", "--yes")
    assert out.exit_code == 0 and "apply again" not in out.output


def test_edit_refuses_from_inside_an_agent_turn(learner, at_terminal, monkeypatch):
    learner.enable()
    item_id = _suggest(learner)
    monkeypatch.setenv("AGENTOS_SESSION_KEY", "agent:main:main")
    out = _run("edit", item_id, "--variant", "bullets", "--json")
    assert out.exit_code == 1 and "inside an agent turn" in out.output
    assert learner.items()[0].variant == "concise"


def test_clear_keeps_only_the_empty_lock_file(learner):
    learner.enable()
    _suggest(learner)
    learner.clear()
    left = sorted(p.name for p in learner.root.iterdir())
    assert left in ([], ["preferences.json.lock"])
    for p in learner.root.iterdir():
        assert p.stat().st_size == 0


FLOW = "Delegate the coding to a subagent, then review it and give feedback"


def _suggest_workflow(learner: PreferenceLearner) -> str:
    learner.enable()
    for sid in ("s1", "s2", "s3"):
        learner.observe(agent_id="main", session_id=sid, text=FLOW)
    (item,) = learner.items()
    return item.id


def test_workflow_is_listed_and_shown_with_its_steps(learner):
    item_id = _suggest_workflow(learner)
    listed = _run()
    assert listed.exit_code == 0 and "workflow" in listed.output
    shown = _run("show", item_id)
    flat = " ".join(shown.output.split())
    assert "delegate:code > review:result > feedback:result" in flat
    assert "ordered, confirm, suggest" in flat


def test_export_writes_only_the_draft_file(learner, tmp_path):
    item_id = _suggest_workflow(learner)
    target = tmp_path / "out" / "draft.md"
    target.parent.mkdir()
    out = _run("export", item_id, "--output", str(target), "--json")
    assert out.exit_code == 0, out.output
    assert json.loads(out.output) == {"id": item_id, "path": str(target)}
    text = target.read_text(encoding="utf-8")
    assert "disable-model-invocation: true" in text and "1. Delegate" in text
    # Never overwrites, never a SKILL.md, stdout by default.
    assert _run("export", item_id, "--output", str(target)).exit_code == 1
    skills = tmp_path / "skills" / "x" / "SKILL.md"
    skills.parent.mkdir(parents=True)
    out = _run("export", item_id, "--output", str(skills))
    assert out.exit_code == 1 and not skills.exists()
    out = _run("export", item_id)
    assert out.exit_code == 0 and out.output.startswith("---\nname: learned-")
    assert [i.status for i in learner.items()] == ["pending"]


def test_export_refuses_an_item_without_a_draft(learner):
    learner.enable()
    item_id = _suggest(learner)
    out = _run("export", item_id)
    assert out.exit_code == 1 and "no skill draft" in out.output


# -- --portable: accepted workflows only, generic frontmatter -----------------


def _files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_portable_export_refuses_a_workflow_not_yet_accepted(learner, tmp_path):
    item_id = _suggest_workflow(learner)
    target = tmp_path / "portable.md"
    for args in (("--output", str(target)), ()):
        out = _run("export", item_id, "--portable", *args)
        assert out.exit_code == 1 and "accepted" in out.output
        assert "---" not in out.stdout
    assert not target.exists()
    # The default draft is still exported for review, unchanged.
    out = _run("export", item_id)
    assert out.exit_code == 0 and out.stdout == learner.resolve(item_id).draft


def test_portable_export_refuses_an_accepted_preference_without_a_workflow(learner):
    learner.enable()
    item_id = _suggest(learner)
    learner.accept(item_id)
    out = _run("export", item_id, "--portable")
    assert out.exit_code == 1 and "no skill draft" in out.output


def test_portable_export_writes_generic_skill_with_a_warning(learner, tmp_path):
    item_id = _suggest_workflow(learner)
    item = learner.accept(item_id)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "learned.md"
    before = _files(tmp_path / "learning")
    out = _run("export", item_id, "--portable", "--output", str(target), "--json")
    assert out.exit_code == 0, out.output
    body = json.loads(out.stdout)
    assert body["id"] == item_id and body["path"] == str(target)
    assert body["portable"] is True and "automatically" in body["warning"]
    text = target.read_text(encoding="utf-8")
    assert text == item.portable
    assert text.startswith("---\nname: learned-delegate-code-review-result-feedback-result\n")
    assert "disable-model-invocation" not in text
    # Never overwrites, never writes a SKILL.md, installs nothing anywhere.
    out = _run("export", item_id, "--portable", "--output", str(target))
    assert out.exit_code == 1 and "never overwrites" in out.output
    assert target.read_text(encoding="utf-8") == text
    skill_md = out_dir / "SKILL.md"
    assert _run("export", item_id, "--portable", "-o", str(skill_md)).exit_code == 1
    assert not skill_md.exists()
    assert _files(out_dir) == ["learned.md"]
    assert _files(tmp_path / "learning") == before
    assert [i.status for i in learner.items()] == ["accepted"]


def test_portable_export_to_stdout_keeps_the_warning_off_stdout(learner):
    item_id = _suggest_workflow(learner)
    item = learner.accept(item_id)
    out = _run("export", item_id, "--portable")
    assert out.exit_code == 0, out.output
    assert out.stdout == item.portable
    warning = " ".join(out.stderr.split())
    assert "may let an agent invoke it automatically" in warning
    shown = _run("export", item_id, "--portable", "--json")
    body = json.loads(shown.stdout)
    assert body == {
        "id": item_id,
        "portable": True,
        "skill": item.portable,
        "warning": body["warning"],
    }
