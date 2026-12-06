"""``agentos.session_messaging`` imports nothing else from ``agentos``.

The session tools import it while they are themselves being imported; were it
to import the tools back, whichever module came first would see the other half
built. So each module is imported alone in a fresh interpreter, and what it
pulled in is checked.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import agentos.session_messaging as package

MODULES = sorted(
    f"agentos.session_messaging.{path.stem}"
    for path in Path(package.__file__).parent.glob("*.py")
    if path.stem != "__init__"
)

_PROBE = """
import importlib, json, sys
importlib.import_module(sys.argv[1])
print(json.dumps(sorted(
    name for name in sys.modules
    if name.startswith("agentos.") and not name.startswith("agentos.session_messaging")
)))
"""


def test_the_package_has_modules_to_check() -> None:
    assert "agentos.session_messaging.policy" in MODULES
    assert "agentos.session_messaging.service" in MODULES


@pytest.mark.parametrize("module", MODULES)
def test_a_module_imports_alone_and_pulls_in_no_other_package(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, module],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "import_failed" not in result.stdout + result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def test_the_session_tools_load_whichever_side_is_imported_first() -> None:
    """Importing the rules first must still leave the session tools loadable."""
    probe = (
        "import agentos.session_messaging.policy\n"
        "import agentos.tools.builtin.sessions as s, agentos.tools.builtin.agents as a\n"
        "assert callable(s.sessions_send) and callable(a.subagents)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "import_failed" not in result.stdout + result.stderr
