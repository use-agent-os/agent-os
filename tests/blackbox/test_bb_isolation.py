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


_IMPORTERS = frozenset({"__import__", "import_module", "importorskip"})


def _importer_name(func: ast.expr, aliases: set[str]) -> str | None:
    if isinstance(func, ast.Name) and (func.id in _IMPORTERS or func.id in aliases):
        return func.id
    if isinstance(func, ast.Attribute) and func.attr in _IMPORTERS:
        return func.attr
    return None


def import_violations(source: str, local: frozenset[str]) -> list[str]:
    """Imports in ``source`` outside the allowed set, as ``line: module``.

    A call to ``__import__``, ``import_module`` (under any alias) or
    ``pytest.importorskip`` must name its module as a string literal, so the
    check can see it. Code in ``exec`` strings or ``python -c`` arguments is
    not parsed.
    """
    allowed = set(sys.stdlib_module_names) | ALLOWED_THIRD_PARTY | set(local) | {"__future__"}
    tree = ast.parse(source)
    aliases = {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "importlib"
        for alias in node.names
        if alias.name == "import_module" and alias.asname
    }
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        elif isinstance(node, ast.Call) and _importer_name(node.func, aliases):
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names = [first.value]
            else:
                found.append((line, f"<dynamic {_importer_name(node.func, aliases)}>"))
        found += [(line, name) for name in names if name.split(".")[0] not in allowed]
    return [f"{line}: {name}" for line, name in sorted(found)]


def test_the_checker_flags_internal_imports() -> None:
    source = (
        "import json\nimport agentos\nfrom agentos.gateway import protocol\n"
        "import importlib\nimportlib.import_module('agentos.cli')\nimport requests\n"
        "from importlib import import_module as im\nim('agentos.x')\n"
        "name = 'agentos'\nimportlib.import_module(name)\n"
        "import pytest\npytest.importorskip('agentos')\n__import__(name)\n"
        "pytest.importorskip('websockets')\n"
    )
    assert import_violations(source, frozenset()) == [
        "2: agentos",
        "3: agentos.gateway",
        "5: agentos.cli",
        "6: requests",
        "8: agentos.x",
        "10: <dynamic import_module>",
        "12: agentos",
        "13: <dynamic __import__>",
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


def _guarded_env(log: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(PYTHONPATH=str(NETGUARD_DIR), AGENTOS_BB_NETGUARD_LOG=str(log), **extra)
    return env


def test_net_guard_refuses_and_records_a_non_loopback_attempt(tmp_path: Path) -> None:
    log = tmp_path / "net.log"
    probe = (
        "import os, socket\n"
        "socket.getaddrinfo('127.0.0.1', 80)\n"
        "socket.getaddrinfo('localhost', 80)\n"
        "attempts = [\n"
        "    lambda: socket.getaddrinfo('example.invalid', 80),\n"
        "    lambda: socket.socket().connect(('203.0.113.7', 80)),\n"
        "    lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b'x', ('203.0.113.8', 53)),\n"
        "]\n"
        "for attempt in attempts:\n"
        "    try:\n"
        "        attempt()\n"
        "    except OSError as exc:\n"
        "        assert 'black-box net guard' in str(exc), exc\n"
        "    else:\n"
        "        raise SystemExit('the guard let a connection through')\n"
        "print(os.getpid())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        env=_guarded_env(log),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    pid = result.stdout.split()[-1]
    lines = log.read_text(encoding="utf-8").splitlines()
    assert [line.split(" at ")[0] for line in lines] == [
        f"armed pid={pid}",
        f"blocked pid={pid} getaddrinfo 'example.invalid'",
        f"blocked pid={pid} connect ('203.0.113.7', 80)",
        f"blocked pid={pid} sendto ('203.0.113.8', 53)",
    ]


def test_a_guarded_process_ends_when_the_watched_parent_is_gone(tmp_path: Path) -> None:
    """The watchdog that keeps a gateway from outliving a killed pytest run."""
    parent = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
    )
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; print('up', flush=True); sys.stdin.read()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=_guarded_env(tmp_path / "net.log", AGENTOS_BB_PARENT_PID=str(parent.pid)),
        start_new_session=sys.platform != "win32",
    )
    try:
        # The guard (and its watchdog) runs before the script prints.
        assert child.stdout is not None and child.stdout.readline().strip() == b"up"
        parent.kill()
        parent.wait(timeout=10)
        assert child.wait(timeout=10) == (-9 if sys.platform != "win32" else 70)
    finally:
        for proc in (parent, child):
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def test_a_guarded_process_ends_at_once_when_the_parent_is_already_gone(tmp_path: Path) -> None:
    """pytest died while the gateway was still starting: it must not run on."""
    parent = subprocess.Popen([sys.executable, "-c", "pass"])
    parent.wait(timeout=30)
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; print('up', flush=True); sys.stdin.read()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=_guarded_env(tmp_path / "net.log", AGENTOS_BB_PARENT_PID=str(parent.pid)),
        start_new_session=sys.platform != "win32",
    )
    try:
        # stdin stays open: only the watchdog can end the script.
        assert child.wait(timeout=30) == (-9 if sys.platform != "win32" else 70)
        assert child.stdout is not None
        out = child.stdout.read()
        if sys.platform != "win32":
            # POSIX ends it while the guard loads, before the script runs. On
            # Windows a thread ends it, so the script may print first.
            assert out == b""
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
