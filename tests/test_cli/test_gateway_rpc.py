from __future__ import annotations

import pytest
import typer

from agentos.cli import gateway_rpc
from agentos.cli.gateway_rpc import confirm_or_exit, default_gateway_token


def test_default_gateway_token_uses_explicit_config_path(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("AGENTOS_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("AGENTOS_GATEWAY_CONFIG_PATH", raising=False)
    config = tmp_path / "custom-agentos.toml"
    config.write_text(
        """
[auth]
mode = "token"
token = "from-explicit-config"
""",
        encoding="utf-8",
    )

    assert default_gateway_token(config) == "from-explicit-config"


def test_default_gateway_token_env_override_wins_over_explicit_config(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("AGENTOS_GATEWAY_TOKEN", "from-env")
    config = tmp_path / "custom-agentos.toml"
    config.write_text(
        """
[auth]
mode = "token"
token = "from-explicit-config"
""",
        encoding="utf-8",
    )

    assert default_gateway_token(config) == "from-env"


def _never_ask(*_args: object, **_kwargs: object) -> bool:
    raise AssertionError("the confirmation was asked with nobody to answer it")


def test_confirm_off_a_terminal_exits_at_once_and_names_yes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gateway_rpc, "_stdin_isatty", lambda: False)
    monkeypatch.setattr(typer, "confirm", _never_ask)

    with pytest.raises(typer.Exit) as exit_info:
        confirm_or_exit("Run cron job 'j1' now?", yes=False)

    assert exit_info.value.exit_code == 2
    captured = capsys.readouterr()
    assert "--yes" in captured.err and "not a terminal" in captured.err
    assert captured.out == ""


def test_confirm_with_yes_never_asks_and_a_terminal_still_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway_rpc, "_stdin_isatty", lambda: False)
    monkeypatch.setattr(typer, "confirm", _never_ask)
    confirm_or_exit("Run cron job 'j1' now?", yes=True)

    asked: list[tuple[str, bool]] = []
    monkeypatch.setattr(gateway_rpc, "_stdin_isatty", lambda: True)
    monkeypatch.setattr(typer, "confirm", lambda prompt, abort: asked.append((prompt, abort)))
    confirm_or_exit("Run cron job 'j1' now?", yes=False)
    assert asked == [("Run cron job 'j1' now?", True)]


@pytest.mark.parametrize(
    ("argv", "flag"),
    [
        (["sessions", "delete", "s1"], "--yes"),
        (["agents", "delete", "writer"], "--force"),
        (["wallet", "remove", "0xabc"], "--yes"),
        (["env", "unset", "MY_OWN_VARIABLE"], "--yes"),
        (["env", "get", "MY_OWN_VARIABLE", "--reveal"], "--yes"),
        (["projects", "delete", "p1"], "--yes"),
        (["cron", "remove", "j1"], "--yes"),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else value,
)
def test_every_confirmation_prompt_follows_one_rule_off_a_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path, argv: list[str], flag: str
) -> None:
    """``echo y |`` answers none of them: each exits 2 at once and names its flag (#4149)."""
    from typer.testing import CliRunner

    from agentos.cli.main import app

    monkeypatch.setenv("AGENTOS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(typer, "confirm", _never_ask)

    result = CliRunner().invoke(app, argv, input="y\n")

    assert result.exit_code == 2, result.output
    assert flag in result.output and "not a terminal" in result.output


def test_a_git_bash_terminal_on_windows_counts_as_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mintty gives a native program a named pipe that ``isatty()`` reads as no terminal."""

    class _Pipe:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(gateway_rpc.sys, "stdin", _Pipe())
    monkeypatch.setattr(gateway_rpc.sys, "platform", "win32")
    monkeypatch.setattr(
        gateway_rpc, "_stdin_pipe_name", lambda: "\\msys-1888ae32e00d56aa-pty0-from-master"
    )
    assert gateway_rpc._stdin_isatty() is True

    # A real pipe (``echo y | agentos ...``) is still none.
    monkeypatch.setattr(gateway_rpc, "_stdin_pipe_name", lambda: "\\Device\\NamedPipe\\x")
    assert gateway_rpc._stdin_isatty() is False
    monkeypatch.setattr(gateway_rpc, "_stdin_pipe_name", lambda: None)
    assert gateway_rpc._stdin_isatty() is False
    # Elsewhere the pipe's name is never looked at.
    monkeypatch.setattr(gateway_rpc.sys, "platform", "linux")
    monkeypatch.setattr(
        gateway_rpc, "_stdin_pipe_name", lambda: "\\msys-1888ae32e00d56aa-pty0-from-master"
    )
    assert gateway_rpc._stdin_isatty() is False
