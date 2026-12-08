"""Collect the contract files and check them against the registered methods.

Every handler module has one file under :mod:`agentos.gateway.contract.methods`
named after it (``rpc_chat`` → ``chat.py``, the registry's built-ins →
``builtins.py``). Each file exports ``SPECS`` (method name → :class:`MethodSpec`)
and ``PENDING`` (methods of that module a client requires that have no spec
yet). Files are discovered, so adding one never touches a shared index.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from agentos.gateway.contract.spec import ContractDriftError, MethodSpec

_METHODS_PACKAGE = "agentos.gateway.contract.methods"


@dataclass(frozen=True)
class ContractFile:
    """One ``contract/methods/<module>.py``."""

    module: str
    specs: Mapping[str, MethodSpec]
    pending: frozenset[str]


@dataclass(frozen=True)
class ContractTable:
    files: tuple[ContractFile, ...]
    specs: Mapping[str, MethodSpec] = field(default_factory=dict)
    #: Method name → the contract file that declares it (spec or pending).
    owner: Mapping[str, str] = field(default_factory=dict)

    @property
    def pending(self) -> frozenset[str]:
        return frozenset().union(*(f.pending for f in self.files))


def contract_module_for(handler_module: str) -> str:
    """The contract file name for the module that defines a handler."""

    if handler_module == "agentos.gateway.rpc.registry":
        return "builtins"
    name = handler_module.rsplit(".", 1)[-1]
    return name.removeprefix("rpc_")


def load_table() -> ContractTable:
    """Import every contract file; fail on a file that declares a name twice."""

    package = importlib.import_module(_METHODS_PACKAGE)
    files: list[ContractFile] = []
    specs: dict[str, MethodSpec] = {}
    owner: dict[str, str] = {}
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda i: i.name):
        module = importlib.import_module(f"{_METHODS_PACKAGE}.{info.name}")
        file_specs = dict(getattr(module, "SPECS", {}))
        pending = frozenset(getattr(module, "PENDING", frozenset()))
        both = sorted(file_specs.keys() & pending)
        if both:
            raise ContractDriftError(
                f"contract/methods/{info.name}.py lists {both} in both SPECS and PENDING;"
                " drop them from PENDING"
            )
        for name in (*file_specs, *pending):
            if name in owner:
                raise ContractDriftError(
                    f"{name!r} is declared in both contract/methods/{owner[name]}.py and "
                    f"contract/methods/{info.name}.py"
                )
            owner[name] = info.name
        for name, spec in file_specs.items():
            if not isinstance(spec, MethodSpec):
                raise ContractDriftError(
                    f"contract/methods/{info.name}.py: SPECS[{name!r}] is not a MethodSpec"
                )
            specs[name] = spec
        files.append(ContractFile(module=info.name, specs=file_specs, pending=pending))
    return ContractTable(files=tuple(files), specs=specs, owner=owner)


def validate_table(table: ContractTable, registered: Iterable[str]) -> None:
    """Every name a contract file declares must be a registered method.

    Run when the registry is locked, beside the audience and device-class
    audits, so a spec for a renamed or removed method fails at boot and in
    every test that boots the registry.
    """

    known = set(registered)
    unknown = sorted(name for name in table.owner if name not in known)
    if unknown:
        where = ", ".join(f"{name} (contract/methods/{table.owner[name]}.py)" for name in unknown)
        raise ContractDriftError(f"contract declares methods that are not registered: {where}")
