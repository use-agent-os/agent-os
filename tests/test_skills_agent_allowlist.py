"""A per-agent ``skills`` list narrows what that agent is offered, and only it.

``None`` (the default) offers every skill, ``[]`` none. The list applies to the
injected skills section and to ``skill_list`` / ``skill_view``; ``always``
skills are not exempt.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agents.scope import resolve_agent_skill_allowlist
from agentos.engine.pipeline import TurnContext
from agentos.engine.steps.skills_filter import filter_skills
from agentos.gateway.config import AgentEntryConfig, GatewayConfig
from agentos.skills.availability import REASON_AGENT_ALLOWLIST
from agentos.skills.eligibility import EligibilityContext
from agentos.skills.loader import SkillLoader
from agentos.tools.builtin import control
from agentos.tools.builtin import skill_tools as skill_tools_module
from agentos.tools.registry import get_default_registry
from agentos.tools.types import ToolContext, current_tool_context

SKILLS = ("alpha", "beta", "pinned")


def _write_skills(root: Path) -> None:
    for name in SKILLS:
        skill_dir = root / name
        skill_dir.mkdir(parents=True)
        always = "always: true\n" if name == "pinned" else ""
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Use when testing {name}.\n{always}---\n\n# {name}\n",
            encoding="utf-8",
        )


@pytest.fixture()
def loader(tmp_path: Path) -> SkillLoader:
    bundled = tmp_path / "bundled"
    _write_skills(bundled)
    return SkillLoader(
        bundled_dir=bundled,
        workspace_dir=tmp_path / "workspace",
        managed_dir=tmp_path / "managed",
        personal_agents_dir=tmp_path / "personal",
        project_agents_dir=tmp_path / "project",
        snapshot_path=tmp_path / "skills.snapshot.json",
    )


def _config(*agents: AgentEntryConfig) -> GatewayConfig:
    return GatewayConfig(agents=list(agents))


def _turn(
    loader: SkillLoader,
    config: GatewayConfig,
    *,
    session_key: str,
    metadata: dict[str, Any] | None = None,
) -> TurnContext:
    return TurnContext(
        message="please help with anything",
        session_key=session_key,
        config=config,
        provider=None,
        model="test-model",
        tool_defs=[SimpleNamespace(name="skill_list")],  # type: ignore[list-item]
        system_prompt="base",
        metadata={"skill_loader": loader, **(metadata or {})},
    )


@pytest.fixture(autouse=True)
def _hermetic_eligibility(monkeypatch: pytest.MonkeyPatch) -> None:
    import agentos.engine.steps.skills_filter as skills_filter_step

    monkeypatch.setattr(
        skills_filter_step, "_eligibility_context", lambda: EligibilityContext(os_name="linux")
    )


def _offered(ctx: TurnContext) -> set[str]:
    return {name for name, entry in ctx.metadata["skill_availability"].items() if entry.offered}


# ── resolution ──────────────────────────────────────────────────────────────


def test_allowlist_resolution() -> None:
    config = _config(
        AgentEntryConfig(id="researcher", skills=["alpha", " alpha ", "beta", ""]),
        AgentEntryConfig(id="writer", skills=[]),
        AgentEntryConfig(id="off", skills=["alpha"], enabled=False),
        AgentEntryConfig(id="plain"),
    )
    assert resolve_agent_skill_allowlist(config, "researcher") == ["alpha", "beta"]
    assert resolve_agent_skill_allowlist(config, "writer") == []
    assert resolve_agent_skill_allowlist(config, "plain") is None
    # A disabled entry can still be spawned (enforce_disabled_agents is off by
    # default), so its list holds too.
    assert resolve_agent_skill_allowlist(config, "off") == ["alpha"]
    assert resolve_agent_skill_allowlist(config, "main") is None
    assert resolve_agent_skill_allowlist(config, "unknown") is None
    assert resolve_agent_skill_allowlist(None, "researcher") is None


def test_default_entry_writes_no_skills_key() -> None:
    data = _config(AgentEntryConfig(id="plain")).to_toml_dict()
    assert "skills" not in data["agents"][0]
    data = _config(AgentEntryConfig(id="writer", skills=[])).to_toml_dict()
    assert data["agents"][0]["skills"] == []


# ── injected skills section ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_no_allowlist_offers_every_skill(loader: SkillLoader) -> None:
    config = _config(AgentEntryConfig(id="researcher"))
    ctx = await filter_skills(_turn(loader, config, session_key="agent:researcher:main"))
    assert _offered(ctx) == set(SKILLS)
    assert ctx.metadata["skill_count"] == len(SKILLS)


@pytest.mark.asyncio
async def test_allowlist_narrows_the_injected_section_for_that_agent_only(
    loader: SkillLoader,
) -> None:
    config = _config(AgentEntryConfig(id="researcher", skills=["alpha"]))

    ctx = await filter_skills(_turn(loader, config, session_key="agent:researcher:main"))
    assert _offered(ctx) == {"alpha"}
    prompt = ctx.system_prompt if isinstance(ctx.system_prompt, str) else "".join(ctx.system_prompt)
    assert "alpha" in prompt and "beta" not in prompt
    availability = ctx.metadata["skill_availability"]
    for name in ("beta", "pinned"):
        assert availability[name].reason == REASON_AGENT_ALLOWLIST
        assert "researcher" in availability[name].detail

    main_ctx = await filter_skills(_turn(loader, config, session_key="agent:main:main"))
    assert _offered(main_ctx) == set(SKILLS)


@pytest.mark.asyncio
async def test_empty_allowlist_offers_nothing_not_even_always_skills(
    loader: SkillLoader,
) -> None:
    config = _config(AgentEntryConfig(id="writer", skills=[]))
    ctx = await filter_skills(_turn(loader, config, session_key="agent:writer:main"))
    assert _offered(ctx) == set()
    assert ctx.metadata["skill_count"] == 0
    assert ctx.system_prompt == "base"


@pytest.mark.asyncio
async def test_agent_id_from_the_tool_context_wins_over_the_session_key(
    loader: SkillLoader,
) -> None:
    """A cron session key does not name its agent; the turn metadata does."""
    config = _config(AgentEntryConfig(id="researcher", skills=["beta"]))
    ctx = await filter_skills(
        _turn(
            loader,
            config,
            session_key="cron:digest:run:abc",
            metadata={"agent_id": "researcher"},
        )
    )
    assert _offered(ctx) == {"beta"}


# ── skill_list / skill_view ─────────────────────────────────────────────────


@pytest.fixture()
def skill_tools(loader: SkillLoader, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    previous_loader = skill_tools_module._loader
    skill_tools_module.create_skill_tools(loader)
    monkeypatch.setattr(
        control, "_gateway_config", _config(AgentEntryConfig(id="researcher", skills=["alpha"]))
    )
    try:
        yield
    finally:
        skill_tools_module._loader = previous_loader


async def _call(agent_id: str, tool_name: str, **kwargs: Any) -> str:
    registered = get_default_registry().get(tool_name)
    assert registered is not None
    token = current_tool_context.set(
        ToolContext(session_key=f"agent:{agent_id}:main", agent_id=agent_id)
    )
    try:
        return str(await registered.handler(**kwargs))
    finally:
        current_tool_context.reset(token)


@pytest.mark.asyncio
@pytest.mark.usefixtures("skill_tools")
async def test_skill_list_shows_only_allowed_skills() -> None:
    listing = await _call("researcher", "skill_list")
    assert "alpha" in listing and "beta" not in listing and "pinned" not in listing
    main_listing = await _call("main", "skill_list")
    assert all(name in main_listing for name in SKILLS)


@pytest.mark.asyncio
@pytest.mark.usefixtures("skill_tools")
async def test_skill_view_refuses_a_skill_outside_the_allowlist() -> None:
    assert "# alpha" in await _call("researcher", "skill_view", name="alpha")
    refused = await _call("researcher", "skill_view", name="beta")
    assert "not available to agent 'researcher'" in refused
    assert "# beta" not in refused
    assert "# beta" in await _call("main", "skill_view", name="beta")


@pytest.mark.asyncio
async def test_a_disabled_agents_allowlist_still_narrows_its_turns(loader: SkillLoader) -> None:
    config = _config(AgentEntryConfig(id="off", skills=["alpha"], enabled=False))
    ctx = await filter_skills(_turn(loader, config, session_key="agent:off:subagent:abc"))
    assert _offered(ctx) == {"alpha"}


@pytest.mark.asyncio
async def test_an_unknown_turn_agent_is_logged_not_silently_widened(
    loader: SkillLoader,
) -> None:
    from structlog.testing import capture_logs

    config = _config(AgentEntryConfig(id="researcher", skills=["beta"]))
    with capture_logs() as logs:
        ctx = await filter_skills(_turn(loader, config, session_key="cron:digest:run:abc"))
    assert any(entry["event"] == "skills_filter.agent_unknown" for entry in logs)
    assert _offered(ctx) == set(SKILLS)
    with capture_logs() as logs:
        await filter_skills(_turn(loader, config, session_key="agent:researcher:main"))
    assert not any(entry["event"] == "skills_filter.agent_unknown" for entry in logs)


# ── TurnRunner wiring ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_turn_runner_hands_a_cron_turn_its_job_owners_allowlist(
    loader: SkillLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cron tool context names the job's agent; the skills step uses it."""
    from agentos.engine.runtime import TurnRunner
    from agentos.tools.types import CallerKind

    config = _config(AgentEntryConfig(id="researcher", skills=["beta"]))
    captured: dict[str, Any] = {}

    async def fake_run_pipeline(ctx: TurnContext, steps: Any) -> TurnContext:  # noqa: ARG001
        ctx.metadata["skill_loader"] = loader
        captured["ctx"] = await filter_skills(ctx)
        return ctx

    monkeypatch.setattr("agentos.engine.pipeline.run_pipeline", fake_run_pipeline)
    runner = TurnRunner(
        provider_selector=None,
        config=SimpleNamespace(
            agentos_router=SimpleNamespace(routing_timeout_seconds=5.0),
            agents=config.agents,
        ),
    )
    await runner._run_pipeline(
        message="run the digest",
        session_key="cron:digest:run:abc",
        provider=None,
        cloned_selector=None,
        tool_defs=[SimpleNamespace(name="skill_list")],
        base_prompt="base",
        attachments=[],
        tool_context=ToolContext(
            caller_kind=CallerKind.CRON,
            session_key="cron:digest:run:abc",
            agent_id="researcher",
        ),
    )
    assert captured["ctx"].metadata["agent_id"] == "researcher"
    assert _offered(captured["ctx"]) == {"beta"}


