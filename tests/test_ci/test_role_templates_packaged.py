"""The bundled role templates ship in the wheel and the sdist (package data, not code)."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from agentos.agents.roles import ROLE_FILE_NAMES, ROLE_NAMES

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = REPO_ROOT / "src" / "agentos" / "agents" / "role_templates"


def test_every_role_has_its_files_on_disk() -> None:
    for role in ROLE_NAMES:
        for name in (*ROLE_FILE_NAMES, "role.toml"):
            assert (TEMPLATES / role / name).is_file(), f"{role}/{name} missing"


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not on PATH")
def test_wheel_contains_every_role_file(tmp_path: Path) -> None:
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, f"uv build failed: {result.stderr}"
    wheels = list(tmp_path.glob("use_agent_os-*.whl"))
    assert len(wheels) == 1, f"Expected 1 wheel, got {wheels}"
    with zipfile.ZipFile(wheels[0]) as wheel:
        names = set(wheel.namelist())
    for role in ROLE_NAMES:
        for name in (*ROLE_FILE_NAMES, "role.toml"):
            assert f"agentos/agents/role_templates/{role}/{name}" in names


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not on PATH")
def test_sdist_contains_every_role_file(tmp_path: Path) -> None:
    result = subprocess.run(
        ["uv", "build", "--sdist", "--out-dir", str(tmp_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, f"uv build failed: {result.stderr}"
    sdists = list(tmp_path.glob("use_agent_os-*.tar.gz"))
    assert len(sdists) == 1, f"Expected 1 sdist, got {sdists}"
    with tarfile.open(sdists[0]) as sdist:
        # Each member sits under the ``<name>-<version>/`` root directory.
        names = {name.partition("/")[2] for name in sdist.getnames()}
    for role in ROLE_NAMES:
        for name in (*ROLE_FILE_NAMES, "role.toml"):
            assert f"src/agentos/agents/role_templates/{role}/{name}" in names
