"""The black-box suite stays black-box and offline.

Every module under ``tests/blackbox`` may import only the standard library,
the wire-level client libraries, pytest and its own helpers: never
``agentos``, so a test can only see what a client sees. The network guard
the gateway runs under refuses a non-loopback connection and records it.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

from bb_gateway import NETGUARD_DIR

HERE = Path(__file__).resolve().parent
ALLOWED_THIRD_PARTY = frozenset({"websockets", "httpx", "jsonschema", "pytest"})


def _local_modules() -> frozenset[str]:
    return frozenset(path.stem for path in HERE.rglob("*.py"))


def import_violations(source: str, local: frozenset[str]) -> list[str]:
    """Imports in ``source`` outside the allowed set, as ``line: module``."""
    allowed = set(sys.stdlib_module_names) | ALLOWED_THIRD_PARTY | set(local) | {"__future__"}
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == "__import__")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
            )
        ):
            names = [node.args[0].value]
        found += [(node.lineno, name) for name in names if name.split(".")[0] not in allowed]
    return [f"{line}: {name}" for line, name in sorted(found)]


def test_the_checker_flags_internal_imports() -> None:
    source = (
        "import json\nimport agentos\nfrom agentos.gateway import protocol\n"
        "import importlib\nimportlib.import_module('agentos.cli')\nimport requests\n"
    )
    assert import_violations(source, frozenset()) == [
        "2: agentos",
        "3: agentos.gateway",
        "5: agentos.cli",
        "6: requests",
    ]


def test_no_blackbox_module_imports_agentos() -> None:
    local = _local_modules()
    assert "agentos" not in local
    problems = {
        str(path.relative_to(HERE)): bad
        for path in sorted(HERE.rglob("*.py"))
        if (bad := import_violations(path.read_text(encoding="utf-8"), local))
    }
    assert problems == {}


def test_net_guard_refuses_and_records_a_non_loopback_lookup(tmp_path: Path) -> None:
    log = tmp_path / "net.log"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(PYTHONPATH=str(NETGUARD_DIR), AGENTOS_BB_NETGUARD_LOG=str(log))
    probe = (
        "import socket\n"
        "socket.getaddrinfo('127.0.0.1', 80)\n"
        "socket.getaddrinfo('localhost', 80)\n"
        "attempts = [\n"
        "    lambda: socket.getaddrinfo('example.invalid', 80),\n"
        "    lambda: socket.socket().connect(('203.0.113.7', 80)),\n"
        "]\n"
        "for attempt in attempts:\n"
        "    try:\n"
        "        attempt()\n"
        "    except OSError as exc:\n"
        "        assert 'black-box net guard' in str(exc), exc\n"
        "    else:\n"
        "        raise SystemExit('the guard let a connection through')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert [line.split(" at ")[0] for line in lines] == [
        "getaddrinfo 'example.invalid'",
        "connect ('203.0.113.7', 80)",
    ]
