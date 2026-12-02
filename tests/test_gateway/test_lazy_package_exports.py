"""Lazy package inits keep every public name, and the RPC surface unchanged.

``agentos.gateway``, ``agentos.session`` and ``agentos.channels`` resolve
their public names on first access, and ``agentos.gateway.rpc`` imports its
handler modules on the first ``get_dispatcher()``/``get_registry()``.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

import agentos.gateway.rpc as rpc_pkg


def _run(code: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip().splitlines()[-1]


@pytest.mark.parametrize(
    "package",
    ["agentos.gateway", "agentos.gateway.rpc", "agentos.session", "agentos.channels"],
)
def test_every_public_name_resolves_in_a_fresh_process(package: str) -> None:
    code = (
        "import importlib, json\n"
        f"pkg = importlib.import_module({package!r})\n"
        "missing = [n for n in pkg.__all__ if getattr(pkg, n, None) is None]\n"
        "undir = [n for n in pkg.__all__ if n not in dir(pkg)]\n"
        "print(json.dumps([missing, undir]))\n"
    )
    assert json.loads(_run(code)) == [[], []]


_SURFACE = (
    "import json\n"
    "from agentos.gateway.rpc import get_dispatcher\n"
    "reg = get_dispatcher()\n"
    "print(json.dumps([reg._locked, sorted(\n"
    "    [n, sorted(map(str, e.audiences)), e.handler.__module__, e.handler.__qualname__]\n"
    "    for n, e in reg._methods.items())]))\n"
)


def test_importing_a_handler_or_helper_first_gives_the_same_locked_surface() -> None:
    default = json.loads(_run(_SURFACE))
    assert default[0] is True
    assert len(default[1]) > 100
    first = (
        "import agentos.gateway.rpc_usage, agentos.gateway.idempotency\n"
        "import agentos.gateway.session_read_access, agentos.gateway._debounce\n"
    )
    assert json.loads(_run(first + _SURFACE)) == default


def test_handler_modules_register_through_the_registry_module() -> None:
    # Calling the package's get_dispatcher() while a handler module is being
    # imported would lock the registry before that module's handlers are in.
    offenders = []
    for module_name in rpc_pkg._HANDLER_MODULES:
        source = importlib.util.find_spec(module_name)
        assert source is not None and source.origin is not None
        tree = ast.parse(Path(source.origin).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "agentos.gateway.rpc":
                offenders.append(module_name)
            if isinstance(node, ast.Import) and any(
                alias.name == "agentos.gateway.rpc" for alias in node.names
            ):
                offenders.append(module_name)
    assert offenders == []
