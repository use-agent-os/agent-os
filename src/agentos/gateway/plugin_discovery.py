"""Read installed plugin metadata without importing third-party modules."""

from __future__ import annotations

import re
import tomllib
from collections import Counter
from importlib import metadata

PLUGIN_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def discover_plugins() -> list[dict[str, str]]:
    entries = metadata.entry_points(group="agentos.plugins")
    counts = Counter(entry.name for entry in entries)
    rows: list[dict[str, str]] = []
    for entry in sorted(entries, key=lambda ep: ep.name):
        name = entry.name
        if not PLUGIN_NAME.fullmatch(name):
            continue
        if counts[name] > 1:
            if not rows or rows[-1]["name"] != name:
                rows.append({"name": name, "status": "duplicate"})
            continue
        status = "invalid"
        try:
            dist = entry.dist
            root = entry.module.partition(".")[0]
            path = f"{root}/agentos.plugin.toml"
            if dist and root.isidentifier() and entry.attr:
                for file in dist.files or ():
                    if str(file) != path:
                        continue
                    with open(file.locate(), "rb") as handle:
                        data = handle.read(65537)
                    if len(data) <= 65536 and tomllib.loads(data.decode()).get("name") == name:
                        status = "discovered"
                    break
        except (OSError, ValueError, AttributeError, KeyError):
            # One broken distribution must not hide the others.
            pass
        rows.append({"name": name, "status": status})
    return rows
