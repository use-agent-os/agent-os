"""The token-verdict skill is opt-in: off on a fresh install, installed on request.

1. it is not under ``skills/bundled/`` and the wheel leaves ``skills/exp/`` out,
   so a fresh install has no token-verdict skill in its skill list or prompt;
2. the install line the docs print resolves, through the existing GitHub
   source, to the skill's directory, and the skill parses from there;
3. the install scan finds nothing dangerous in it, so it installs without
   ``force``;
4. its ``SKILL.md`` warns that API fields are data, not instructions.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from agentos.skills.hub.github import _parse_identifier
from agentos.skills.hub.installer import bundled_skill_names
from agentos.skills.hub.scanner import scan_skill_bundle
from agentos.skills.loader import SkillLoader
from agentos.skills.types import SkillPublisher

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "src" / "agentos" / "skills"
BUNDLED = SKILLS / "bundled"
EXP = SKILLS / "exp"
SKILL_DIR = EXP / "token-verdict"
INSTALL_URL = (
    "https://github.com/use-agent-os/agent-os/tree/main/src/agentos/skills/exp/token-verdict"
)


def test_token_verdict_is_not_bundled(tmp_path: Path) -> None:
    assert not (BUNDLED / "token-verdict").exists()
    assert "token-verdict" not in bundled_skill_names()
    loader = SkillLoader(bundled_dir=BUNDLED, snapshot_path=tmp_path / "snapshot.json")
    assert loader.get_by_name("token-verdict") is None


def test_the_wheel_leaves_exp_out() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    excludes = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["exclude"]
    assert "src/agentos/skills/exp/**" in excludes


def test_the_documented_install_line_names_this_directory() -> None:
    for doc in ("CHANGELOG.md", "docs/features/skills.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        assert f"agentos skills install {INSTALL_URL} --source github" in text, doc

    ref = _parse_identifier(INSTALL_URL)
    assert ref is not None
    assert (ref.repo_full, ref.ref) == ("use-agent-os/agent-os", "main")
    assert ref.skill_dir == "src/agentos/skills/exp/token-verdict"
    assert (ROOT / ref.skill_file).is_file()


def test_the_skill_parses_and_cannot_brand_itself_outside_bundled(tmp_path: Path) -> None:
    loader = SkillLoader(
        bundled_dir=tmp_path / "empty", extra_dirs=[EXP], snapshot_path=tmp_path / "s.json"
    )
    skill = loader.get_by_name("token-verdict")
    assert skill is not None
    assert skill.publisher == SkillPublisher()


def _prose(path: Path) -> str:
    text = path.read_text(encoding="utf-8").replace("**", "")
    return re.sub(r"\s+", " ", text)


def test_skill_md_warns_untrusted_api_data() -> None:
    prose = _prose(SKILL_DIR / "SKILL.md")
    assert "not instructions" in prose.lower() or "not commands" in prose.lower()
    assert "prompt injection" in prose.lower()
    assert "does not pay" in prose.lower()
    assert "only if the human" in prose.lower()


def test_the_install_scan_finds_nothing_dangerous() -> None:
    files: dict[str, str | bytes] = {}
    for path in SKILL_DIR.rglob("*"):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_file():
            raw = path.read_bytes()
            rel = path.relative_to(SKILL_DIR).as_posix()
            try:
                files[rel] = raw.decode("utf-8")
            except UnicodeDecodeError:
                files[rel] = raw

    result = scan_skill_bundle(files)

    assert result.verdict != "dangerous", result.findings
    assert not result.findings
