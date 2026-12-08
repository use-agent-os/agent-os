"""Every RPC method a console requires is in the contract, as a spec or pending.

The contract files are ``src/agentos/gateway/contract/methods/<module>.py``,
one per handler module. A method the web or desktop console calls must be in
its module's ``SPECS`` or ``PENDING``; ``PENDING`` holds only such methods.
"""

from __future__ import annotations

import inspect

import pytest

from agentos.gateway.contract import contract_module_for, load_table
from agentos.gateway.rpc import get_dispatcher
from tests.test_console_required_methods import _LISTS, _REPO_ROOT, _required

_FILES = "src/agentos/gateway/contract/methods"


def _handler_module(method: str) -> str | None:
    """The module whose handler serves ``method``; ``None`` when unregistered."""
    entry = get_dispatcher().get_entry(method)
    if entry is None:
        return None
    module = inspect.getmodule(entry.handler)
    assert module is not None, method
    return module.__name__


def _required_by() -> dict[str, str]:
    """Method → the file listing it."""
    out: dict[str, str] = {}
    for label in sorted(_LISTS):
        path = _LISTS[label][0].relative_to(_REPO_ROOT).as_posix()
        for method in _required(label):
            out.setdefault(method, path)
    return out


def test_every_required_method_is_specced_or_pending() -> None:
    table = load_table()
    missing = []
    for method, listed_in in sorted(_required_by().items()):
        if method in table.specs or method in table.pending:
            continue
        module = _handler_module(method)
        if module is None:
            continue  # not registered at all: test_console_required_methods says so
        missing.append(
            f"{method} (required by {listed_in}, handled in {module}): add it to PENDING in "
            f"{_FILES}/{contract_module_for(module)}.py, or write its spec there"
        )
    assert missing == [], "\n".join(missing)


def test_pending_lists_only_required_methods_without_a_spec() -> None:
    table = load_table()
    required = _required_by()
    stale = [
        f"{method}: no console requires it any more; remove it from PENDING in "
        f"{_FILES}/{table.owner[method]}.py"
        for method in sorted(table.pending)
        if method not in required
    ]
    assert stale == [], "\n".join(stale)


def test_each_method_is_declared_in_its_handler_modules_file() -> None:
    table = load_table()
    misplaced = []
    for method, owner in sorted(table.owner.items()):
        handler_module = _handler_module(method)
        assert handler_module is not None, method  # validate_table refuses it first
        expected = contract_module_for(handler_module)
        if owner != expected:
            misplaced.append(f"{method}: move it from {_FILES}/{owner}.py to {expected}.py")
    assert misplaced == [], "\n".join(misplaced)


def test_every_handler_module_has_a_contract_file() -> None:
    registry = get_dispatcher()
    expected = {
        contract_module_for(module)
        for module in map(_handler_module, registry.methods())
        if module is not None
    }
    have = {contract_file.module for contract_file in load_table().files}
    assert sorted(expected - have) == [], (
        f"create {_FILES}/<module>.py (SPECS and PENDING) for these handler modules"
    )
    assert sorted(have - expected) == [], "these contract files name no handler module"


@pytest.mark.parametrize(
    "method",
    [
        "health",
        "status",
        "config.get",
        "sessions.get",
        "gateway.identity.get",
        "last-heartbeat",
        "chat.send",
        "chat.suggestNext",
        "chat.abort",
        "chat.thinking",
        "chat.history",
        "chat.entry",
        "chat.inject",
        "models.list",
        "commands.list_for_surface",
    ],
)
def test_first_modules_have_real_specs(method: str) -> None:
    assert method in load_table().specs
