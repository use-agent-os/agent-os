"""What each backend puts on the CLI's command line, stdin and environment."""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from agentos.provider.cli.backend import RunRequest
from agentos.provider.cli.claude import ClaudeCliBackend
from agentos.provider.cli.codex import BRIDGE_TOKEN_ENV, CodexCliBackend
from agentos.provider.cli.process import build_child_env
from agentos.provider.cli.settings import CliProviderSettings
from agentos.provider.types import ContentBlockDocument, ContentBlockImage


def _request(tmp_path: Path, **overrides: Any) -> RunRequest:
    values: dict[str, Any] = {
        "model": "the-model",
        "system_prompt": "You are the AgentOS agent.",
        "prompt_text": "hello",
        "attachments": [],
        "settings": CliProviderSettings(),
        "command": ["/opt/bin/thecli"],
        "scratch_dir": str(tmp_path),
        "bridge_url": "http://127.0.0.1:4567/mcp",
        "bridge_token": "tok-123",
        "tool_wait_timeout_s": 1800.0,
    }
    values.update(overrides)
    return RunRequest(**values)


def _value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def _overrides(argv: list[str]) -> dict[str, str]:
    pairs = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-c"]
    return dict(pair.split("=", 1) for pair in pairs)


# ------------------------------------------------------------------ Claude


def test_claude_fresh_session_argv(tmp_path: Path) -> None:
    launch = ClaudeCliBackend().build_launch(_request(tmp_path))
    argv = launch.argv

    assert argv[:2] == ["/opt/bin/thecli", "-p"]
    assert _value(argv, "--input-format") == "stream-json"
    assert _value(argv, "--output-format") == "stream-json"
    assert "--verbose" in argv and "--include-partial-messages" in argv
    assert _value(argv, "--model") == "the-model"
    # No built-in tools, no user/project settings, no other MCP servers, and
    # nothing but the bridge may run without a prompt nobody can answer.
    assert _value(argv, "--tools") == ""
    assert _value(argv, "--setting-sources") == ""
    assert "--strict-mcp-config" in argv
    assert _value(argv, "--permission-mode") == "dontAsk"
    assert _value(argv, "--allowedTools") == "mcp__agentos__*"
    # A new, named session; the system prompt is AgentOS's, taken afresh.
    assert launch.native_id == _value(argv, "--session-id")
    assert len(launch.native_id) == 36
    assert "--resume" not in argv and "--no-session-persistence" not in argv
    assert _value(argv, "--system-prompt-snapshot") == "off"
    prompt_file = Path(_value(argv, "--system-prompt-file"))
    assert prompt_file.read_text(encoding="utf-8") == "You are the AgentOS agent."

    mcp_file = Path(_value(argv, "--mcp-config"))
    server = json.loads(mcp_file.read_text(encoding="utf-8"))["mcpServers"]["agentos"]
    assert server == {
        "type": "http",
        "url": "http://127.0.0.1:4567/mcp",
        "headers": {"Authorization": "Bearer tok-123"},
        "timeout": 2_100_000,
    }
    assert "tok-123" not in " ".join(argv)
    if os.name == "posix":
        assert mcp_file.stat().st_mode & 0o077 == 0  # private to the gateway's user
    # Tool calls may wait on an approval: the CLI's MCP timeout outlasts ours.
    assert int(launch.env["MCP_TOOL_TIMEOUT"]) > 1800 * 1000
    # The server's own timeout lifts the CLI's 5-minute idle limit on a call.
    assert type(server["timeout"]) is int
    assert server["timeout"] > 1800 * 1000
    assert server["timeout"] == int(launch.env["MCP_TOOL_TIMEOUT"])


def test_claude_stdin_carries_text_images_and_documents(tmp_path: Path) -> None:
    request = _request(
        tmp_path,
        attachments=[
            ContentBlockImage(media_type="image/png", data="aGk="),
            ContentBlockImage(source_type="url", media_type="image/png", data="https://x/y.png"),
            ContentBlockDocument(media_type="application/pdf", data="cGRm"),
        ],
    )
    message = json.loads(ClaudeCliBackend().build_launch(request).stdin)

    assert message["type"] == "user"
    content = message["message"]["content"]
    assert content[0]["source"] == {"type": "base64", "media_type": "image/png", "data": "aGk="}
    assert content[1]["source"] == {"type": "url", "url": "https://x/y.png"}
    assert content[2]["type"] == "document"
    assert content[3] == {"type": "text", "text": "hello"}


