"""Tests for non-interactive onboarding flow halves."""

from __future__ import annotations

import types
from io import StringIO

from rich.console import Console


def test_router_mode_selector_is_four_way_with_pilot_and_jev_labels():
    from agentos.onboarding import flow

    choices = flow._router_mode_choices("openrouter")

    # 4-way: Pilot, LLM-judge, Jev (experimental), off. The legacy on-device v4
    # strategy is dropped from the human-facing selector (it is force-migrated
    # to pilot-v1 on load).
    assert len(choices) == 4
    assert flow._ROUTER_PILOT_LABEL == "Local ML — English-optimized (Pilot)"
    assert flow._ROUTER_JEV_LABEL == "Jev cloud classifier (typesafe.ai, experimental)"
    assert choices == [
        flow._ROUTER_PILOT_LABEL,
        flow._ROUTER_LLM_JUDGE_LABEL,
        flow._ROUTER_JEV_LABEL,
        flow._ROUTER_DISABLED_LABEL,
    ]
    assert "Smart routing (on-device)" not in choices


def test_router_mode_to_strategy_maps_pilot_choice():
    from agentos.onboarding import flow

    assert flow._router_mode_to_strategy(flow._ROUTER_PILOT_LABEL) == "pilot-v1"
    assert flow._router_mode_to_strategy(flow._ROUTER_LLM_JUDGE_LABEL) == "llm_judge"
    assert flow._router_mode_to_strategy(flow._ROUTER_JEV_LABEL) == "jev"
    assert flow._router_mode_to_strategy(flow._ROUTER_DISABLED_LABEL) is None
    # A pilot choice keeps the router enabled (mode="recommended").
    assert flow._router_mode_to_internal(flow._ROUTER_PILOT_LABEL) == "recommended"
    assert flow._router_mode_to_internal(flow._ROUTER_JEV_LABEL) == "recommended"


def test_router_mode_default_selects_jev_for_existing_jev_config():
    from agentos.onboarding import flow

    assert flow._router_mode_default("openrouter", "jev") == flow._ROUTER_JEV_LABEL


def test_router_mode_default_selects_pilot_for_existing_pilot_config():
    from agentos.onboarding import flow

    assert flow._router_mode_default("openrouter", "pilot-v1") == flow._ROUTER_PILOT_LABEL


def test_router_mode_default_maps_legacy_v4_request_to_pilot():
    # A legacy v4_phase3 request must never preselect a dropped option — it maps
    # to the Pilot label (the strategy it force-migrates to).
    from agentos.onboarding import flow

    assert flow._router_mode_default("openrouter", "v4_phase3") == flow._ROUTER_PILOT_LABEL


def test_wait_for_setup_start_flushes_visible_prompt_before_accepting_enter(monkeypatch):
    from agentos.onboarding import flow

    events: list[str] = []

    class _Console:
        class _File:
            def flush(self):
                events.append("flush")

        file = _File()

        def print(self, message: str):
            assert "Press Enter to start setup" in message
            events.append("print")

    monkeypatch.setattr(flow, "console", _Console())
    monkeypatch.setattr(flow, "_flush_stdin_typeahead", lambda: events.append("clear"))
    monkeypatch.setattr("builtins.input", lambda: events.append("input"))

    flow._wait_for_setup_start()

    assert events == ["print", "flush", "clear", "input"]


def test_flush_stdin_typeahead_uses_msvcrt_on_windows(monkeypatch):
    from agentos.onboarding import flow

    drained: list[str] = []
    fake_msvcrt = types.SimpleNamespace(
        kbhit=lambda: len(drained) < 2,
        getwch=lambda: drained.append("key"),
    )

    monkeypatch.setattr(flow.os, "name", "nt")
    monkeypatch.setitem(__import__("sys").modules, "msvcrt", fake_msvcrt)

    flow._flush_stdin_typeahead()

    assert drained == ["key", "key"]


def test_flush_stdin_typeahead_uses_termios_on_unix_tty(monkeypatch):
    from agentos.onboarding import flow

    calls: list[object] = []
    fake_stdin = types.SimpleNamespace(isatty=lambda: True)
    fake_termios = types.SimpleNamespace(
        TCIFLUSH=123,
        tcflush=lambda stream, selector: calls.extend([stream, selector]),
    )

    monkeypatch.setattr(flow.os, "name", "posix")
    monkeypatch.setattr(flow.sys, "stdin", fake_stdin)
    monkeypatch.setitem(__import__("sys").modules, "termios", fake_termios)

    flow._flush_stdin_typeahead()

    assert calls == [fake_stdin, 123]


def test_interactive_provider_choice_offers_only_verified_supported_providers():
    from agentos.onboarding.flow import OnboardOptions, _ask_provider_choice

    captured: dict[str, list[str]] = {}

    class _Question:
        def ask(self) -> str:
            return "openrouter (OpenRouter)"

    class _Questionary:
        def select(
            self, _message: str, *, choices: list[str], default: str, **_kwargs
        ) -> _Question:
            captured["choices"] = choices
            captured["default"] = default
            return _Question()

    _ask_provider_choice(_Questionary(), OnboardOptions())

    # openrouter is now pinned first in the verified setup list and is the
    # pre-selected default, consistent with init_cmd and the gateway config.
    assert captured["choices"][0] == "openrouter (OpenRouter)"
    assert captured["default"] == "openrouter (OpenRouter)"
    offered = {choice.split(" ")[0] for choice in captured["choices"]}
    assert offered == {
        "bankr",
        "opencap",
        "surplus",
        "openrouter",
        "openai",
        "anthropic",
        "ollama",
        "deepseek",
        "gemini",
        "dashscope",
        "moonshot",
        "zhipu",
        "qianfan",
        "volcengine",
        "claude_cli",
        "codex_cli",
    }


def test_interactive_router_supported_provider_does_not_prompt_for_model():
    from agentos.onboarding.flow import OnboardOptions, _ask_provider_fields
    from agentos.onboarding.provider_specs import get_provider_setup_spec

    class _Questionary:
        def text(self, message: str, **_kwargs):
            if message == "Model id":
                raise AssertionError("router-supported providers should not prompt for model")
            raise AssertionError(f"unexpected text prompt: {message}")

    answers = _ask_provider_fields(
        _Questionary(),
        get_provider_setup_spec("openrouter"),
        OnboardOptions(api_key_env="OPENROUTER_API_KEY"),
    )

    assert answers["model"] == ""
    assert answers["api_key_env"] == "OPENROUTER_API_KEY"


