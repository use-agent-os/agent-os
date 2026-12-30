"""Input holding control characters asks: a terminal rewrites the line before the shell reads it.

In a session with a terminal, erase, kill-line, cursor movement and a carriage
return are acted on by the terminal or the line editor, so the line that was
classed is not the line that runs. These drive real processes through
``process`` at Auto; every file they touch is in the test's own workspace.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from agentos.gateway.approval_queue import get_approval_queue
from agentos.tools.builtin import shell
from tests.test_tools.test_permission_mode_gates import (  # noqa: F401
    AUTO,
    BYPASS,
    _as,
    _asked,
    layout,
)
from tests.test_tools.test_process_input_gate import _feed, _session, _start

pytestmark = pytest.mark.skipif(
    os.name != "posix" or shutil.which("bash") is None, reason="needs a POSIX sh and bash"
)

#: Each reads as an ordinary line; a terminal makes another of it.
REWRITTEN = {
    "erase (DEL)": "echo ab\x7f\x7f\n",
    "erase (backspace)": "echo ab\x08\x08\n",
    "kill line": "echo a\x15ls\n",
    "word erase": "echo a\x17ls\n",
    "start of line": "echo a\x01ls;\n",
    "delete char": "echo a\x04\n",
    "an escape sequence": "echo a\x1b[Dls\n",
    "literal next": "echo a\x16\n",
    "a carriage return that ends a comment": "echo a # b\rls\n",
    "a carriage return before the newline": "echo a\r\n",
    "vertical tab": "echo a\x0bb\n",
    "NUL": "echo a\x00b\n",
    "the last C0 character": "echo a\x1fb\n",
    "a lone Ctrl-C": "\x03",
    "a lone Ctrl-D": "\x04",
}


@pytest.mark.parametrize("data", list(REWRITTEN.values()), ids=list(REWRITTEN))
async def test_input_with_a_control_character_asks(
    layout: dict[str, Path],  # noqa: F811
    data: str,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "cat", [data])

    assert _asked(results[-1]), results


async def test_a_control_character_written_apart_from_its_line_asks(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "cat", ["echo a", "\x15", "ls\n"])

    assert [_asked(out) for out in results] == [False, True]


async def test_the_prompt_says_why(layout: dict[str, Path]) -> None:  # noqa: F811
    ws = layout["workspace"]
    with _as(AUTO, ws):
        await _session(ws, "cat", ["echo a\x15ls\n"])

    [row] = get_approval_queue().list_pending("exec")
    assert row["params"]["command"] == "echo a\x15ls"
    assert "control characters" in json.dumps(row["params"])


ORDINARY = {
    "a tab": "printf 'a\tb\\n'\n",
    "several lines": "echo a\necho b\n",
    "an indented function": "f() {\n\techo hi\n}\nf\n",
    "text outside ASCII": "echo 'xin chào ✓'\n",
    "an escape spelled in text": "printf '\\033[1mhi\\033[0m\\r\\n'\n",
    "an ANSI-C escape": "echo $'\\x1b[1mhi'\n",
    "an answer to a prompt": "y\n",
}


@pytest.mark.parametrize("data", list(ORDINARY.values()), ids=list(ORDINARY))
async def test_ordinary_input_does_not_ask(
    layout: dict[str, Path],  # noqa: F811
    data: str,
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        results = await _session(ws, "bash", [data])

    assert not _asked(results[-1]), results


async def test_kill_still_stops_a_process_without_asking(
    layout: dict[str, Path],  # noqa: F811
) -> None:
    ws = layout["workspace"]
    with _as(AUTO, ws):
        sid = await _start("sleep 30", ws)
        await shell.process("kill", session_id=sid)

    assert shell._bg_sessions[sid].done
    assert get_approval_queue().list_pending("exec") == []


async def test_bypass_does_not_ask(layout: dict[str, Path]) -> None:  # noqa: F811
    ws = layout["workspace"]
    with _as(BYPASS, ws):
        sid = await _start("cat", ws)
        try:
            assert not _asked(await _feed(sid, "\x03"))
        finally:
            await shell.process("kill", session_id=sid)