def test_claude_resume_one_shot_effort_and_no_tools(tmp_path: Path) -> None:
    backend = ClaudeCliBackend()
    resumed = backend.build_launch(_request(tmp_path, resume_id="abc", effort="high"))
    assert _value(resumed.argv, "--resume") == "abc"
    assert "--session-id" not in resumed.argv
    assert _value(resumed.argv, "--effort") == "high"
    assert resumed.native_id == "abc"

    one_shot = backend.build_launch(
        _request(
            tmp_path,
            persist_session=False,
            bridge_url="",
            bridge_token="",
            system_prompt="",
            effort="bogus",
            settings=CliProviderSettings(extra_args=("--debug",)),
        )
    )
    assert "--no-session-persistence" in one_shot.argv
    assert one_shot.native_id == ""
    for absent in ("--mcp-config", "--allowedTools", "--system-prompt-file", "--effort"):
        assert absent not in one_shot.argv
    # Still no built-in tools and no other MCP servers.
    assert _value(one_shot.argv, "--tools") == "" and "--strict-mcp-config" in one_shot.argv
    assert one_shot.argv[-1] == "--debug"


# ------------------------------------------------------------------- Codex


def test_codex_fresh_session_argv(tmp_path: Path) -> None:
    launch = CodexCliBackend().build_launch(_request(tmp_path, effort="medium"))
    argv = launch.argv

    assert argv[:2] == ["/opt/bin/thecli", "exec"]
    assert "resume" not in argv and "--ephemeral" not in argv
    for flag in ("--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"):
        assert flag in argv
    assert _value(argv, "-m") == "the-model"
    overrides = _overrides(argv)
    # Built-in tools that cannot be removed are fenced in instead.
    assert overrides["sandbox_mode"] == '"read-only"'
    assert overrides["approval_policy"] == '"never"'
    assert overrides["web_search"] == '"disabled"'
    for feature in ("shell_tool", "apps", "plugins", "hooks", "multi_agent", "memories"):
        assert overrides[f"features.{feature}"] == "false"
    assert overrides["project_doc_max_bytes"] == "0"
    assert overrides["model_reasoning_effort"] == '"medium"'
    # The bridge: URL on the command line, token only in the environment.
    assert overrides["mcp_servers.agentos.url"] == '"http://127.0.0.1:4567/mcp"'
    assert overrides["mcp_servers.agentos.bearer_token_env_var"] == f'"{BRIDGE_TOKEN_ENV}"'
    assert overrides["mcp_servers.agentos.default_tools_approval_mode"] == '"approve"'
    assert int(overrides["mcp_servers.agentos.tool_timeout_sec"]) > 1800
    assert launch.env[BRIDGE_TOKEN_ENV] == "tok-123"
    assert "tok-123" not in " ".join(argv)
    # AgentOS's system prompt replaces Codex's base instructions.
    instructions = Path(json.loads(overrides["model_instructions_file"]))
    text = instructions.read_text(encoding="utf-8")
    assert text.startswith("You are the AgentOS agent.")
    # The note is about Codex's own tools. "Shell commands ... are disabled" read
    # as if the AgentOS exec_command and apply_patch were restricted.
    note = text.removeprefix("You are the AgentOS agent.")
    assert "Codex's own built-in tools" in note
    assert "`mcp__agentos__*` tools you are given" in note
    assert "including any for shell commands and files" in note
    assert "disabled" not in note
    # The prompt goes in on stdin.
    assert argv[-2:] == ["--", "-"]
    assert launch.stdin == b"hello"


