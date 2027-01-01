"""The bundled ``watch_threshold.py`` cron watcher (Issue #4567).

Its contract: one line when the number falls below the floor, one when it is
back, silence otherwise, and a failed observation never moves the state. The
request is stubbed, so nothing here opens a socket.
"""

from __future__ import annotations

import email.message
import importlib.util
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPTS = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "agentos"
    / "skills"
    / "bundled"
    / "cron-watchers"
    / "scripts"
)
URL = "https://api.example.com/v1/budget?key=s3cret"
NOW = 1_800_000_000


@pytest.fixture
def watcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[ModuleType]:
    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(sys, "path", [str(SCRIPTS), *sys.path])
    spec = importlib.util.spec_from_file_location("watch_threshold", SCRIPTS / "watch_threshold.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "configure_utf8_stdio", lambda: None)
    monkeypatch.setattr(module.time, "time", lambda: float(NOW))
    yield module


Run = Callable[..., tuple[int, str, str]]


@pytest.fixture
def run(
    watcher: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Run:
    """Run the watcher on one response body: ``(exit code, stdout, stderr)``."""

    def _run(body: Any, *args: str) -> tuple[int, str, str]:
        def fetch(_url: str, _headers: dict[str, str]) -> bytes:
            if isinstance(body, Exception):
                raise body
            return (body if isinstance(body, str) else json.dumps(body)).encode("utf-8")

        monkeypatch.setattr(watcher, "fetch", fetch)
        defaults = {"--url": URL, "--name": "b", "--field": "data.left", "--threshold": "1"}
        given = [item for flag, v in defaults.items() if flag not in args for item in (flag, v)]
        monkeypatch.setattr(sys, "argv", ["watch_threshold.py", *given, *args])
        try:
            code = watcher.main()
        except SystemExit as exc:  # argparse
            code = int(exc.code or 0)
        out, err = capsys.readouterr()
        return code, out, err

    return _run


def _left(value: Any, **more: Any) -> dict[str, Any]:
    return {"data": {"left": value, **more}}


def _state_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "state" / "state" / "cron-watchers").glob("*"))


def test_reports_one_drop_and_one_recovery(run: Run) -> None:
    seen = [
        run(_left(value), "--scale", "6")
        for value in ("1000000", "999999", "500000", "1000000", "2000000")
    ]

    assert [code for code, _, _ in seen] == [0] * 5
    assert [out for _, out, _ in seen] == [
        "",
        "- b: data.left is below 1 (now 0.999999)\n",
        "",
        "- b: data.left is back at or above 1 (now 1)\n",
        "",
    ]


def test_the_first_run_is_silent_even_below_the_floor(run: Run) -> None:
    assert run(_left(0)) == (0, "", "")
    assert run(_left(0)) == (0, "", "")
    assert run(_left(5))[1] == "- b: data.left is back at or above 1 (now 5)\n"


def test_the_first_run_can_report_a_number_already_below(run: Run) -> None:
    assert run(_left(5), "--first-run-reports", "--name", "fine") == (0, "", "")
    assert "is below 1 (now 0.5)" in run(_left(0.5), "--first-run-reports")[1]
    assert run(_left(0.5), "--first-run-reports") == (0, "", "")


@pytest.mark.parametrize(
    "change",
    [
        ("--url", "https://api.example.com/v1/other"),
        ("--field", "data.other"),
        ("--threshold", "2"),
        ("--name", "c"),
    ],
)
def test_state_is_separate_by_source_metric_threshold_and_name(
    run: Run, change: tuple[str, str]
) -> None:
    run(_left(5, other=5))
    # The other watcher seeds itself silently and leaves this one's state alone.
    assert run(_left(0, other=0), *change) == (0, "", "")
    assert "is below" in run(_left(0, other=0))[1]


def test_one_threshold_spelled_two_ways_is_one_state(run: Run) -> None:
    run(_left(5), "--threshold", "1")
    assert "is below" in run(_left(0), "--threshold", "1.0")[1]
    assert run(_left(0), "--threshold", "10e-1") == (0, "", "")


