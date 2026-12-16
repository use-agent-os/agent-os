#!/usr/bin/env python3
"""Export the gateway's RPC contract as JSON Schema and TypeScript, or check the export.

``write`` regenerates ``src/agentos/gateway/contract/schema/`` from the
contract files (``src/agentos/gateway/contract/methods/<module>.py``) and the
frame models in ``agentos.gateway.protocol``, then the TypeScript types in
``frontend/src/lib/protocol/*.generated.ts`` from that schema. ``check``
changes nothing and exits 1 when the checked-in files differ from what
``write`` would produce.

    uv run python scripts/protocol_schema.py write
    uv run python scripts/protocol_schema.py check
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("write", "check"))
    args = parser.parse_args(argv)

    from agentos.gateway.contract import export
    from agentos.gateway.contract.typescript import REGENERATE

    if args.command == "write":
        changed = export.write()
        for change in changed:
            print(change)
        where = " and ".join(
            directory.relative_to(_REPO_ROOT, walk_up=True).as_posix()
            for directory in (export.SCHEMA_DIR, export.TS_DIR)
        )
        print(f"{len(changed)} file(s) changed in {where}")
        return 0

    problems = export.check()
    for problem in problems:
        # ``stale: chat.json`` → ``stale: src/agentos/gateway/contract/schema/chat.json``.
        kind, name = problem.split(": ", 1)
        directory = export.TS_DIR if name.endswith(".ts") else export.SCHEMA_DIR
        print(f"{kind}: {(directory / name).relative_to(_REPO_ROOT, walk_up=True).as_posix()}")
    if problems:
        print(f"the contract's schema or TypeScript files are out of date: run {REGENERATE}")
        return 1
    count = len(export.render()) + len(export.render_typescript())
    print(f"schema files are current ({count} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
