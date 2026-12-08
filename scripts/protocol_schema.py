#!/usr/bin/env python3
"""Export the gateway's RPC contract as JSON Schema, or check the export.

``write`` regenerates ``src/agentos/gateway/contract/schema/`` from the
contract files (``src/agentos/gateway/contract/methods/<module>.py``) and the
frame models in ``agentos.gateway.protocol``. ``check`` changes nothing and
exits 1 when the checked-in files differ from what ``write`` would produce.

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

    if args.command == "write":
        changed = export.write()
        for name in changed:
            print(f"wrote {name}")
        where = export.SCHEMA_DIR.relative_to(_REPO_ROOT, walk_up=True).as_posix()
        print(f"{len(changed)} file(s) changed in {where}")
        return 0

    problems = export.check()
    for problem in problems:
        print(problem)
    if problems:
        print("the schema files are out of date: run python scripts/protocol_schema.py write")
        return 1
    print(f"schema files are current ({len(export.render())} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
