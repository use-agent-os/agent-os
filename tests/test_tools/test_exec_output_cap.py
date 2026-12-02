"""#4160 S3: output is capped while it is read, on every exec path.

``exec_command`` read the host command's whole output file, ``execute_code``
and the bubblewrap/seatbelt backends read whole pipes with ``communicate()``
and cut afterwards: 28 MiB of output grew the gateway by about 56 MB. Each
path now keeps at most its cap and counts the rest, and the text it returns
ends with a truncation marker.

The RSS checks sample this process's resident set while the command runs
(Linux ``/proc/self/statm``), so they hold whatever earlier tests did to the
high-water mark.
"""

from __future__ import annotations

import gc
import io
import json
import os
import re
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.sandbox.backend import bubblewrap
from agentos.sandbox.config import SandboxSettings
from agentos.sandbox.policy import build_policy
from agentos.sandbox.procio import CapturedStream, read_file_capped, truncation_marker
from agentos.sandbox.types import SandboxRequest, SecurityLevel
from agentos.tools.builtin import code_exec, shell
from agentos.tools.types import current_tool_context

FLOOD_BYTES = 28 << 20
RSS_BUDGET = 5 << 20
MARKER = re.compile(r"\n\[output truncated: kept the first [\d,]+ bytes, [\d,]+ more not shown\]$")
_FLOOD = f"import sys; sys.stdout.buffer.write(b'x' * {FLOOD_BYTES})"

LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="RSS is sampled from /proc/self/statm"
)


def _rss() -> int:
    pages = int(Path("/proc/self/statm").read_text().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE")


async def _peak_rss_growth[T](
    run: Callable[[], Awaitable[T]], warm_up: Callable[[], Awaitable[object]]
) -> tuple[T, int]:
    """Peak RSS growth while *run* runs, after *warm_up* paid the one-time costs.

    The first call of a path imports modules and compiles patterns (about
    4 MB here); a gateway has paid that long before a flood arrives.
    """
    await warm_up()
    gc.collect()
    base = _rss()
    peak = [base]
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            peak[0] = max(peak[0], _rss())
            time.sleep(0.002)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        result = await run()
    finally:
        stop.set()
        sampler.join()
    peak[0] = max(peak[0], _rss())
    return result, peak[0] - base


@pytest.fixture
def host_runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """execute_code on its host path (sandbox off), no tool context."""
    monkeypatch.setattr(
        code_exec,
        "get_runtime",
        lambda: SimpleNamespace(effective=SimpleNamespace(sandbox_enabled=False)),
    )
    token = current_tool_context.set(None)
    yield
    current_tool_context.reset(token)


# ── the helpers ─────────────────────────────────────────────────────────────


def test_captured_stream_keeps_the_cap_and_counts_the_rest() -> None:
    captured = CapturedStream(cap=10)
    for chunk in (b"abcdef", b"ghijkl", b"mnop"):
        captured.feed(chunk)

    assert bytes(captured.data) == b"abcdefghij"
    assert captured.dropped == 6
    assert captured.text_with_marker() == "abcdefghij" + truncation_marker(10, 6)


def test_captured_stream_under_the_cap_has_no_marker() -> None:
    captured = CapturedStream(cap=10)
    captured.feed(b"short")

    assert not captured.truncated
    assert captured.text_with_marker() == "short"


def test_read_file_capped_reads_only_the_cap(tmp_path: Path) -> None:
    with open(tmp_path / "out", "w+b") as f:
        f.write(b"y" * 1000)
        captured = read_file_capped(f, 100)

    assert bytes(captured.data) == b"y" * 100
    assert captured.dropped == 900


def test_read_file_capped_short_file() -> None:
    captured = read_file_capped(io.BytesIO(b"ok"), 100)

    assert captured.text_with_marker() == "ok"


# ── each exec path, with 28 MiB of real output ──────────────────────────────


@LINUX_ONLY
@pytest.mark.asyncio
async def test_exec_command_host_flood_is_capped() -> None:
    command = f'"{sys.executable}" -c "{_FLOOD}"'

    result, growth = await _peak_rss_growth(
        lambda: shell.exec_command(command, timeout=60),
        lambda: shell.exec_command(f'"{sys.executable}" -c "print(1)"', timeout=60),
    )

    assert result.startswith("exit_code=0\n")
    assert MARKER.search(result), result[-200:]
    assert len(result) < shell._MAX_EXEC_OUTPUT_BYTES + 200
    assert growth <= RSS_BUDGET, f"RSS grew by {growth / 1e6:.1f} MB"


@LINUX_ONLY
@pytest.mark.asyncio
async def test_execute_code_flood_is_capped(host_runtime: None) -> None:
    out, growth = await _peak_rss_growth(
        lambda: code_exec.execute_code(_FLOOD, timeout=60),
        lambda: code_exec.execute_code("print(1)", timeout=60),
    )

    result = json.loads(out)
    assert result["exit_code"] == 0
    assert MARKER.search(result["stdout"]), result["stdout"][-200:]
    assert len(result["stdout"]) <= code_exec._MAX_OUTPUT_CHARS
    assert growth <= RSS_BUDGET, f"RSS grew by {growth / 1e6:.1f} MB"


@LINUX_ONLY
@pytest.mark.asyncio
async def test_bubblewrap_backend_flood_is_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend's read loop, with bwrap swapped for the flooding process."""
    monkeypatch.setattr(
        bubblewrap,
        "build_bwrap_argv",
        lambda _request, *, binary: [sys.executable, "-c", _FLOOD],
    )
    backend = bubblewrap.BubblewrapBackend()
    monkeypatch.setattr(backend, "available", lambda: True)
    policy = build_policy(
        SecurityLevel.STANDARD, "shell.exec", tmp_path, SandboxSettings(sandbox=True)
    )
    request = SandboxRequest(argv=("true",), cwd=tmp_path, action_kind="shell.exec", policy=policy)

    # bwrap is swapped for the flood here too, so the warm-up floods as well.
    warm_request = SandboxRequest(
        argv=("true",), cwd=tmp_path, action_kind="shell.exec", policy=policy
    )
    result, growth = await _peak_rss_growth(
        lambda: backend.run(request), lambda: backend.run(warm_request)
    )

    assert result.returncode == 0
    assert result.truncated_stdout is True
    assert MARKER.search(result.stdout), result.stdout[-200:]
    assert growth <= RSS_BUDGET, f"RSS grew by {growth / 1e6:.1f} MB"


# ── regressions: small output is untouched ──────────────────────────────────


@pytest.mark.asyncio
async def test_exec_command_small_output_is_unchanged() -> None:
    result = await shell.exec_command(f'"{sys.executable}" -c "print(42)"', timeout=30)

    assert result.startswith("exit_code=0\n")
    assert "42" in result
    assert "output truncated" not in result


@pytest.mark.asyncio
async def test_execute_code_small_output_is_unchanged(host_runtime: None) -> None:
    result = json.loads(await code_exec.execute_code("print('hi')", timeout=30))

    assert result["stdout"].splitlines() == ["hi"]  # "\r\n" on Windows


def test_execute_code_char_cap_still_applies_with_marker() -> None:
    payload = json.loads(
        code_exec._execution_result_json(
            returncode=0,
            stdout="z" * (code_exec._MAX_OUTPUT_CHARS + 10),
            stderr="",
            timed_out=False,
            elapsed_ms=1,
        )
    )

    assert len(payload["stdout"]) <= code_exec._MAX_OUTPUT_CHARS
    assert MARKER.search(payload["stdout"])