def test_codex_resume_one_shot_and_images(tmp_path: Path) -> None:
    backend = CodexCliBackend()
    png = base64.b64encode(b"\x89PNG fake").decode()
    resumed = backend.build_launch(
        _request(
            tmp_path,
            resume_id="thread-9",
            attachments=[
                ContentBlockImage(media_type="image/png", data=png),
                ContentBlockImage(source_type="url", media_type="image/png", data="https://x"),
                ContentBlockDocument(media_type="application/pdf", data="cGRm"),
            ],
        )
    )
    argv = resumed.argv
    assert argv[1:3] == ["exec", "resume"]
    assert argv[-3:] == ["--", "thread-9", "-"]
    assert "--ephemeral" not in argv
    # ``exec resume`` has no --sandbox flag: the config override carries it.
    assert "--sandbox" not in argv and _overrides(argv)["sandbox_mode"] == '"read-only"'
    image = Path(_value(argv, "-i"))
    assert image.read_bytes() == b"\x89PNG fake" and image.suffix == ".png"
    assert argv.count("-i") == 1  # only inline images can be passed as files

    one_shot = backend.build_launch(
        _request(tmp_path, persist_session=False, bridge_url="", bridge_token="", effort="")
    )
    assert "--ephemeral" in one_shot.argv
    assert not any(key.startswith("mcp_servers") for key in _overrides(one_shot.argv))
    assert "model_reasoning_effort" not in _overrides(one_shot.argv)
    assert BRIDGE_TOKEN_ENV not in one_shot.env


def test_codex_paths_survive_toml_quoting(tmp_path: Path) -> None:
    # Windows forbids a double quote in a file name; its backslash separators
    # need escaping anyway, and the non-ASCII letter is escaped on every OS.
    scratch = tmp_path / ("wéird dir" if sys.platform == "win32" else 'wé"ird dir')
    scratch.mkdir()
    launch = CodexCliBackend().build_launch(_request(tmp_path, scratch_dir=str(scratch)))

    quoted = _overrides(launch.argv)["model_instructions_file"]
    assert "\\" in quoted
    assert json.loads(quoted) == str(scratch / "instructions.md")


# ------------------------------------------------------------- environment


def test_build_child_env_drops_credentials_and_keeps_the_rest() -> None:
    base = {
        "PATH": "/usr/bin",
        "HOME": "/srv/u",
        "LANG": "C.UTF-8",
        "HTTPS_PROXY": "http://proxy:8080",
        "OPENROUTER_API_KEY": "x",
        "GITHUB_TOKEN": "x",
        "DB_PASSWORD": "x",
        "AWS_SECRET_ACCESS_KEY": "x",
        "AGENTOS_LLM_MODEL": "x",
        "AGENTOS_AUTH_TOKEN": "x",
        "GATEWAY_URL": "x",
        "GMGN_PRIVATE_KEY": "x",
        "VENDOR_SETTING": "x",
        "Vendor_Other": "x",
        "KEEP_ME_TOKEN": "x",
    }

    env = build_child_env(
        base,
        keep=("KEEP_ME_TOKEN", "AGENTOS_AUTH_TOKEN", "GMGN_PRIVATE_KEY"),
        drop=("HTTPS_PROXY",),
        drop_prefixes=("VENDOR_",),
        extra={"ADDED": "1"},
    )

    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/srv/u",
        "LANG": "C.UTF-8",
        "KEEP_ME_TOKEN": "x",
        "ADDED": "1",
    }


@pytest.mark.parametrize(
    ("backend", "own_key", "home"),
    [
        (ClaudeCliBackend(), "ANTHROPIC_API_KEY", "CLAUDE_CONFIG_DIR"),
        (CodexCliBackend(), "OPENAI_API_KEY", "CODEX_HOME"),
    ],
)
def test_backend_env_uses_the_subscription_unless_opted_in(
    backend: Any, own_key: str, home: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(own_key, "sk-test")
    monkeypatch.setenv(home, "/cli/home")

    default = backend.child_env(CliProviderSettings())
    opted_in = backend.child_env(CliProviderSettings(allow_api_key_env=True))

    assert own_key not in default
    assert default[home] == "/cli/home"
    assert opted_in[own_key] == "sk-test"
