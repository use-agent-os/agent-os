"""Stand-ins for ``bwrap``, for tests of what the gateway does around it (Linux)."""

from __future__ import annotations

from pathlib import Path


def plain_bwrap(folder: Path) -> str:
    """One that reads its options and runs the command as it is, with what it would hand on."""
    return _script(folder, 'cat "/proc/self/fd/$2" > /dev/null\nshift 3\nexec "$@"\n')


def slow_bwrap(folder: Path) -> str:
    """One that is not done with the sandbox yet: it has started the first process in there,
    which goes on without it and ignores what it can.

    The process id of that one is in the file ``pid`` of *folder* then. Without
    options it starts nothing, and there is a file ``nothing``.
    """
    return _script(
        folder,
        f"""\
if [ -z "$(tr '\\0' ' ' < "/proc/self/fd/$2")" ]; then touch "{folder}/nothing"; exit 1; fi
setsid sh -c 'trap "" TERM HUP; echo $$ > "$0/pid.new"; mv "$0/pid.new" "$0/pid"; exec sleep 60' \
"{folder}" &
wait
""",
    )


def _script(folder: Path, text: str) -> str:
    path = folder / "bwrap"
    path.write_text(f"#!/bin/sh\n{text}", encoding="utf-8")
    path.chmod(0o755)
    return str(path)
