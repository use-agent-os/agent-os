from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.learning.apply import ProposalApplier
from agentos.learning.store import LearningStore
from agentos.memory.curated import CuratedMemoryStore
from agentos.skills.loader import SkillLoader


@pytest.fixture
def env(tmp_path: Path):
    workspace = tmp_path / "workspace"
    skills = workspace / "skills"
    skills.mkdir(parents=True)
    bundled = tmp_path / "bundled"
    (bundled / "builtin-one").mkdir(parents=True)
    (bundled / "builtin-one" / "SKILL.md").write_text(
        "---\nname: builtin-one\ndescription: bundled\n---\n\nbody\n", encoding="utf-8"
    )
    loader = SkillLoader(
        bundled_dir=bundled,
        workspace_dir=skills,
        snapshot_path=tmp_path / "snapshot.json",
    )
    memory_dir = tmp_path / "mem"
    memory_dir.mkdir()

    def memory_store_for(_agent: str) -> CuratedMemoryStore:
        return CuratedMemoryStore(memory_dir=memory_dir)

    store = LearningStore(tmp_path / "learning")
    applier = ProposalApplier(store, memory_store_for=memory_store_for, loader=loader)
    return SimpleNamespace(
        tmp=tmp_path,
        skills=skills,
        loader=loader,
        store=store,
        applier=applier,
        memory_store_for=memory_store_for,
    )


def make_skill(root: Path, name: str, body: str = "do the thing") -> Path:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} skill\n---\n\n{body}\n", encoding="utf-8"
    )
    return d
