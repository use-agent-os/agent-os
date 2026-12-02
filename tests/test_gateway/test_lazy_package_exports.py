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


_RAW_ACCESSORS = {"get_dispatcher", "get_registry"}


def _raw_accessor_importers(root: Path, package: str) -> set[str]:
    found = set()
    for path in root.rglob("*.py"):
        rel = path.relative_to(root).with_suffix("")
        parts = rel.parts[:-1] if rel.name == "__init__" else rel.parts
        module_name = ".".join((package, *parts))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "agentos.gateway.rpc.registry":
                if any(alias.name in _RAW_ACCESSORS for alias in node.names):
                    found.add(module_name)
            elif isinstance(node, ast.ImportFrom) and node.module == "agentos.gateway.rpc":
                if any(alias.name == "registry" for alias in node.names):
                    found.add(module_name)
            elif isinstance(node, ast.Import) and any(
                alias.name == "agentos.gateway.rpc.registry" for alias in node.names
            ):
                found.add(module_name)
    return found


def test_only_handler_modules_take_the_raw_registry() -> None:
    # registry.get_dispatcher()/get_registry() return the singleton as far as
    # it has been filled, unlocked. Handler modules need exactly that to
    # register; anything that dispatches must use the package-level
    # agentos.gateway.rpc.get_dispatcher(), which loads and locks first.
    src = Path(rpc_pkg.__file__).resolve().parents[2]
    importers = _raw_accessor_importers(src, "agentos")
    allowed = {*rpc_pkg._HANDLER_MODULES, "agentos.gateway.rpc"}
    assert "agentos.gateway.rpc" in importers  # the scan sees the loader itself
    assert importers - allowed == set()


_PROBE = (
    "import json, sys\n"
    "sys.path.insert(0, {path!r})\n"
    "import agentos.gateway.rpc as rpc\n"
    "rpc._HANDLER_MODULES = ('agentos.gateway.rpc_usage', {probe!r}, 'agentos.gateway.rpc_cron')\n"
    "errors = []\n"
    "for _ in range(2):\n"
    "    try:\n"
    "        rpc.get_dispatcher()\n"
    "    except Exception as exc:\n"
    "        errors.append([type(exc).__name__, str(exc)])\n"
    "print(json.dumps(errors))\n"
)


def test_a_handler_module_asking_for_the_dispatcher_while_loading_fails(tmp_path: Path) -> None:
    (tmp_path / "reentrant_probe.py").write_text(
        "from agentos.gateway.rpc import get_dispatcher\nget_dispatcher()\n", encoding="utf-8"
    )
    errors = json.loads(_run(_PROBE.format(path=str(tmp_path), probe="reentrant_probe")))
    assert errors[0] == [
        "RuntimeError",
        "get_dispatcher() called while RPC handlers are loading: reentrant_probe"
        " (handler modules register through agentos.gateway.rpc.registry)",
    ]
    assert errors[1] == ["RuntimeError", "RPC handlers failed to load earlier"]


def test_a_failed_handler_import_is_not_served_as_a_partial_registry(tmp_path: Path) -> None:
    (tmp_path / "broken_probe.py").write_text(
        "raise ImportError('optional dependency missing')\n", encoding="utf-8"
    )
    errors = json.loads(_run(_PROBE.format(path=str(tmp_path), probe="broken_probe")))
    assert errors == [
        ["ImportError", "optional dependency missing"],
        ["RuntimeError", "RPC handlers failed to load earlier"],
    ]
