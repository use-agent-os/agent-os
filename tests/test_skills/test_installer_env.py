"""A package manager that installs what a skill needs sees no key of AgentOS itself.

A package brings scripts of its own, so it is held to what ``exec_command`` gets.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from agentos.skills.hub import deps
from agentos.skills.install_kinds import installer_env
from agentos.tools.builtin import skill_tools

_SHOW = [sys.executable, "-c", "import os; print(*(k for k, v in os.environ.items() if v))"]


@pytest.mark.parametrize("installer", [skill_tools._run_install_argv, deps._run])
async def test_the_gateways_own_keys_stay_out(
    installer: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTOS_GATEWAY_TOKEN", "not-a-real-token")
    monkeypatch.setenv("GMGN_PRIVATE_KEY", "not-a-real-key")
    path = f"/an/owner/s/bin{os.pathsep}{Path(sys.executable).parent}"
    monkeypatch.setenv("PATH", path)
    assert callable(installer)
    code, seen, *_ = await installer(_SHOW)
    assert code == 0
    names = set(seen.split())
    assert not names & {"AGENTOS_GATEWAY_TOKEN", "GMGN_PRIVATE_KEY"}
    # By this the owner's own package managers are found.
    assert installer_env()["PATH"] == path
