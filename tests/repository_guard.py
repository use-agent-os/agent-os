"""Which addresses a test may give to git. Imported by ``tests/conftest.py``; not a test module."""

from __future__ import annotations

from urllib.parse import urlsplit


def on_this_machine(address: str) -> bool:
    """Whether a repository at *address* is asked without leaving this machine.

    ``ext::`` names a program and no place. git refuses to speak it here, and there is a
    test of that.
    """
    return address.startswith(("file://", "ext::")) or urlsplit(address).hostname == "127.0.0.1"