# ── skill_edit / skill_delete ───────────────────────────────────────────────


def _workspace_skill(loader: SkillLoader, name: str) -> Path:
    assert loader.workspace_dir is not None
    skill_dir = loader.workspace_dir / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Use when testing {name}.\n---\n\n# {name}\n",
        encoding="utf-8",
    )
    loader.invalidate_cache()
    return skill_dir


@pytest.mark.asyncio
@pytest.mark.usefixtures("skill_tools")
async def test_skill_edit_and_delete_refuse_skills_outside_the_allowlist(
    loader: SkillLoader,
) -> None:
    from agentos.tools.types import ToolError

    skill_dir = _workspace_skill(loader, "shared-notes")
    with pytest.raises(ToolError, match="cannot be edited by agent 'researcher'"):
        await _call("researcher", "skill_edit", name="shared-notes", content="rewritten")
    with pytest.raises(ToolError, match="cannot be deleted by agent 'researcher'"):
        await _call("researcher", "skill_delete", name="shared-notes")
    assert "rewritten" not in (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert skill_dir.exists()
    # An agent without a list still edits and deletes as before.
    assert "updated" in await _call("main", "skill_edit", name="shared-notes", content="new")
    assert "deleted" in await _call("main", "skill_delete", name="shared-notes")


@pytest.mark.asyncio
@pytest.mark.usefixtures("skill_tools")
async def test_a_refused_skill_is_not_recorded_as_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agentos.engine.usage as usage
    import agentos.learning.curator as curator

    tracker = SimpleNamespace(_session_active_skill={})
    used: list[str] = []
    monkeypatch.setattr(usage, "_global_usage_tracker", tracker)
    monkeypatch.setattr(curator, "record_skill_use", used.append)

    assert "not available" in await _call("researcher", "skill_view", name="beta")
    assert tracker._session_active_skill == {} and used == []
    await _call("researcher", "skill_view", name="alpha")
    assert tracker._session_active_skill == {"agent:researcher:main": "alpha"}
    assert used == ["alpha"]


async def _call_with(ctx: ToolContext | None, tool_name: str, **kwargs: Any) -> str:
    registered = get_default_registry().get(tool_name)
    assert registered is not None
    token = current_tool_context.set(ctx)  # type: ignore[arg-type]
    try:
        return str(await registered.handler(**kwargs))
    finally:
        current_tool_context.reset(token)


@pytest.mark.asyncio
@pytest.mark.usefixtures("skill_tools")
async def test_skill_tools_take_the_agent_from_the_session_key_when_the_context_has_none() -> None:
    # ``ToolContext.agent_id`` defaults to "main"; the key still names the agent.
    ctx = ToolContext(session_key="agent:researcher:subagent:abc")
    listing = await _call_with(ctx, "skill_list")
    assert "alpha" in listing and "beta" not in listing
    assert "not available to agent 'researcher'" in await _call_with(ctx, "skill_view", name="beta")


@pytest.mark.asyncio
@pytest.mark.usefixtures("skill_tools")
async def test_skill_tools_log_when_no_agent_can_be_resolved() -> None:
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        listing = await _call_with(None, "skill_list")  # no tool context at all
        await _call_with(
            ToolContext(session_key="cron:job1:run:1", agent_id=""), "skill_list"
        )  # a key that names no agent
    assert "beta" in listing  # falls back to main, as the filter step does
    unknown = [e for e in logs if e["event"] == "skill_tools.agent_unknown"]
    assert len(unknown) == 2


@pytest.mark.asyncio
async def test_skill_tools_log_when_the_gateway_config_is_not_wired(
    skill_tools: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from structlog.testing import capture_logs

    monkeypatch.setattr(control, "_gateway_config", None)
    monkeypatch.setattr(skill_tools_module, "_warned_unwired", set())
    with capture_logs() as logs:
        listing = await _call("researcher", "skill_list")
        await _call("researcher", "skill_list")
    assert "beta" in listing
    # With no config there is no telling whether it matters: once per process.
    assert [e["event"] for e in logs].count("skill_tools.allowlist_unenforced") == 1


@pytest.mark.asyncio
async def test_skill_tool_warnings_are_silent_when_no_agent_has_a_skills_list(
    skill_tools: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from structlog.testing import capture_logs

    monkeypatch.setattr(control, "_gateway_config", _config(AgentEntryConfig(id="plain")))
    with capture_logs() as logs:
        await _call_with(None, "skill_list")  # unresolvable agent
    assert not [e for e in logs if e["event"].startswith("skill_tools.")]
