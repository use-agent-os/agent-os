"""The gateway's side of ``search_worker``: start it, read it, end it.

A search runs in a process of its own because a regular expression cannot be
interrupted and holds the interpreter it runs in (see ``search_worker``). This
side only waits. It ends the process when the caller has enough, when the tool
call is cancelled, and when nothing at all has come for a while.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import structlog

from agentos.safe_python import python_invocation
from agentos.tools.types import SafeToolError

log = structlog.get_logger(__name__)

#: How long one step may take. The worker sends a sign of life ten times as
#: often, unless a pattern holds it. Starting is allowed more, on a busy machine.
SILENCE_SECONDS = 10.0
_START_SECONDS = 30.0
#: One file's matches with their context, as one line.
_MAX_LINE_BYTES = 64 * 1024 * 1024
_WORKER = Path(__file__).with_name("search_worker.py")
#: What the worker is given of this process's environment, which holds API keys:
#: where the system and its libraries are, and how file names are encoded.
_ENVIRONMENT = re.compile(r"PATH|LANG|LC_\w+|(?:DY)?LD_\w+|SYSTEMROOT|WINDIR", re.IGNORECASE)
_RESTART = "the Python that runs AgentOS is missing or was replaced. Restart the gateway."


async def _next_line(reader: asyncio.StreamReader, patience: float) -> bytes:
    try:
        return await asyncio.wait_for(reader.readline(), patience)
    except TimeoutError:
        # It may be this process that stood still, with the answer waiting.
        return await asyncio.wait_for(reader.readline(), SILENCE_SECONDS / 10)


async def run_search(request: dict[str, Any]) -> AsyncGenerator[dict[str, Any]]:
    """The worker's messages for *request*, the last of them with ``done``."""
    # -I and -S: nothing in the searched folder or the environment is imported.
    # -W: what Python thinks of somebody's pattern is of no use to anybody.
    argv = [python_invocation(sys.executable)[0], "-I", "-S", "-W", "ignore", str(_WORKER)]
    if sys.flags.utf8_mode:
        argv[1:1] = ["-X", "utf8"]
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={name: value for name, value in os.environ.items() if _ENVIRONMENT.fullmatch(name)},
            cwd=_WORKER.anchor,
            limit=_MAX_LINE_BYTES,
            creationflags=hidden,
        )
    except OSError as exc:
        log.warning("search.worker_not_started", python=argv[0], error=str(exc))
        raise SafeToolError(f"The search could not start: {_RESTART}") from exc
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    large_file = ""
    try:
        body = {**request, "beat": SILENCE_SECONDS / 10}
        proc.stdin.write(json.dumps(body).encode("ascii") + b"\n")
        patience = _START_SECONDS
        while True:
            try:
                line = await _next_line(proc.stdout, patience)
            except TimeoutError:
                where, instead = "a single line or name", ""
                if large_file:
                    where = f"a single line of {large_file}"
                    instead = " Or leave that file out, with path or include."
                raise SafeToolError(
                    f"The search was stopped: one pattern took more than {SILENCE_SECONDS:g}"
                    f" seconds on {where}. Use a simpler pattern, without repeats"
                    " inside repeats such as '(a+)+'. If the pattern is simple, one in a"
                    f" .gitignore file is not: pass include_ignored=true.{instead}"
                ) from None
            except ValueError as exc:  # longer than the limit
                raise SafeToolError(
                    "One file has too many matches to report. Narrow the pattern, or ask for"
                    " less context or fewer results."
                ) from exc
            patience = SILENCE_SECONDS
            if not line:
                last_words = (await proc.stderr.read())[-2000:].decode("utf-8", "replace")
                exit_code = await proc.wait()
                log.warning("search.worker_ended", exit_code=exit_code, stderr=last_words)
                raise SafeToolError(
                    "The search process ended before it was done. If that happens again,"
                    f" {_RESTART}"
                )
            if line.isspace():
                continue
            message: dict[str, Any] = json.loads(line)
            if "error" in message:
                raise SafeToolError(message["error"])
            if "large_file" in message:
                large_file = message["large_file"]
                continue
            yield message
            if message.get("done"):
                return
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