@pytest.mark.parametrize(
    "body",
    [
        {"data": {}},
        {"data": None},
        [1],
        _left(None),
        _left(True),
        _left(False),
        _left([0]),
        _left(""),
        _left("NaN"),
        _left("Infinity"),
        _left("1_0"),
        _left("0x0"),
        _left("\u0660"),  # a digit to int() and Decimal(), not to JSON
        _left("1e99999999999999999999"),
        '{"data": {"left": NaN}}',
        '{"data": {"left": -Infinity}}',
        '{"data": {"left": 1e99999999999999999999}}',
        '{"data": {"left": 0',
        "<html></html>",
        "",
    ],
)
def test_a_missing_or_invalid_number_fails_and_keeps_the_last_state(run: Run, body: Any) -> None:
    run(_left(5))
    code, out, err = run(body)
    assert (code, out) == (1, "")
    assert err.startswith("b: ")
    # Still "above": the drop is reported once the endpoint is back.
    assert "is below" in run(_left(0))[1]


def test_a_failed_first_run_records_nothing(run: Run, tmp_path: Path) -> None:
    assert run(_left(None))[0] == 1
    assert _state_files(tmp_path) == []


@pytest.mark.parametrize("value", ["1.5", 1.5, "1e6"])
def test_scale_needs_an_integer(run: Run, value: Any) -> None:
    code, out, err = run(_left(value), "--scale", "6")
    if value == "1e6":
        assert (code, err) == (0, "")
    else:
        assert (code, out) == (1, "")
        assert "--scale" in err


def test_values_past_decimals_default_precision_are_compared_exactly(run: Run) -> None:
    floor = 10**40
    args = ("--scale", "18", "--threshold", f"{floor // 10**18}")
    run(_left(str(floor)), *args)
    code, out, _ = run(_left(str(floor - 1)), *args)
    assert code == 0
    assert "is below" in out
    assert "is back" in run(_left(floor), *args)[1]  # the same as a JSON number


def test_a_float_is_compared_as_it_was_written(run: Run) -> None:
    run('{"data": {"left": 0.3}}', "--threshold", "0.3")
    assert run('{"data": {"left": 0.30}}', "--threshold", "0.3") == (0, "", "")
    out = run('{"data": {"left": 0.29999999999999999999}}', "--threshold", "0.3")[1]
    assert "now 0.29999999999999999999" in out


AGE = ("--timestamp-field", "data.at", "--max-age", "60")


@pytest.mark.parametrize(
    "at",
    [
        NOW - 60,
        (NOW - 60) * 1000,
        str((NOW - 60) * 1000),
        "2027-01-15T07:59:30Z",
        "2027-01-15T14:59:30+07:00",
        NOW + 30,  # a clock a little ahead of ours
    ],
)
def test_a_fresh_observation_counts(run: Run, at: Any) -> None:
    run(_left(5, at=NOW), *AGE)
    assert "is below" in run(_left(0, at=at), *AGE)[1]


@pytest.mark.parametrize(
    ("at", "reason"),
    [
        (NOW - 61, "stale: 61s old, over 60s"),
        ((NOW - 61) * 1000, "stale"),
        ("2027-01-15T07:58:30Z", "stale"),
        (NOW + 3600, "in the future"),
        (NOW * 1_000_000, "not a timestamp"),  # microseconds
        ("2027-01-15T08:00:00", "no time zone"),
        ("yesterday", "not a timestamp"),
        (0, "not a timestamp"),
        (True, "not a finite number"),
        (None, "not a finite number"),
    ],
)
def test_a_stale_or_undated_observation_fails_and_keeps_the_last_state(
    run: Run, at: Any, reason: str
) -> None:
    run(_left(5, at=NOW), *AGE)
    code, out, err = run(_left(0, at=at), *AGE)
    assert (code, out) == (1, "")
    assert reason in err
    assert "is below" in run(_left(0, at=NOW), *AGE)[1]