def test_interactive_provider_fields_default_to_pasted_api_key(monkeypatch):
    from agentos.onboarding.flow import OnboardOptions, _ask_provider_fields
    from agentos.onboarding.provider_specs import get_provider_setup_spec

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            assert message == "LLM API key source"
            assert kwargs.get("choices") == [
                "Paste API key now",
                "Use environment variable OPENROUTER_API_KEY",
            ]
            assert kwargs.get("default") == "Paste API key now"
            return _Answer("Paste API key now")

        def text(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            assert message == "API key"
            return _Answer("sk-live")

        def confirm(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def checkbox(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected checkbox prompt: {message}")

    answers = _ask_provider_fields(
        _Questionary(),
        get_provider_setup_spec("openrouter"),
        OnboardOptions(),
    )

    assert answers["model"] == ""
    assert answers["api_key"] == "sk-live"
    assert answers["api_key_env"] == ""


def test_interactive_provider_fields_explains_detected_env_key(monkeypatch):
    from agentos.onboarding.flow import OnboardOptions, _ask_provider_fields
    from agentos.onboarding.provider_specs import get_provider_setup_spec

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-env")

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            assert message == "LLM API key source"
            assert kwargs.get("choices") == [
                "Paste API key now",
                "Use environment variable OPENROUTER_API_KEY (detected)",
            ]
            assert kwargs.get("default") == (
                "Use environment variable OPENROUTER_API_KEY (detected)"
            )
            return _Answer("Use environment variable OPENROUTER_API_KEY (detected)")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

    answers = _ask_provider_fields(
        _Questionary(),
        get_provider_setup_spec("openrouter"),
        OnboardOptions(),
    )

    assert answers["api_key"] == ""
    assert answers["api_key_env"] == "OPENROUTER_API_KEY"


def test_interactive_provider_fields_requires_pasted_api_key(monkeypatch):
    from agentos.onboarding.flow import OnboardOptions, _ask_provider_fields
    from agentos.onboarding.provider_specs import get_provider_setup_spec

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            assert message == "LLM API key source"
            assert kwargs.get("default") == "Paste API key now"
            return _Answer("Paste API key now")

        def password(self, message: str, **kwargs):
            assert message == "API key"
            validate = kwargs.get("validate")
            assert validate is not None
            assert validate("") is not True
            assert validate("sk-live") is True
            return _Answer("sk-live")

    answers = _ask_provider_fields(
        _Questionary(),
        get_provider_setup_spec("openrouter"),
        OnboardOptions(),
    )

    assert answers["api_key"] == "sk-live"
    assert answers["api_key_env"] == ""


def test_interactive_provider_fields_rejects_terminal_paste_escape(monkeypatch):
    from agentos.onboarding.flow import OnboardOptions, _ask_provider_fields
    from agentos.onboarding.provider_specs import get_provider_setup_spec

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            assert message == "LLM API key source"
            assert kwargs.get("default") == "Paste API key now"
            return _Answer("Paste API key now")

        def password(self, message: str, **kwargs):
            assert message == "API key"
            validate = kwargs.get("validate")
            assert validate is not None
            assert validate("[2;2~") is not True
            assert validate("\x1b[200~sk-live\x1b[201~") is not True
            assert validate("sk-live-with-[2;2~-literal-suffix") is True
            assert validate("sk-live") is True
            return _Answer("sk-live")

    answers = _ask_provider_fields(
        _Questionary(),
        get_provider_setup_spec("openrouter"),
        OnboardOptions(),
    )

    assert answers["api_key"] == "sk-live"


def test_interactive_onboard_prompts_router_defaults_before_persist(tmp_path, monkeypatch):
    import sys
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: calls.append("start gate"))
    monkeypatch.setattr(flow, "detect_default_sources", lambda: [])

    calls: list[str] = []

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Choose the primary LLM provider":
                return _Answer("openrouter (OpenRouter)")
            if message == "LLM API key source":
                assert kwargs.get("default") == "Paste API key now"
                return _Answer("Use environment variable OPENROUTER_API_KEY")
            if message == "Router mode":
                assert kwargs.get("choices") == [
                    "Local ML — English-optimized (Pilot)",
                    "Smart routing (LLM-based)",
                    "Jev cloud classifier (typesafe.ai, experimental)",
                    "Off",
                ]
                assert kwargs.get("default") == "Local ML — English-optimized (Pilot)"
                return _Answer("Local ML — English-optimized (Pilot)")
            if message == "Default text model":
                assert kwargs.get("choices") == [
                    "Route c0",
                    "Route c1",
                    "Route c2",
                    "Route c3",
                ]
                assert kwargs.get("default") == "Route c1"
                return _Answer("Route c2")
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            calls.append(message)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
                "Enable image generation now?",
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert calls[0] == "start gate"
    assert calls[1] == "Choose the primary LLM provider"
    assert calls.index("Router mode") < calls.index("Configure a messaging channel now?")
    data = target.read_text()
    assert 'api_key = ""' in data
    assert 'api_key_env = "OPENROUTER_API_KEY"' in data
    assert 'default_tier = "c2"' in data
    assert 'model = "anthropic/claude-sonnet-5.5"' in data


def test_interactive_onboard_migration_defaults_to_all_sources_and_keeps_imported_provider(
    tmp_path, monkeypatch
):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-imported-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: calls.append("start gate"))
    detected = [
        flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw"),
        flow.DetectedMigrationSource("hermes", tmp_path / ".hermes"),
    ]
    monkeypatch.setattr(flow, "detect_default_sources", lambda: detected)

    calls: list[str] = []
    batches: list[tuple[tuple[str, ...], bool, bool]] = []

    def fake_run_migration_batch(_detected, selected, options):
        batches.append((tuple(selected), options.apply, options.migrate_secrets))
        if options.apply:
            target.write_text(
                "\n".join(
                    [
                        "[llm]",
                        'provider = "openrouter"',
                        'model = "anthropic/claude-sonnet-4.5"',
                        'api_key_env = "OPENROUTER_API_KEY"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
        return flow.MigrationBatchResult(
            selected=tuple(selected),
            apply=options.apply,
            reports={
                name: {
                    "output_dir": str(tmp_path / "reports" / name),
                    "items": [
                        {
                            "kind": "config",
                            "status": "applied" if options.apply else "planned",
                        }
                    ],
                }
                for name in selected
            },
        )

    monkeypatch.setattr(flow, "run_migration_batch", fake_run_migration_batch)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Choice:
        def __init__(self, title, value, checked=False, description=None):
            self.title = title
            self.value = value
            self.checked = checked
            self.description = description

    class _Questionary(types.SimpleNamespace):
        Choice = _Choice

        def checkbox(self, message: str, choices, **kwargs):
            calls.append(message)
            assert message == "Select sources to import"
            assert kwargs.get("instruction") == ("Space select | Enter continue | A toggle all")
            assert [choice.value for choice in choices] == ["openclaw", "hermes"]
            assert [choice.title for choice in choices] == ["OpenClaw", "Hermes Agent"]
            assert [choice.description for choice in choices] == [
                str(tmp_path / ".openclaw"),
                str(tmp_path / ".hermes"),
            ]
            assert all(choice.checked for choice in choices)
            return _Answer([choice.value for choice in choices])

        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Review migration options now?":
                assert kwargs.get("default") is True
                return _Answer(True)
            if message == "Import saved API keys/tokens from detected legacy .env files?":
                assert kwargs.get("default") is False
                return _Answer(False)
            if message == "Apply this migration now?":
                assert kwargs.get("default") is True
                return _Answer(True)
            if message == "Use imported provider credentials?":
                assert kwargs.get("default") is True
                return _Answer(True)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
                "Enable image generation now?",
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def select(self, message: str, **_kwargs):
            calls.append(message)
            if message == "Router mode":
                return _Answer("Pilot Router")
            if message == "Default text model":
                return _Answer(_kwargs.get("default"))
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected password prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert batches == [
        (("openclaw", "hermes"), False, False),
        (("openclaw", "hermes"), True, False),
    ]
    assert "Choose the primary LLM provider" not in calls
    assert "Router mode" in calls
    data = tomllib.loads(target.read_text())
    assert data["llm"]["provider"] == "openrouter"
    assert data["llm"]["api_key_env"] == "OPENROUTER_API_KEY"
    assert data["llm"]["model"] == "anthropic/claude-haiku-5.5"
    assert data["agentos_router"]["enabled"] is True
    assert data["agentos_router"]["tier_profile"] == "openrouter"
    assert "api_key" not in data["llm"]


def test_interactive_onboard_imported_provider_prefers_inline_key_over_env(tmp_path, monkeypatch):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: None)
    monkeypatch.setattr(
        flow,
        "detect_default_sources",
        lambda: [flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw")],
    )

    calls: list[str] = []

    def fake_run_migration_batch(_detected, selected, options):
        if options.apply:
            target.write_text(
                "\n".join(
                    [
                        "[llm]",
                        'provider = "openrouter"',
                        'model = "anthropic/claude-sonnet-4.5"',
                        'api_key = "sk-imported"',
                        'api_key_env = "OPENROUTER_API_KEY"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
        return flow.MigrationBatchResult(
            selected=tuple(selected),
            apply=options.apply,
            reports={
                "openclaw": {
                    "output_dir": str(tmp_path / "reports" / "openclaw"),
                    "items": [{"kind": "config", "status": "planned"}],
                }
            },
        )

    monkeypatch.setattr(flow, "run_migration_batch", fake_run_migration_batch)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Review migration options now?":
                return _Answer(True)
            if message == "Import saved API keys/tokens from detected legacy .env files?":
                return _Answer(True)
            if message == "Apply this migration now?":
                return _Answer(True)
            if message == "Use imported provider credentials?":
                return _Answer(True)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
                "Enable image generation now?",
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Router mode":
                return _Answer("Pilot Router")
            if message == "Default text model":
                return _Answer(kwargs.get("default"))
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected password prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert "Choose the primary LLM provider" not in calls
    data = tomllib.loads(target.read_text())
    assert data["llm"]["provider"] == "openrouter"
    assert data["llm"]["api_key"] == "sk-imported"
    assert data["llm"].get("api_key_env", "") == ""
    assert data["llm"]["model"] == "anthropic/claude-haiku-5.5"


def test_interactive_onboard_imported_provider_finalize_error_continues_setup(
    tmp_path, monkeypatch
):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    console_output = StringIO()
    monkeypatch.setattr(
        flow,
        "console",
        Console(file=console_output, force_terminal=False, highlight=False),
    )
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: None)
    monkeypatch.setattr(
        flow,
        "detect_default_sources",
        lambda: [flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw")],
    )
    monkeypatch.setattr(
        flow,
        "_use_imported_provider_credentials_with_router_defaults",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("bad imported provider")),
    )

    calls: list[str] = []

    def fake_run_migration_batch(_detected, selected, options):
        if options.apply:
            target.write_text(
                "\n".join(
                    [
                        "[llm]",
                        'provider = "openrouter"',
                        'model = "anthropic/claude-sonnet-4.5"',
                        'api_key_env = "OPENROUTER_API_KEY"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
        return flow.MigrationBatchResult(
            selected=tuple(selected),
            apply=options.apply,
            reports={
                "openclaw": {
                    "output_dir": str(tmp_path / "reports" / "openclaw"),
                    "items": [{"kind": "config", "status": "planned"}],
                }
            },
        )

    monkeypatch.setattr(flow, "run_migration_batch", fake_run_migration_batch)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Review migration options now?":
                return _Answer(True)
            if message == "Import saved API keys/tokens from detected legacy .env files?":
                return _Answer(False)
            if message == "Apply this migration now?":
                return _Answer(True)
            if message == "Use imported provider credentials?":
                return _Answer(True)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
                "Enable image generation now?",
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Choose the primary LLM provider":
                return _Answer("openrouter (OpenRouter)")
            if message == "LLM API key source":
                return _Answer("Use environment variable OPENROUTER_API_KEY")
            if message == "Router mode":
                return _Answer("Pilot Router")
            if message == "Default text model":
                return _Answer(kwargs.get("default"))
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected password prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert "Choose the primary LLM provider" in calls
    out = console_output.getvalue()
    assert "Imported provider settings could not be finalized" in out
    assert "Continue provider setup to finish onboarding" in out
    data = tomllib.loads(target.read_text())
    assert data["llm"]["provider"] == "openrouter"
    assert data["llm"]["api_key_env"] == "OPENROUTER_API_KEY"
    assert data["llm"]["model"] == "anthropic/claude-haiku-5.5"


def test_onboard_migration_selection_summary_lists_checked_sources(tmp_path, monkeypatch):
    from agentos.onboarding import flow

    console_output = StringIO()
    monkeypatch.setattr(
        flow,
        "console",
        Console(file=console_output, force_terminal=False, highlight=False),
    )

    detected = [
        flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw"),
        flow.DetectedMigrationSource("hermes", tmp_path / ".hermes"),
    ]

    flow._print_selected_migration_sources(detected, ["openclaw", "hermes"])

    out = console_output.getvalue()
    assert "Selected migration sources" in out
    assert "☑ OpenClaw" in out
    assert "☑ Hermes Agent" in out
    unwrapped_out = out.replace("\n", "")
    assert str(tmp_path / ".openclaw") in unwrapped_out
    assert str(tmp_path / ".hermes") in unwrapped_out


def test_onboard_migration_source_prompt_uses_clear_continue_language(tmp_path):
    from agentos.onboarding import flow

    captured: dict[str, object] = {}

    class _Answer:
        def ask(self):
            return ["openclaw", "hermes"]

    class _Choice:
        def __init__(self, title, value, checked=False, description=None):
            self.title = title
            self.value = value
            self.checked = checked
            self.description = description

    class _Questionary:
        Choice = _Choice

        def checkbox(self, message: str, **kwargs):
            captured["message"] = message
            captured["instruction"] = kwargs.get("instruction")
            return _Answer()

    selected = flow._ask_migration_sources(
        _Questionary(),
        [
            flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw"),
            flow.DetectedMigrationSource("hermes", tmp_path / ".hermes"),
        ],
    )

    assert selected == ["openclaw", "hermes"]
    assert captured == {
        "message": "Select sources to import",
        "instruction": "Space select | Enter continue | A toggle all",
    }


def test_onboard_migration_preview_hides_unwritten_report_path(tmp_path, monkeypatch):
    from agentos.onboarding import flow

    console_output = StringIO()
    monkeypatch.setattr(
        flow,
        "console",
        Console(file=console_output, force_terminal=False, highlight=False),
    )
    missing_report_dir = tmp_path / "dry-run-report"

    flow._print_migration_summary(
        flow.MigrationBatchResult(
            selected=("openclaw",),
            apply=False,
            reports={
                "openclaw": {
                    "output_dir": str(missing_report_dir),
                    "items": [{"kind": "config", "status": "planned"}],
                }
            },
        ),
        title="Migration preview",
    )

    out = console_output.getvalue()
    assert "Migration preview" in out
    assert "planned=1" in out
    assert str(missing_report_dir) not in out


def test_interactive_onboard_migration_preview_failure_continues_provider_setup(
    tmp_path, monkeypatch
):
    import sys
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: calls.append("start gate"))
    detected = [flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw")]
    monkeypatch.setattr(flow, "detect_default_sources", lambda: detected)

    calls: list[str] = []
    batches: list[tuple[tuple[str, ...], bool]] = []

    def fake_run_migration_batch(_detected, selected, options):
        batches.append((tuple(selected), options.apply))
        return flow.MigrationBatchResult(
            selected=tuple(selected),
            apply=options.apply,
            reports={
                "openclaw": {
                    "output_dir": str(tmp_path / "reports" / "openclaw"),
                    "items": [{"kind": "source", "status": "error", "reason": "bad source"}],
                }
            },
        )

    monkeypatch.setattr(flow, "run_migration_batch", fake_run_migration_batch)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Review migration options now?":
                assert kwargs.get("default") is True
                return _Answer(True)
            if message == "Import saved API keys/tokens from detected legacy .env files?":
                assert kwargs.get("default") is False
                return _Answer(False)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
                "Enable image generation now?",
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Choose the primary LLM provider":
                return _Answer("openrouter (OpenRouter)")
            if message == "LLM API key source":
                return _Answer("Use environment variable OPENROUTER_API_KEY")
            if message == "Router mode":
                return _Answer("Pilot Router")
            if message == "Default text model":
                return _Answer(kwargs.get("default"))
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected password prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert batches == [(("openclaw",), False)]
    assert "Apply this migration now?" not in calls
    assert "Choose the primary LLM provider" in calls
    data = target.read_text()
    assert 'provider = "openrouter"' in data
    assert 'api_key_env = "OPENROUTER_API_KEY"' in data


def test_interactive_onboard_migration_prompts_for_missing_imported_provider_key(
    tmp_path, monkeypatch
):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.delenv("IMPORTED_OPENROUTER_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: calls.append("start gate"))
    detected = [flow.DetectedMigrationSource("openclaw", tmp_path / ".openclaw")]
    monkeypatch.setattr(flow, "detect_default_sources", lambda: detected)

    calls: list[str] = []

    def fake_run_migration_batch(_detected, selected, options):
        if options.apply:
            target.write_text(
                "\n".join(
                    [
                        "[llm]",
                        'provider = "openrouter"',
                        'model = "anthropic/claude-sonnet-4.5"',
                        'api_key_env = "IMPORTED_OPENROUTER_KEY"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
        return flow.MigrationBatchResult(
            selected=tuple(selected),
            apply=options.apply,
            reports={
                "openclaw": {
                    "output_dir": str(tmp_path / "reports" / "openclaw"),
                    "items": [{"kind": "config", "status": "planned"}],
                }
            },
        )

    monkeypatch.setattr(flow, "run_migration_batch", fake_run_migration_batch)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Review migration options now?":
                return _Answer(True)
            if message == "Import saved API keys/tokens from detected legacy .env files?":
                assert kwargs.get("default") is False
                return _Answer(False)
            if message == "Apply this migration now?":
                return _Answer(True)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
                "Enable image generation now?",
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "LLM API key source":
                assert "Use environment variable IMPORTED_OPENROUTER_KEY" in kwargs.get(
                    "choices", []
                )
                assert "Use environment variable OPENROUTER_API_KEY" in kwargs.get("choices", [])
                assert kwargs.get("default") == "Paste API key now"
                return _Answer("Paste API key now")
            if message == "Router mode":
                return _Answer("Pilot Router")
            if message == "Default text model":
                return _Answer(kwargs.get("default"))
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def password(self, message: str, **_kwargs):
            calls.append(message)
            if message == "API key":
                return _Answer("sk-new")
            raise AssertionError(f"unexpected password prompt: {message}")

        def text(self, message: str, **_kwargs):
            calls.append(message)
            raise AssertionError(f"unexpected text prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert "Choose the primary LLM provider" not in calls
    assert "Router mode" in calls
    data = tomllib.loads(target.read_text())
    assert data["llm"]["provider"] == "openrouter"
    assert data["llm"]["api_key"] == "sk-new"
    assert data["llm"]["model"] == "anthropic/claude-haiku-5.5"


def test_interactive_onboard_can_enable_image_generation(tmp_path, monkeypatch):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-image-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: None)
    monkeypatch.setattr(flow, "detect_default_sources", lambda: [])

    calls: list[str] = []

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Choose the primary LLM provider":
                return _Answer("openrouter (OpenRouter)")
            if message == "LLM API key source":
                assert kwargs.get("default") == (
                    "Use environment variable OPENROUTER_API_KEY (detected)"
                )
                return _Answer("Use environment variable OPENROUTER_API_KEY (detected)")
            if message == "Router mode":
                return _Answer("Pilot Router")
            if message == "Default text model":
                return _Answer(kwargs.get("default"))
            if message == "Router judge model":
                return _Answer("Auto (recommended)")
            if message == "Image generation provider":
                assert kwargs.get("default") == "openrouter (OpenRouter Images)"
                return _Answer("openrouter (OpenRouter Images)")
            if message == "Image API key source":
                assert "Use environment variable OPENROUTER_API_KEY" in kwargs.get("choices", [])
                assert "Reuse matching LLM provider key" not in kwargs.get("choices", [])
                assert kwargs.get("default") == "Use environment variable OPENROUTER_API_KEY"
                return _Answer("Use environment variable OPENROUTER_API_KEY")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            calls.append(message)
            if message == "Primary image model":
                return _Answer(kwargs.get("default"))
            if message == "Image base URL":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            if message == "API key":
                return _Answer("sk-llm")
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            calls.append(message)
            if message == "Edit router tier models now?":
                return _Answer(False)
            if message in {
                "Configure a messaging channel now?",
                "Configure web search now?",
            }:
                return _Answer(False)
            if message == "Enable image generation now?":
                return _Answer(True)
            if message == "Image generation enabled?":
                return _Answer(True)
            raise AssertionError(f"unexpected confirm prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions())

    assert calls.index("Enable image generation now?") > calls.index("Configure web search now?")
    data = tomllib.loads(target.read_text())
    assert data["image_generation"]["enabled"] is True
    assert data["image_generation"]["primary"] == "openrouter/google/gemini-3.1-flash-image-preview"


def test_onboard_if_needed_core_ready_repairs_memory_embedding_without_provider_setup(
    tmp_path,
    monkeypatch,
):
    import sys
    import tomllib
    import types

    from agentos.gateway.config import (
        GatewayConfig,
        LlmProviderConfig,
        MemoryEmbeddingConfig,
    )
    from agentos.onboarding import flow
    from agentos.onboarding.config_store import persist_config

    target = tmp_path / "c.toml"
    cfg = GatewayConfig(config_path=str(target))
    cfg.llm = LlmProviderConfig(
        provider="openrouter",
        model="deepseek/deepseek-v4-flash",
        api_key="sk-core",
    )
    cfg.memory.embedding = MemoryEmbeddingConfig(provider="openai")
    persist_config(cfg, path=target, backup=False)

    calls: list[str] = []
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-memory-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    monkeypatch.setattr(flow, "_wait_for_setup_start", lambda: calls.append("start gate"))
    monkeypatch.setattr(flow, "detect_default_sources", lambda: [])

    banner_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        flow,
        "setup_cockpit_panel",
        lambda *, title, subtitle, steps, config_path=None: (
            banner_calls.append((title, subtitle)) or title
        ),
    )

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Configure memory embeddings now?":
                assert kwargs.get("default") is True
                return _Answer(True)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Memory embedding provider":
                return _Answer("openai (OpenAI)")
            if message == "Memory API key source":
                assert "Use environment variable OPENAI_API_KEY (detected)" in kwargs.get(
                    "choices", []
                )
                return _Answer("Use environment variable OPENAI_API_KEY (detected)")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            calls.append(message)
            if message == "Memory embedding model":
                return _Answer(kwargs.get("default"))
            if message == "Memory embedding base URL":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_onboard(flow.OnboardOptions(if_needed=True))

    assert "Choose the primary LLM provider" not in calls
    assert calls.index("Configure memory embeddings now?") < calls.index(
        "Memory embedding provider"
    )
    assert banner_calls == [
        (
            "Onboarding cockpit",
            "Build a usable agent runtime: model routing first, channels and tools next.",
        )
    ]
    data = tomllib.loads(target.read_text())
    assert data["memory"]["embedding"]["provider"] == "openai"
    assert data["memory"]["embedding"]["remote"]["api_key_env"] == "OPENAI_API_KEY"
    assert "api_key" not in data["memory"]["embedding"]["remote"]


def test_interactive_configure_image_generation_persists(tmp_path, monkeypatch):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-image-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    calls: list[str] = []

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            calls.append(message)
            if message == "Image generation provider":
                return _Answer("openai (OpenAI Images)")
            if message == "Image API key source":
                return _Answer("Use environment variable OPENAI_API_KEY")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            calls.append(message)
            if message == "Primary image model":
                return _Answer(kwargs.get("default"))
            if message == "Image base URL":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **kwargs):
            calls.append(message)
            if message == "Image generation enabled?":
                assert kwargs.get("default") is True
                return _Answer(True)
            raise AssertionError(f"unexpected confirm prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_configure("image-generation")

    assert calls == [
        "Image generation provider",
        "Primary image model",
        "Image API key source",
        "Image base URL",
        "Image generation enabled?",
    ]
    data = tomllib.loads(target.read_text())
    assert data["image_generation"]["enabled"] is True
    assert data["image_generation"]["primary"] == "openai/gpt-image-1"


def test_interactive_configure_image_generation_uses_explicit_config_path(
    tmp_path,
    monkeypatch,
):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    default_target = tmp_path / "default.toml"
    target = tmp_path / "custom.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(default_target))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-image-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            if message == "Image generation provider":
                return _Answer("openai (OpenAI Images)")
            if message == "Image API key source":
                return _Answer("Use environment variable OPENAI_API_KEY")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            if message == "Primary image model":
                return _Answer(kwargs.get("default"))
            if message == "Image base URL":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **kwargs):
            if message == "Image generation enabled?":
                assert kwargs.get("default") is True
                return _Answer(True)
            raise AssertionError(f"unexpected confirm prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_configure("image-generation", config_path=target)

    data = tomllib.loads(target.read_text())
    assert data["image_generation"]["enabled"] is True
    assert data["image_generation"]["providers"]["openai"]["api_key_env"] == "OPENAI_API_KEY"
    assert not default_target.exists()


def test_router_tier_overrides_edit_only_selected_tiers():
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding.flow import _router_tier_overrides

    calls: list[str] = []
    selections = iter(["Route c2", "Done"])

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            calls.append(message)
            assert message == "Tier to edit"
            assert kwargs.get("choices") == [
                "Done",
                "Route c0",
                "Route c1",
                "Route c2",
                "Route c3",
                "Image model",
            ]
            return _Answer(next(selections))

        def text(self, message: str, **kwargs):
            calls.append(message)
            if message == "c2 provider":
                assert kwargs.get("default") == "openrouter"
                return _Answer("openrouter")
            if message == "c2 model":
                assert kwargs.get("default") == "anthropic/claude-sonnet-5.5"
                return _Answer("custom/reasoner")
            raise AssertionError(f"unexpected text prompt: {message}")

    overrides = _router_tier_overrides(_Questionary(), GatewayConfig())

    assert calls == ["Tier to edit", "c2 provider", "c2 model", "Tier to edit"]
    assert overrides == {"c2": {"provider": "openrouter", "model": "custom/reasoner"}}


def test_interactive_channel_add_uses_explicit_config_path(tmp_path, monkeypatch):
    import sys
    import types

    from agentos.onboarding import flow

    default_target = tmp_path / "default.toml"
    target = tmp_path / "custom.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(default_target))
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            if message == "Channel type":
                return _Answer("slack")
            if message == "Connection mode":
                return _Answer("webhook")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            if message == "Channel name":
                return _Answer("slack-main")
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            if message == "Bot token (xoxb-...)":
                return _Answer("xoxb-test")
            if message == "Signing secret":
                return _Answer("signing-secret")
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def checkbox(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected checkbox prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_channel_add(None, config_path=target)

    data = target.read_text()
    assert 'type = "slack"' in data
    assert 'connection_mode = "webhook"' in data
    assert 'signing_secret = "signing-secret"' in data
    assert not default_target.exists()


def test_interactive_slack_channel_add_can_select_socket_mode(tmp_path, monkeypatch):
    import sys
    import types

    from agentos.onboarding import flow

    target = tmp_path / "socket.toml"
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            if message == "Channel type":
                return _Answer("slack")
            if message == "Connection mode":
                return _Answer("socket")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            if message == "Channel name":
                return _Answer("slack-socket")
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            if message == "Bot token (xoxb-...)":
                return _Answer("xoxb-test")
            if message == "App-level token (xapp-...)":
                return _Answer("xapp-test")
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def checkbox(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected checkbox prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_channel_add(None, config_path=target)

    data = target.read_text()
    assert 'type = "slack"' in data
    assert 'connection_mode = "socket"' in data
    assert 'app_token = "xapp-test"' in data
    assert "signing_secret" not in data


def test_optional_onboarding_section_receives_explicit_config_path(tmp_path):
    from agentos.onboarding import flow

    target = tmp_path / "custom.toml"
    seen = {}

    def runner(*, config_path=None):
        seen["config_path"] = config_path

    flow._run_optional_section(
        section="search",
        label="search",
        runner=runner,
        config_path=target,
    )

    assert seen["config_path"] == target


def test_channel_saved_output_separates_configured_from_connected(monkeypatch):
    from agentos.onboarding import flow
    from agentos.onboarding.flow import _print_channel_saved

    console_output = StringIO()
    monkeypatch.setattr(
        flow,
        "console",
        Console(file=console_output, force_terminal=False, highlight=False),
    )

    _print_channel_saved("discord")

    out = console_output.getvalue()
    assert "configured, not connected yet" in out
    assert "Restart the gateway process" in out
    assert "agentos channels status discord --json" in out


def test_search_provider_key_defaults_to_pasted_key_with_brave_hint(monkeypatch):
    from agentos.onboarding.flow import _ask_search_fields
    from agentos.onboarding.search_specs import get_search_provider_setup_spec

    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            if message == "Search fallback policy":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected select prompt: {message}")

        def confirm(self, message: str, **kwargs):
            if message == "Use environment proxy for search?":
                return _Answer(False)
            if message == (
                "Enable search diagnostics? Include provider attempt/error details "
                "for troubleshooting?"
            ):
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def password(self, message: str, **_kwargs):
            assert message == (
                "Brave Search API key "
                "(create one at https://api-dashboard.search.brave.com/app/keys)"
            )
            return _Answer("brave-secret")

        def text(self, message: str, **kwargs):
            if message == "Max search results":
                return _Answer(kwargs.get("default"))
            if message == "Search HTTP proxy":
                return _Answer("")
            raise AssertionError(f"unexpected text prompt: {message}")

    answers = _ask_search_fields(
        _Questionary(),
        get_search_provider_setup_spec("brave"),
    )

    assert answers["api_key"] == "brave-secret"
    assert answers["api_key_env"] == ""


def test_search_provider_detected_env_prefers_env_but_can_use_manual_key(monkeypatch):
    from agentos.onboarding.flow import _ask_search_fields
    from agentos.onboarding.search_specs import get_search_provider_setup_spec

    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "from-env")

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            if message == "Search fallback policy":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected select prompt: {message}")

        def confirm(self, message: str, **kwargs):
            if message == "Use BRAVE_SEARCH_API_KEY from environment?":
                assert kwargs.get("default") is True
                return _Answer(False)
            if message == "Use environment proxy for search?":
                return _Answer(False)
            if message == (
                "Enable search diagnostics? Include provider attempt/error details "
                "for troubleshooting?"
            ):
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def password(self, message: str, **_kwargs):
            assert message == (
                "Brave Search API key "
                "(create one at https://api-dashboard.search.brave.com/app/keys)"
            )
            return _Answer("manual-brave-secret")

        def text(self, message: str, **kwargs):
            if message == "Max search results":
                return _Answer(kwargs.get("default"))
            if message == "Search HTTP proxy":
                return _Answer("")
            raise AssertionError(f"unexpected text prompt: {message}")

    answers = _ask_search_fields(
        _Questionary(),
        get_search_provider_setup_spec("brave"),
    )

    assert answers["api_key"] == "manual-brave-secret"
    assert answers["api_key_env"] == ""


def test_search_provider_can_use_detected_env_when_requested(monkeypatch):
    from agentos.onboarding.flow import _ask_search_fields
    from agentos.onboarding.search_specs import get_search_provider_setup_spec

    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "from-env")

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            if message == "Search fallback policy":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected select prompt: {message}")

        def confirm(self, message: str, **kwargs):
            if message == "Use BRAVE_SEARCH_API_KEY from environment?":
                assert kwargs.get("default") is True
                return _Answer(True)
            if message == "Use environment proxy for search?":
                return _Answer(False)
            if message == (
                "Enable search diagnostics? Include provider attempt/error details "
                "for troubleshooting?"
            ):
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

        def text(self, message: str, **kwargs):
            if message == "Max search results":
                return _Answer(kwargs.get("default"))
            if message == "Search HTTP proxy":
                return _Answer("")
            raise AssertionError(f"unexpected text prompt: {message}")

    answers = _ask_search_fields(
        _Questionary(),
        get_search_provider_setup_spec("brave"),
    )

    assert answers["api_key"] == ""
    assert answers["api_key_env"] == "BRAVE_SEARCH_API_KEY"


def test_search_fallback_choice_names_duckduckgo_and_persists_value(monkeypatch):
    from agentos.onboarding.flow import _ask_search_fields
    from agentos.onboarding.search_specs import get_search_provider_setup_spec

    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            if message == "Search fallback policy":
                choices = kwargs.get("choices")
                assert choices == [
                    "off - no fallback; surface the original provider error",
                    "network - retry with DuckDuckGo on timeout/network errors",
                ]
                assert kwargs.get("default") == choices[0]
                return _Answer(choices[1])
            raise AssertionError(f"unexpected select prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            if message == "Use environment proxy for search?":
                return _Answer(False)
            if message == (
                "Enable search diagnostics? Include provider attempt/error details "
                "for troubleshooting?"
            ):
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def password(self, message: str, **_kwargs):
            return _Answer("brave-secret")

        def text(self, message: str, **kwargs):
            if message == "Max search results":
                return _Answer(kwargs.get("default"))
            if message == "Search HTTP proxy":
                return _Answer("")
            raise AssertionError(f"unexpected text prompt: {message}")

    answers = _ask_search_fields(
        _Questionary(),
        get_search_provider_setup_spec("brave"),
    )

    assert answers["fallback_policy"] == "network"


def test_search_provider_can_use_masked_api_key_prompt(monkeypatch):
    from agentos.onboarding.flow import _ask_search_fields
    from agentos.onboarding.search_specs import get_search_provider_setup_spec

    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary:
        def select(self, message: str, **kwargs):
            if message == "Search fallback policy":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected select prompt: {message}")

        def password(self, message: str, **_kwargs):
            assert message == (
                "Brave Search API key "
                "(create one at https://api-dashboard.search.brave.com/app/keys)"
            )
            return _Answer("brave-secret")

        def text(self, message: str, **kwargs):
            if message == "Max search results":
                return _Answer(kwargs.get("default"))
            if message == "Search HTTP proxy":
                return _Answer("")
            raise AssertionError(f"unexpected text prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            if message == "Use environment proxy for search?":
                return _Answer(False)
            if message == (
                "Enable search diagnostics? Include provider attempt/error details "
                "for troubleshooting?"
            ):
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

    answers = _ask_search_fields(
        _Questionary(),
        get_search_provider_setup_spec("brave"),
    )

    assert answers["api_key"] == "brave-secret"
    assert answers["api_key_env"] == ""


def test_noninteractive_provider_configure_writes_config(tmp_path, monkeypatch):
    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    from agentos.onboarding.flow import run_noninteractive_provider_configure

    result = run_noninteractive_provider_configure(
        "openrouter",
        {"model": "deepseek/deepseek-v4-flash", "api_key": "sk"},
    )
    assert result.path == target
    assert "openrouter" in target.read_text()


def test_noninteractive_channel_add_writes_config(tmp_path, monkeypatch):
    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    from agentos.onboarding.flow import run_noninteractive_channel_add

    result = run_noninteractive_channel_add(
        "slack",
        {"name": "w", "token": "x", "signing_secret": "ss"},
    )
    assert result.path == target
    assert "slack" in target.read_text()


def test_interactive_configure_search_uses_explicit_config_path(tmp_path, monkeypatch):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    default_target = tmp_path / "default.toml"
    target = tmp_path / "custom.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(default_target))
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            if message == "Search provider":
                return _Answer("duckduckgo (DuckDuckGo)")
            if message == "Search fallback policy":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            if message == "Max search results":
                return _Answer("7")
            if message == "Search HTTP proxy":
                return _Answer("")
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            if message in {
                "Use environment proxy for search?",
                flow._SEARCH_DIAGNOSTICS_PROMPT,
            }:
                return _Answer(False)
            raise AssertionError(f"unexpected confirm prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_configure("search", config_path=target)

    data = tomllib.loads(target.read_text())
    assert data["search_provider"] == "duckduckgo"
    assert data["search_max_results"] == 7
    assert not default_target.exists()


def test_interactive_configure_memory_embedding_is_in_section_menu(
    tmp_path,
    monkeypatch,
):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-memory-env")
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            if message == "Section":
                assert "memory-embedding" in kwargs["choices"]
                return _Answer("memory-embedding")
            if message == "Memory embedding provider":
                return _Answer("openai (OpenAI)")
            if message == "Memory API key source":
                return _Answer("Use environment variable OPENAI_API_KEY")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **kwargs):
            if message == "Memory embedding model":
                return _Answer("text-embedding-3-small")
            if message == "Memory embedding base URL":
                return _Answer(kwargs.get("default"))
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_configure(config_path=target)

    data = tomllib.loads(target.read_text())
    remote = data["memory"]["embedding"]["remote"]
    assert data["memory"]["embedding"]["provider"] == "openai"
    assert remote["api_key_env"] == "OPENAI_API_KEY"
    assert "api_key" not in remote


def test_interactive_memory_embedding_configure_without_tty_prints_hint(
    tmp_path,
    monkeypatch,
    capsys,
):
    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    monkeypatch.setattr(flow, "_is_tty", lambda: False)

    result = flow.run_interactive_memory_embedding_configure(config_path=target)

    assert result.warnings == ["tty_required"]
    assert not target.exists()
    out = capsys.readouterr().out
    assert "Headless memory embedding:" in out
    assert "agentos onboard configure memory-embedding --config" in out


def test_interactive_configure_provider_accepts_singular_section_alias(
    tmp_path,
    monkeypatch,
):
    from agentos.onboarding import flow
    from agentos.onboarding.config_store import PersistResult

    target = tmp_path / "custom.toml"
    seen = {}
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    def fake_run_interactive_onboard(options):
        seen["config_path"] = options.config_path
        return PersistResult(
            path=target,
            backup_path=None,
            restart_required=False,
            warnings=[],
        )

    monkeypatch.setattr(flow, "run_interactive_onboard", fake_run_interactive_onboard)

    result = flow.run_interactive_configure("provider", config_path=target)

    assert result is not None
    assert seen["config_path"] == target


def test_interactive_configure_router_persists(tmp_path, monkeypatch):
    import sys
    import tomllib
    import types

    from agentos.onboarding import flow

    target = tmp_path / "c.toml"
    target.write_text(
        '[llm]\nprovider = "openrouter"\nmodel = "deepseek/deepseek-v4-flash"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    class _Answer:
        def __init__(self, value):
            self.value = value

        def ask(self):
            return self.value

    class _Questionary(types.SimpleNamespace):
        def select(self, message: str, **kwargs):
            if message == "Router mode":
                return _Answer("Off")
            raise AssertionError(f"unexpected select prompt: {message}")

        def text(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected text prompt: {message}")

        def password(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected password prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected confirm prompt: {message}")

        def checkbox(self, message: str, **_kwargs):
            raise AssertionError(f"unexpected checkbox prompt: {message}")

    monkeypatch.setitem(sys.modules, "questionary", _Questionary())

    flow.run_interactive_configure("router", config_path=target)

    data = tomllib.loads(target.read_text())
    assert data["agentos_router"]["enabled"] is False


def test_interactive_configure_provider_receives_explicit_config_path(
    tmp_path,
    monkeypatch,
):
    from agentos.onboarding import flow
    from agentos.onboarding.config_store import PersistResult

    target = tmp_path / "custom.toml"
    seen = {}
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    def fake_run_interactive_onboard(options):
        seen["config_path"] = options.config_path
        return PersistResult(
            path=target,
            backup_path=None,
            restart_required=False,
            warnings=[],
        )

    monkeypatch.setattr(flow, "run_interactive_onboard", fake_run_interactive_onboard)

    result = flow.run_interactive_configure("providers", config_path=target)

    assert result is not None
    assert seen["config_path"] == target


def test_interactive_configure_without_tty_does_not_create_config(tmp_path, monkeypatch, capsys):
    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    from agentos.onboarding import flow

    monkeypatch.setattr(flow, "_is_tty", lambda: False)
    result = flow.run_interactive_configure("providers")

    assert result is None
    out = capsys.readouterr().out
    assert "Guided CLI:" in out
    assert "Provider recipes:" in out
    assert "Headless provider:" not in out
    assert "Check status:" in out
    assert not target.exists()


def test_interactive_router_configure_persists_local_judge_endpoint(tmp_path, monkeypatch):
    """Blocker: run_interactive_router_configure must forward the local-endpoint
    judge base_url and api_key from the collected payload to upsert_router.
    Previously only judge_model/judge_provider were forwarded, so a local
    OpenAI-compatible judge (Ollama / LM Studio) persisted judge_model with NO
    judge_base_url and degraded to a broken cross-provider judge every turn."""
    from agentos.onboarding import flow
    from agentos.onboarding.config_store import load_config

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setattr(flow, "_is_tty", lambda: True)

    # The local-endpoint judge payload _ask_local_judge would return.
    def _fake_ask_router_fields(questionary, config, *, provider_id, requested_mode):
        return {
            "mode": "recommended",
            "defaultTier": "c1",
            "judgeModel": "llama3",
            "judgeBaseUrl": "http://localhost:11434/v1",
            "judgeApiKey": "sk-local",
        }

    monkeypatch.setattr(flow, "_ask_router_fields", _fake_ask_router_fields)

    result = flow.run_interactive_router_configure(config_path=str(target))
    assert result is not None

    persisted = load_config(str(target))
    router = persisted.agentos_router
    assert router.judge_model == "llama3"
    assert router.judge_base_url == "http://localhost:11434/v1"
    assert router.judge_api_key == "sk-local"


# --- Jev cloud classifier prompts ------------------------------------------


class _JevAnswer:
    def __init__(self, value):
        self.value = value

    def ask(self):
        return self.value


class _JevQuestionary:
    """Scripted questionary: ``passwords`` and ``confirms`` are consumed in order."""

    def __init__(self, passwords: list[str], confirms: list[bool] | None = None):
        self._passwords = list(passwords)
        self._confirms = list(confirms or [])
        self.password_prompts: list[str] = []
        self.confirm_prompts: list[str] = []

    def password(self, message: str, **_kwargs):
        self.password_prompts.append(message)
        return _JevAnswer(self._passwords.pop(0))

    def confirm(self, message: str, **_kwargs):
        self.confirm_prompts.append(message)
        return _JevAnswer(self._confirms.pop(0))

    def text(self, message: str, **_kwargs):
        raise AssertionError(f"unexpected text prompt: {message}")

    def select(self, message: str, **_kwargs):
        raise AssertionError(f"unexpected select prompt: {message}")


def _jev_console(monkeypatch):
    from agentos.onboarding import flow

    buf = StringIO()
    monkeypatch.setattr(flow, "console", Console(file=buf, width=200, force_terminal=False))
    return buf


def _jev_probe(monkeypatch, results):
    import agentos.agentos_router.jev as jev_mod

    calls: list[dict[str, object]] = []
    queue = list(results)

    def _fake_probe(api_key, **kwargs):
        calls.append({"api_key": api_key, **kwargs})
        return queue.pop(0)

    monkeypatch.setattr(jev_mod, "probe_jev", _fake_probe)
    return calls


def test_ask_router_jev_prints_consent_and_env_state_then_probes_the_entered_key(
    monkeypatch,
):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    buf = _jev_console(monkeypatch)
    calls = _jev_probe(monkeypatch, [None])
    cfg = GatewayConfig(
        llm={"provider": "openrouter", "model": "deepseek/x"},
        agentos_router={"jev": {"base_url": "https://jev.example.test", "model": "jev-x"}},
    )
    q = _JevQuestionary(passwords=["tsk-entered"])

    fields = flow._ask_router_jev(q, cfg)

    assert fields == {"jevApiKey": "tsk-entered"}
    assert calls == [
        {"api_key": "tsk-entered", "base_url": "https://jev.example.test", "model": "jev-x"}
    ]
    out = buf.getvalue()
    assert "Experimental. Sends the current turn text to typesafe.ai." in out
    assert "TYPESAFE_API_KEY" in out
    assert "not set" in out
    assert "tsk-entered" not in out
    assert q.confirm_prompts == []


def test_ask_router_jev_blank_key_uses_the_environment_key(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.setenv("TYPESAFE_API_KEY", "tsk-from-env")
    buf = _jev_console(monkeypatch)
    calls = _jev_probe(monkeypatch, [None])
    cfg = GatewayConfig(llm={"provider": "openrouter", "model": "deepseek/x"})
    q = _JevQuestionary(passwords=[""])

    fields = flow._ask_router_jev(q, cfg)

    # None = "use the env var" (nothing persisted); the env key is still probed.
    assert fields == {"jevApiKey": None}
    assert [c["api_key"] for c in calls] == ["tsk-from-env"]
    out = buf.getvalue()
    assert "TYPESAFE_API_KEY" in out
    assert "tsk-from-env" not in out


def test_ask_router_jev_honours_a_custom_api_key_env(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setenv("MY_TYPESAFE_KEY", "tsk-custom-env")
    buf = _jev_console(monkeypatch)
    calls = _jev_probe(monkeypatch, [None])
    cfg = GatewayConfig(
        llm={"provider": "openrouter", "model": "deepseek/x"},
        agentos_router={"jev": {"api_key_env": "MY_TYPESAFE_KEY"}},
    )

    fields = flow._ask_router_jev(_JevQuestionary(passwords=[""]), cfg)

    assert fields == {"jevApiKey": None}
    assert [c["api_key"] for c in calls] == ["tsk-custom-env"]
    assert "MY_TYPESAFE_KEY" in buf.getvalue()


def test_ask_router_jev_blank_key_without_env_skips_the_probe(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    buf = _jev_console(monkeypatch)
    calls = _jev_probe(monkeypatch, [])
    cfg = GatewayConfig(llm={"provider": "openrouter", "model": "deepseek/x"})

    fields = flow._ask_router_jev(_JevQuestionary(passwords=[""]), cfg)

    assert fields == {"jevApiKey": None}
    assert calls == []
    assert "TYPESAFE_API_KEY" in buf.getvalue()


def test_ask_router_jev_retries_after_a_failed_probe(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    buf = _jev_console(monkeypatch)
    calls = _jev_probe(monkeypatch, ["HTTP 401: invalid api key", None])
    cfg = GatewayConfig(llm={"provider": "openrouter", "model": "deepseek/x"})
    q = _JevQuestionary(passwords=["tsk-bad", "tsk-good"], confirms=[True])

    fields = flow._ask_router_jev(q, cfg)

    assert fields == {"jevApiKey": "tsk-good"}
    assert [c["api_key"] for c in calls] == ["tsk-bad", "tsk-good"]
    out = buf.getvalue()
    assert "HTTP 401: invalid api key" in out
    assert "tsk-bad" not in out
    assert len(q.confirm_prompts) == 1


def test_ask_router_jev_can_keep_a_failing_key_anyway(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    _jev_console(monkeypatch)
    _jev_probe(monkeypatch, ["connection refused"])
    cfg = GatewayConfig(llm={"provider": "openrouter", "model": "deepseek/x"})
    # no retry, but continue anyway
    q = _JevQuestionary(passwords=["tsk-offline"], confirms=[False, True])

    fields = flow._ask_router_jev(q, cfg)

    assert fields == {"jevApiKey": "tsk-offline"}


def test_ask_router_jev_falls_back_to_pilot_when_the_operator_gives_up(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    buf = _jev_console(monkeypatch)
    _jev_probe(monkeypatch, ["connection refused"])
    cfg = GatewayConfig(llm={"provider": "openrouter", "model": "deepseek/x"})
    q = _JevQuestionary(passwords=["tsk-offline"], confirms=[False, False])

    fields = flow._ask_router_jev(q, cfg)

    # The fragment overrides the strategy in _ask_router_fields' payload, and
    # carries no key: nothing unverified is persisted.
    assert fields == {"strategy": "pilot-v1"}
    assert "pilot" in buf.getvalue().lower()


def test_ask_router_fields_asks_jev_only_for_the_jev_choice(monkeypatch):
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    jev_calls: list[object] = []
    monkeypatch.setattr(
        flow,
        "_ask_router_jev",
        lambda questionary, config: jev_calls.append(config) or {"jevApiKey": "tsk-1"},
    )
    monkeypatch.setattr(
        flow,
        "_ask_router_judge",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("judge prompt ran")),
    )
    _jev_console(monkeypatch)
    cfg = GatewayConfig(llm={"provider": "openrouter", "model": "deepseek/x"})

    class _Q:
        def select(self, message: str, **_kwargs):
            if message == "Router mode":
                return _JevAnswer(flow._ROUTER_JEV_LABEL)
            if message == "Default text model":
                return _JevAnswer(flow._TEXT_TIER_LABELS["c1"])
            raise AssertionError(f"unexpected select prompt: {message}")

        def confirm(self, message: str, **_kwargs):
            assert message == "Edit router tier models now?"
            return _JevAnswer(False)

    payload = flow._ask_router_fields(
        _Q(), cfg, provider_id="openrouter", requested_mode="recommended"
    )

    assert payload == {
        "mode": "recommended",
        "strategy": "jev",
        "defaultTier": "c1",
        "jevApiKey": "tsk-1",
    }
    assert len(jev_calls) == 1
    assert getattr(jev_calls[0].agentos_router, "strategy", None) == "jev"


def test_interactive_router_configure_persists_jev_key_and_reads_back_jev(tmp_path, monkeypatch):
    """run_interactive_router_configure must (a) preselect Jev when the persisted
    strategy is jev and (b) forward jevApiKey from the collected payload."""
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow
    from agentos.onboarding.config_store import load_config, persist_config

    target = tmp_path / "c.toml"
    monkeypatch.setenv("AGENTOS_GATEWAY_CONFIG_PATH", str(target))
    monkeypatch.setattr(flow, "_is_tty", lambda: True)
    persist_config(
        GatewayConfig(
            llm={"provider": "openrouter", "model": "deepseek/x"},
            agentos_router={"strategy": "jev"},
        ),
        path=str(target),
        restart_required=False,
    )
    seen: dict[str, str] = {}

    def _fake_ask_router_fields(questionary, config, *, provider_id, requested_mode):
        seen["requested_mode"] = requested_mode
        return {
            "mode": "recommended",
            "strategy": "jev",
            "defaultTier": "c1",
            "jevApiKey": "tsk-cli",
        }

    monkeypatch.setattr(flow, "_ask_router_fields", _fake_ask_router_fields)

    result = flow.run_interactive_router_configure(config_path=str(target))
    assert result is not None

    assert seen["requested_mode"] == "jev"
    router = load_config(str(target)).agentos_router
    assert router.strategy == "jev"
    assert router.jev.api_key == "tsk-cli"


def test_imported_provider_router_defaults_forward_strategy_and_jev_key(monkeypatch):
    """The onboard-flow router sites must forward the selected ``strategy`` and
    ``jevApiKey`` from the collected payload, not only the judge fields —
    otherwise picking Jev (or the LLM judge) in ``agentos onboard`` persists
    the credentials while the strategy silently stays pilot-v1."""
    from agentos.gateway.config import GatewayConfig
    from agentos.onboarding import flow

    def _fake_ask_router_fields(questionary, config, *, provider_id, requested_mode):
        return {
            "mode": "recommended",
            "strategy": "jev",
            "defaultTier": "c1",
            "jevApiKey": "tsk-onboard",
        }

    monkeypatch.setattr(flow, "_ask_router_fields", _fake_ask_router_fields)
    cfg = GatewayConfig(
        llm={"provider": "deepseek", "model": "deepseek-chat", "api_key_env": "DEEPSEEK_API_KEY"}
    )

    out = flow._use_imported_provider_credentials_with_router_defaults(
        object(), cfg, requested_mode="recommended"
    )

    assert out.agentos_router.strategy == "jev"
    assert out.agentos_router.jev.api_key == "tsk-onboard"
