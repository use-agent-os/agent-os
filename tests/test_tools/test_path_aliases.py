from __future__ import annotations

from pathlib import Path, PureWindowsPath

from agentos.tools.path_aliases import names_real_workspace_dir, resolve_workspace_alias


def test_workspace_alias_accepts_windows_root_relative_path(tmp_path):
    resolved = resolve_workspace_alias(
        PureWindowsPath("/workspace/figure.pdf"),
        tmp_path,
    )

    assert resolved == (tmp_path / "figure.pdf").resolve(strict=False)


def test_alias_does_not_strip_nested_workspace_dir(tmp_path):
    # A real ``workspace/`` folder inside the configured root must stay
    # nested. The last-segment rewrite used to map this to ``root/data.txt``.
    root = tmp_path / "proj"
    nested = root / "workspace" / "data.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("nested")
    (root / "data.txt").write_text("wrong")

    got = resolve_workspace_alias(nested, root)
    assert got == nested.resolve()


def test_alias_keeps_nested_workspace_under_default_shaped_root(tmp_path):
    root = tmp_path / ".agentos" / "workspace"
    nested = root / "workspace" / "foo.txt"
    nested.parent.mkdir(parents=True)
    nested.write_text("keep")
    (root / "foo.txt").write_text("wrong")

    got = resolve_workspace_alias(nested, root)
    assert got == nested.resolve()


def test_alias_still_remaps_sandbox_workspace_prefix(tmp_path):
    got = resolve_workspace_alias(Path("/workspace/figure.pdf"), tmp_path)
    assert got == (tmp_path / "figure.pdf").resolve(strict=False)


def test_alias_still_remaps_hallucinated_default_home_when_root_is_custom(tmp_path):
    root = tmp_path / "custom"
    root.mkdir()
    hallucinated = Path("/tmp/fake-home/.agentos/workspace/abstract.tex")
    got = resolve_workspace_alias(hallucinated, root)
    assert got == (root / "abstract.tex").resolve(strict=False)


def _nested_agent_layout(tmp_path: Path) -> tuple[Path, Path]:
    """A parent workspace with a second agent's workspace nested inside it."""
    parent = tmp_path / "home" / ".agentos" / "workspace"
    agent = parent / "agents" / "coder"
    agent.mkdir(parents=True)
    return parent, agent


def test_alias_leaves_a_file_in_a_real_workspace_dir_outside_the_root(tmp_path):
    # The parent's ``projects/app.py`` used to be rewritten to the agent's own
    # ``projects/app.py``: a missing file, or worse, a different one.
    parent, agent = _nested_agent_layout(tmp_path)
    target = parent / "projects" / "app.py"
    target.parent.mkdir()
    target.write_text("real")
    (agent / "projects").mkdir()
    (agent / "projects" / "app.py").write_text("wrong")

    assert resolve_workspace_alias(target, agent) is None


def test_alias_leaves_the_real_workspace_dir_itself(tmp_path):
    # Listing the parent workspace must not come back as the agent's own.
    parent, agent = _nested_agent_layout(tmp_path)

    assert resolve_workspace_alias(parent, agent) is None


def test_alias_leaves_a_new_file_under_a_real_workspace_dir(tmp_path):
    # A write names a file that does not exist yet; the directory it claims
    # as its workspace does, and that is what decides.
    parent, agent = _nested_agent_layout(tmp_path)

    assert resolve_workspace_alias(parent / "new" / "deep" / "file.txt", agent) is None


def test_alias_leaves_a_real_workspace_dir_beside_the_root(tmp_path):
    root = tmp_path / "state" / "workspace-coder"
    root.mkdir(parents=True)
    other = tmp_path / "state" / "workspace"
    other.mkdir()

    assert resolve_workspace_alias(other / "notes.md", root) is None


def test_alias_probes_the_outermost_workspace_segment(tmp_path):
    # ``<real>/workspace/sub/workspace/x``: the inner ``workspace`` is missing,
    # but the path still starts in a real place.
    root = tmp_path / "custom"
    root.mkdir()
    real = tmp_path / "real" / "workspace"
    real.mkdir(parents=True)

    assert resolve_workspace_alias(real / "sub" / "workspace" / "x.txt", root) is None


def test_alias_still_remaps_when_workspace_is_a_file_not_a_dir(tmp_path):
    root = tmp_path / "custom"
    root.mkdir()
    (tmp_path / "workspace").write_text("not a directory")

    got = resolve_workspace_alias(tmp_path / "workspace" / "a.txt", root)
    assert got == (root / "a.txt").resolve(strict=False)


def test_names_real_workspace_dir(tmp_path):
    real = tmp_path / "workspace"
    real.mkdir()

    assert names_real_workspace_dir(real / "a" / "b.txt") is True
    assert names_real_workspace_dir(real) is True
    assert names_real_workspace_dir(tmp_path / "missing" / "workspace" / "a.txt") is False
    assert names_real_workspace_dir(tmp_path / "plain" / "a.txt") is False
    assert names_real_workspace_dir(Path("/workspace\x00/a.txt")) is False