def test_a_missing_timestamp_fails(run: Run) -> None:
    code, _, err = run(_left(0), *AGE)
    assert code == 1
    assert "data.at" in err


@pytest.mark.parametrize(
    "args",
    [
        ("--threshold", "NaN"),
        ("--threshold", "Infinity"),
        ("--threshold", "true"),
        ("--scale", "-1"),
        ("--scale", "1.5"),
        ("--max-age", "60"),
        ("--timestamp-field", "data.at"),
    ],
)
def test_bad_arguments_are_refused(run: Run, args: tuple[str, ...]) -> None:
    code, out, err = run(_left(0), *args)
    assert code == 2
    assert out == ""
    assert "error:" in err


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("https://api.example.com/?key=s3cret refused"),
        urllib.error.HTTPError(URL, 502, "s3cret", email.message.Message(), None),
        TimeoutError("s3cret"),
        ValueError("Invalid header value b's3cret'"),
    ],
)
def test_a_failed_request_keeps_the_state_and_shows_no_secret(run: Run, error: Exception) -> None:
    run(_left(5))
    code, out, err = run(error, "--header", "Authorization: Bearer s3cret")
    assert (code, out) == (1, "")
    assert "request failed" in err
    assert "s3cret" not in err
    assert "is below" in run(_left(0))[1]


def test_state_holds_no_url_header_or_response(run: Run, tmp_path: Path) -> None:
    run(_left(5, owner="alice"), "--header", "Authorization: Bearer s3cret")
    (path,) = _state_files(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"below": False}
    assert "s3cret" not in path.name
    assert "example" not in path.name


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://u:s3cret@example.com/x", "http://"])
def test_only_http_urls_are_fetched(run: Run, url: str) -> None:
    code, out, err = run(AssertionError("must not be fetched"), "--url", url)
    assert (code, out) == (1, "")
    assert "Refusing to fetch" in err
    assert "s3cret" not in err


def test_a_malformed_header_is_refused_without_showing_it(run: Run) -> None:
    code, _, err = run(_left(5), "--header", "s3cret")
    assert code == 1
    assert "--header" in err
    assert "s3cret" not in err


def test_a_redirect_keeps_headers_on_their_host_and_stays_on_http(watcher: ModuleType) -> None:
    request = urllib.request.Request(
        "https://api.example.com/v1", headers={"Authorization": "Bearer s3cret"}
    )
    redirect = watcher._Redirects().redirect_request
    message = email.message.Message()

    same = redirect(request, None, 302, "Found", message, "https://api.example.com/v2")
    assert same.get_header("Authorization") == "Bearer s3cret"
    for other in ("https://elsewhere.example/v1", "http://api.example.com/v1"):
        assert redirect(request, None, 302, "Found", message, other).headers.keys() == {
            "User-agent",
            "Accept",
        }
    with pytest.raises(ValueError, match="must be http"):
        redirect(request, None, 302, "Found", message, "ftp://api.example.com/v1")


def test_an_installed_copy_starts(tmp_path: Path) -> None:
    # The documented install: the script and its two helpers, copied flat.
    for name in ("watch_threshold.py", "_url.py", "_watermark.py"):
        shutil.copy(SCRIPTS / name, tmp_path / name)
    result = subprocess.run(
        [sys.executable, str(tmp_path / "watch_threshold.py"), "--url", "file:///x"]
        + ["--name", "b", "--field", "a", "--threshold", "1"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 1
    assert "Refusing to fetch" in result.stderr


def test_a_shallow_install_path_does_not_break_the_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ``~/.agentos/scripts`` is less deep than the bundled folder in a checkout.
    source = (SCRIPTS / "watch_threshold.py").read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(SCRIPTS), *sys.path])
    shallow = Path(Path(__file__).anchor) / "scripts" / "watch_threshold.py"
    namespace = {"__name__": "shallow", "__file__": str(shallow)}
    exec(compile(source, str(shallow), "exec"), namespace)  # noqa: S102
    assert callable(namespace["main"])
