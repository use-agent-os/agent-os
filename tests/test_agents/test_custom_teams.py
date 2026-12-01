"""Custom agent teams: ``team.create`` with ``roles`` and the ``agent.persona.set`` op."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from agentos.agents import roles as agent_roles
from agentos.agents.registry import AgentRegistry
from agentos.agents.setup_ops import (
    Requester,
    SetupOperationError,
    apply_operations,
    assess_risks,
    operation_summary,
    parse_operations,
    rollback_seeded,
)
from agentos.channels._setup_cards import format_operation_lines
from agentos.gateway.config import GatewayConfig
from agentos.identity.parser import parse_identity

MAIN = Requester(agent_id="main", session_key="agent:main:chat", caller_kind="agent")

#: The demo: a marketing company led by a CMO, in one change.
MARKETING: dict[str, Any] = {
    "op": "team.create",
    "prefix": "acme",
    "roles": [
        {
            "id": "cmo",
            "name": "CMO",
            "description": "Owns the plan and hands out the work",
            "persona": "You are the CMO of Acme. Calm, decisive, brand-first.",
            "model": "openrouter/anthropic/claude-sonnet-5.5",
            "avatar": "📣",
        },
        {
            "id": "researcher",
            "description": "Market and competitor research",
            "skills": ["web-research"],
            "avatar": "https://example.com/researcher.png",
        },
        {"id": "content", "name": "Content writer", "instructions": "Write in plain English."},
        {"id": "designer", "avatar": "avatars/designer.png"},
        {"id": "seo", "name": "SEO", "skills": ["seo-audit", "web-research"]},
        {"id": "reviewer", "persona": "A careful editor who checks every claim."},
    ],
}


async def _apply(
    cfg: GatewayConfig, changes: list[dict[str, Any]], root: Path, *, dry_run: bool = False
) -> tuple[list[dict[str, Any]], list[agent_roles.RoleApplication]]:
    seeded: list[agent_roles.RoleApplication] = []
    registry = AgentRegistry(cfg, persist_changes=False)
    done = await apply_operations(
        registry,
        parse_operations(changes),
        requester=MAIN,
        seeded=seeded,
        dry_run=dry_run,
        workspace_root=root,
    )
    return done, seeded


# ── Parsing ──────────────────────────────────────────────────────────────────


def test_custom_roles_parse_to_their_normalized_form() -> None:
    (op,) = parse_operations([MARKETING])

    assert [role["id"] for role in op["roles"]] == [
        "cmo",
        "researcher",
        "content",
        "designer",
        "seo",
        "reviewer",
    ]
    # A role without a name is named after its id.
    assert op["roles"][1]["name"] == "Researcher"
    assert op["roles"][4]["skills"] == ["seo-audit", "web-research"]
    assert operation_summary(op) == (
        "create team from custom roles acme-cmo, acme-researcher, acme-content, "
        "acme-designer, acme-seo, acme-reviewer"
    )


def test_a_team_of_custom_roles_counts_as_one_change_toward_the_cap() -> None:
    routes = [
        {
            "op": "binding.add",
            "agent_id": "acme-cmo",
            "match": {"channel": "telegram", "peer_kind": "group", "peer_id": str(-100 - n)},
        }
        for n in range(9)
    ]
    twelve = {**MARKETING, "roles": [{"id": f"role{n}"} for n in range(12)]}

    ops = parse_operations([twelve, *routes])

    assert len(ops) == 10
    assert len(ops[0]["roles"]) == 12
    with pytest.raises(SetupOperationError, match="at most 10 changes"):
        parse_operations([twelve, *routes, routes[0]])


def test_thirteen_roles_are_refused() -> None:
    thirteen = {"op": "team.create", "roles": [{"id": f"role{n}"} for n in range(13)]}
    with pytest.raises(SetupOperationError, match="at most 12 roles"):
        parse_operations([thirteen])


@pytest.mark.parametrize("role_id", ["../etc", "a/b", "..", "C:evil", "main", "con", "a" * 41])
def test_a_path_like_or_unsafe_role_id_is_refused(role_id: str) -> None:
    team = {"op": "team.create", "roles": [{"id": "lead"}, {"id": role_id}]}
    with pytest.raises(SetupOperationError, match=r"roles\[2\]\.id"):
        parse_operations([team])


def test_a_persona_over_8_kb_is_refused() -> None:
    team = {"op": "team.create", "roles": [{"id": "lead", "persona": "x" * 8193}, {"id": "b"}]}
    with pytest.raises(SetupOperationError, match=r"roles\[1\]\.persona is 8193 bytes"):
        parse_operations([team])
    # Exactly 8 KB is fine.
    team["roles"][0]["persona"] = "x" * 8192
    assert parse_operations([team])[0]["roles"][0]["persona"] == "x" * 8192


@pytest.mark.parametrize("field", ["persona", "instructions", "description", "name"])
def test_a_credential_in_role_text_is_refused_without_repeating_it(field: str) -> None:
    key = "sk" + "-proj-abcdefghijklmnopqrstuvwx"
    team = {"op": "team.create", "roles": [{"id": "lead", field: f"use {key}"}, {"id": "b"}]}
    with pytest.raises(SetupOperationError, match="looks like it holds a secret") as caught:
        parse_operations([team])
    assert key not in str(caught.value)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"roles": [{"id": "solo"}]}, "at least 2 roles"),
        ({"roles": [{"id": "a"}, {"id": "a"}]}, "repeated: a"),
        ({"roles": [{"id": "a"}, {"id": "b", "tools": ["exec"]}]}, "unsupported field"),
        ({"roles": [{"id": "a"}, {"id": "b"}], "coordinator": "c"}, "not one of the roles"),
        ({"roles": [{"id": "a"}, {"id": "b", "skills": ["../x"]}]}, "not a skill name"),
        ({"roles": [{"id": "a"}, {"id": "b", "model": "a model"}]}, "not a model id"),
        ({"roles": [{"id": "a"}, {"id": "b", "avatar": "http://x/y.png"}]}, "avatar must be"),
        ({"roles": [{"id": "a"}, {"id": "b", "avatar": "../../x.png"}]}, "avatar must be"),
        ({"roles": [{"id": "a"}, {"id": "b", "avatar": "/etc/x.png"}]}, "avatar must be"),
    ],
)
def test_invalid_roles_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(SetupOperationError, match=message):
        parse_operations([{"op": "team.create", **changes}])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"prefix": "p" * 10_000}, "prefix must be at most 40"),
        ({"prefix": "p" * 41, "roles": [{"id": "a"}, {"id": "b"}]}, "prefix must be at most 40"),
        # 40 + "-" + 40 = 81 > 64: each part fits, the id they make does not.
        (
            {"prefix": "p" * 40, "roles": [{"id": "a"}, {"id": "b" * 40}]},
            "at most 64",
        ),
        ({"prefix": "p" * 40, "coordinator": "c" * 65}, "at most 64"),
    ],
)
def test_a_long_prefix_or_team_member_id_is_refused_when_filed(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(SetupOperationError, match=message):
        parse_operations([{"op": "team.create", **changes}])
    # The longest id that fits is fine.
    (op,) = parse_operations(
        [{"op": "team.create", "prefix": "p" * 40, "roles": [{"id": "a"}, {"id": "b" * 23}]}]
    )
    assert op["prefix"] == "p" * 40


@pytest.mark.parametrize(
    "avatar",
    [
        "📣",
        "🛠️",
        "1️⃣",  # keycap 1
        "#️⃣",  # keycap #
        "👍🏽",  # skin tone
        "👩‍💻",  # ZWJ sequence
        "🇫🇷",  # flag
        "©️",
        "‼️",
        "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",  # Scotland
    ],
)
def test_an_emoji_avatar_is_recognised(avatar: str) -> None:
    assert agent_roles.is_emoji_avatar(avatar)
    team = {"op": "team.create", "roles": [{"id": "a", "avatar": avatar}, {"id": "b"}]}
    assert parse_operations([team])[0]["roles"][0]["avatar"] == avatar


@pytest.mark.parametrize(
    "avatar",
    [
        "Привет",  # letters
        "‮‮",  # bidi override
        "📣 é",  # line separator
        "📣\u0085",  # next line (Cc)
        "📣 📣",  # space
        "📣 ",  # no-break space
        "​📣",  # zero-width space (Cf)
        "‍️",  # only joiners
        "1⃣a",  # ASCII letter beside a keycap
        "1",
        "📣" * 9,
        "",
        "📣\U000e0068\U000e0069",  # tags spelling "hi": invisible text, not a flag
        "\U0001f3f4\U000e0067\U000e0062",  # a flag's tags without the cancel tag
        "\u20e3",  # a keycap mark with no base
        "📣\u20e3",  # a keycap mark after a pictograph
        "\ufe0f📣",  # a leading VS16
    ],
)
def test_text_that_is_not_an_emoji_is_not_an_emoji_avatar(avatar: str) -> None:
    assert not agent_roles.is_emoji_avatar(avatar)
    team = {"op": "team.create", "roles": [{"id": "a", "avatar": avatar}, {"id": "b"}]}
    # Trailing whitespace is trimmed before the check, so "📣\u0085" files as "📣".
    if avatar.strip() and not agent_roles.is_emoji_avatar(avatar.strip()):
        with pytest.raises(SetupOperationError, match="avatar must be"):
            parse_operations([team])


def test_identity_md_keeps_the_avatar_on_one_line() -> None:
    text = agent_roles.identity_text(name="Ops", avatar="https://x.example/a.png\nName: evil")
    assert text.splitlines() == [
        "# IDENTITY.md",
        "",
        "Name: Ops",
        "Avatar: https://x.example/a.png Name: evil",
    ]


def test_without_roles_team_create_parses_exactly_as_before() -> None:
    assert parse_operations([{"op": "team.create", "prefix": "editorial"}]) == [
        {"op": "team.create", "prefix": "editorial"}
    ]


# ── Applying a custom team ───────────────────────────────────────────────────


async def test_custom_roles_are_created_with_personas_skills_models_and_avatars(
    tmp_path: Path,
) -> None:
    cfg = GatewayConfig()
    root = tmp_path / "ws"

    done, seeded = await _apply(cfg, [MARKETING], root)

    ids = [
        "acme-cmo",
        "acme-researcher",
        "acme-content",
        "acme-designer",
        "acme-seo",
        "acme-reviewer",
    ]
    assert done == [{"op": "team.create", "agentIds": ids}]
    by_id = {entry.id: entry for entry in cfg.agents}
    assert list(by_id) == ids
    cmo = by_id["acme-cmo"]
    assert cmo.name == "CMO"
    assert cmo.model == "openrouter/anthropic/claude-sonnet-5.5"
    assert cmo.subagents is not None
    assert cmo.subagents.allow_agents == ids[1:]
    assert cmo.subagents.delegation_mode == "prefer"
    assert by_id["acme-seo"].skills == ["seo-audit", "web-research"]
    assert by_id["acme-seo"].subagents is not None
    assert by_id["acme-seo"].subagents.allow_agents == []
    assert by_id["acme-content"].skills is None
    # Persona and tools stay apart: a role cannot carry tools.
    assert all(entry.tools is None for entry in cfg.agents)

    soul = (root / "acme-cmo" / "SOUL.md").read_text(encoding="utf-8")
    assert soul == "You are the CMO of Acme. Calm, decisive, brand-first.\n"
    agents_md = (root / "acme-cmo" / "AGENTS.md").read_text(encoding="utf-8")
    assert "## Your team" in agents_md
    assert "- acme-seo: SEO" in agents_md
    assert (root / "acme-content" / "AGENTS.md").read_text(encoding="utf-8") == (
        "Write in plain English.\n"
    )
    assert (
        parse_identity((root / "acme-cmo" / "IDENTITY.md").read_text(encoding="utf-8")).emoji
        == "📣"
    )
    researcher = parse_identity(
        (root / "acme-researcher" / "IDENTITY.md").read_text(encoding="utf-8")
    )
    assert (researcher.name, researcher.avatar) == (
        "Researcher",
        "https://example.com/researcher.png",
    )
    designer = parse_identity((root / "acme-designer" / "IDENTITY.md").read_text(encoding="utf-8"))
    assert designer.avatar == "avatars/designer.png"
    assert len(seeded) == 6


async def test_the_coordinator_role_can_be_named(tmp_path: Path) -> None:
    cfg = GatewayConfig()
    team = {**MARKETING, "prefix": None, "coordinator": "seo"}

    done, _ = await _apply(cfg, [team], tmp_path / "ws", dry_run=True)

    assert done[0]["agentIds"][0] == "seo"
    seo = next(entry for entry in cfg.agents if entry.id == "seo")
    assert seo.subagents is not None
    assert seo.subagents.allow_agents == [
        "cmo",
        "researcher",
        "content",
        "designer",
        "reviewer",
    ]


async def test_preset_team_without_roles_is_unchanged(tmp_path: Path) -> None:
    cfg = GatewayConfig()

    done, _ = await _apply(cfg, [{"op": "team.create"}], tmp_path / "ws")

    assert done == [
        {"op": "team.create", "agentIds": ["coordinator", "researcher", "writer", "reviewer"]}
    ]
    dumps = {e.id: e.model_dump(exclude_none=True) for e in cfg.agents}
    assert dumps["coordinator"]["name"] == agent_roles.load_role("coordinator").title
    assert dumps["coordinator"]["subagents"]["allow_agents"] == ["researcher", "writer", "reviewer"]
    assert dumps["coordinator"]["subagents"]["delegation_mode"] == "prefer"
    for dump in dumps.values():
        assert "model" not in dump and "skills" not in dump
    bundled = agent_roles.load_role("writer").files
    for name, text in bundled.items():
        assert (tmp_path / "ws" / "writer" / name).read_text(encoding="utf-8") == text
    assert (
        assess_risks(
            GatewayConfig(), parse_operations([{"op": "team.create"}]), requester=MAIN, after=cfg
        )
        == []
    )


async def test_custom_team_risk_notes_name_the_delegation_and_the_models(tmp_path: Path) -> None:
    cfg = GatewayConfig()
    ops = parse_operations([MARKETING])
    await _apply(cfg, [MARKETING], tmp_path / "ws", dry_run=True)

    notes = assess_risks(GatewayConfig(), ops, requester=MAIN, after=cfg)

    assert notes == [
        "lets acme-cmo hand work to acme-researcher, acme-content, acme-designer, acme-seo, "
        "acme-reviewer",
        "sets the model of acme-cmo (openrouter/anthropic/claude-sonnet-5.5) (cost)",
    ]


# ── agent.persona.set ────────────────────────────────────────────────────────


def _persona(**fields: Any) -> dict[str, Any]:
    return {"op": "agent.persona.set", "agent_id": "ops", **fields}


async def test_persona_set_writes_the_seed_files_of_an_agent(tmp_path: Path) -> None:
    workspace = tmp_path / "ops-ws"
    cfg = GatewayConfig(agents=[{"id": "ops", "name": "Ops", "workspace": str(workspace)}])

    done, _ = await _apply(
        cfg, [_persona(persona="Dry humour.", instructions="Page on-call.", avatar="🛠")], tmp_path
    )

    assert done == [
        {
            "op": "agent.persona.set",
            "agentId": "ops",
            "files": ["AGENTS.md", "SOUL.md", "IDENTITY.md"],
        }
    ]
    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "Dry humour.\n"
    assert (workspace / "AGENTS.md").read_text(encoding="utf-8") == "Page on-call.\n"
    identity = parse_identity((workspace / "IDENTITY.md").read_text(encoding="utf-8"))
    # The name falls back to the agent's configured name.
    assert (identity.name, identity.emoji) == ("Ops", "🛠")
    # Persona is content, not access: the config is untouched.
    assert cfg.agents[0].model_dump(exclude_none=True) == {
        **GatewayConfig(agents=[{"id": "ops", "name": "Ops", "workspace": str(workspace)}])
        .agents[0]
        .model_dump(exclude_none=True)
    }


async def test_persona_set_refuses_an_existing_file_unless_asked_to_overwrite(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ops-ws"
    workspace.mkdir()
    (workspace / "SOUL.md").write_text("my own voice", encoding="utf-8")
    cfg = GatewayConfig(agents=[{"id": "ops", "workspace": str(workspace)}])

    with pytest.raises(SetupOperationError, match="SOUL.md already exist.*overwrite"):
        await _apply(cfg, [_persona(persona="New voice.")], tmp_path, dry_run=True)
    with pytest.raises(SetupOperationError, match="SOUL.md already exist"):
        await _apply(cfg, [_persona(persona="New voice.")], tmp_path)
    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "my own voice"

    _, seeded = await _apply(cfg, [_persona(persona="New voice.", overwrite=True)], tmp_path)

    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "New voice.\n"
    # A failed apply puts the overwritten file back.
    rollback_seeded(seeded)
    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "my own voice"


async def test_persona_set_refuses_to_overwrite_through_a_symlink(tmp_path: Path) -> None:
    workspace = tmp_path / "ops-ws"
    workspace.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    (workspace / "SOUL.md").symlink_to(outside)
    cfg = GatewayConfig(agents=[{"id": "ops", "workspace": str(workspace)}])

    with pytest.raises(SetupOperationError, match="symlink"):
        await _apply(cfg, [_persona(persona="x", overwrite=True)], tmp_path)
    assert outside.read_text(encoding="utf-8") == "keep"


_IDENTITY = """# IDENTITY.md

- **Name:** Ops
- **Creature:** a night owl
- **Vibe:** dry
- **Emoji:** 🦉
- **Theme:** midnight

Notes the owner wrote.
"""


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {"avatar": "🛠"},
            {"name": "Ops", "emoji": "🛠", "creature": "a night owl", "theme": "midnight"},
        ),
        (
            {"name": "Operations"},
            {"name": "Operations", "emoji": "🦉", "vibe": "dry", "theme": "midnight"},
        ),
        (
            {"name": "Operations", "avatar": "https://example.com/o.png"},
            {"name": "Operations", "emoji": "🦉", "avatar": "https://example.com/o.png"},
        ),
    ],
)
async def test_persona_set_keeps_the_identity_fields_it_does_not_set(
    tmp_path: Path, fields: dict[str, Any], expected: dict[str, Any]
) -> None:
    workspace = tmp_path / "ops-ws"
    workspace.mkdir()
    (workspace / "IDENTITY.md").write_text(_IDENTITY, encoding="utf-8")
    cfg = GatewayConfig(agents=[{"id": "ops", "name": "Ops label", "workspace": str(workspace)}])

    await _apply(cfg, [_persona(overwrite=True, **fields)], tmp_path)

    text = (workspace / "IDENTITY.md").read_text(encoding="utf-8")
    identity = parse_identity(text)
    for key, value in expected.items():
        assert getattr(identity, key) == value
    assert "Notes the owner wrote." in text
    # name is what the agent goes by; the config label stays as it was.
    assert cfg.agents[0].name == "Ops label"


def test_merge_identity_adds_a_missing_field_and_drops_a_contradicting_one() -> None:
    merged = agent_roles.merge_identity(
        "# IDENTITY.md\n\nEmoji: 🦉\nTheme: x\nEmoji: 🐺\n", name="Ops", avatar="🛠"
    )
    assert merged == "# IDENTITY.md\n\nEmoji: 🛠\nTheme: x\nName: Ops\n"


def test_merge_identity_keeps_emoji_and_image_avatar_apart() -> None:
    existing = "Emoji: 🦉\nAvatar: avatars/me.png\nTheme: x\n"

    image = agent_roles.merge_identity(existing, name=None, avatar="https://x.example/a.png")
    emoji = agent_roles.merge_identity(existing, name=None, avatar="🛠")

    assert image == "Emoji: 🦉\nAvatar: https://x.example/a.png\nTheme: x\n"
    assert emoji == "Emoji: 🛠\nAvatar: avatars/me.png\nTheme: x\n"


def test_merge_identity_reads_past_a_byte_order_mark(tmp_path: Path) -> None:
    path = tmp_path / "IDENTITY.md"
    path.write_bytes(b"\xef\xbb\xbfName: Old\nTheme: x\n")

    existing = agent_roles.read_seed_file(path)
    assert existing is not None
    merged = agent_roles.merge_identity(existing, name="New", avatar=None)

    assert merged == "Name: New\nTheme: x\n"
    assert agent_roles.merge_identity("\ufeffName: Old\n", name="New", avatar=None) == (
        "Name: New\n"
    )


def test_replace_file_leaves_a_hard_link_untruncated(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    linked = tmp_path / "SOUL.md"
    try:
        os.link(outside, linked)
    except OSError:
        pytest.skip("no hard links on this file system")

    with pytest.raises(agent_roles.UnsafeWorkspaceError, match="not a plain file"):
        agent_roles._replace_file(linked, "x")

    assert outside.read_text(encoding="utf-8") == "keep"


def test_replace_file_refuses_a_symlink_before_opening_it(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    link = tmp_path / "SOUL.md"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("no symlinks here")

    with pytest.raises(agent_roles.UnsafeWorkspaceError, match="symlink"):
        agent_roles._replace_file(link, "x")

    assert outside.read_text(encoding="utf-8") == "keep"


def test_rollback_restores_every_file_it_safely_can(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for name in ("AGENTS.md", "SOUL.md"):
        (workspace / name).write_text("new", encoding="utf-8")
    # AGENTS.md became a symlink since; restoring it would write outside.
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    (workspace / "AGENTS.md").unlink()
    try:
        (workspace / "AGENTS.md").symlink_to(outside)
    except OSError:
        pytest.skip("no symlinks here")
    application = agent_roles.RoleApplication(
        workspace=workspace,
        written=("AGENTS.md", "SOUL.md"),
        kept=(),
        replaced={"AGENTS.md": "old agents", "SOUL.md": "old soul"},
    )

    agent_roles.rollback_role(application)

    assert outside.read_text(encoding="utf-8") == "keep"
    assert (workspace / "SOUL.md").read_text(encoding="utf-8") == "old soul"


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({}, "give at least one of"),
        ({"persona": "y" * 8193}, "persona is 8193 bytes"),
        ({"instructions": "use " + "sk" + "-proj-abcdefghijklmnopqrstuvwx"}, "secret"),
        ({"persona": "x", "overwrite": "yes"}, "overwrite must be true or false"),
        ({"persona": "x", "tools": ["exec"]}, "unsupported field"),
        ({"persona": "x", "agent_id": "../ops"}, "Invalid agent id"),
    ],
)
def test_persona_set_validation(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(SetupOperationError, match=message):
        parse_operations([{**_persona(), **fields}])


async def test_persona_set_on_an_unknown_agent_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SetupOperationError, match='Agent "ops" not found'):
        await _apply(GatewayConfig(), [_persona(persona="x")], tmp_path, dry_run=True)


async def test_persona_set_risk_note_says_undo_leaves_the_files(tmp_path: Path) -> None:
    cfg = GatewayConfig(agents=[{"id": "ops", "workspace": str(tmp_path / "w")}])
    ops = parse_operations([_persona(persona="x", overwrite=True)])
    assert assess_risks(cfg, ops, requester=MAIN, after=cfg) == [
        "rewrites SOUL.md in ops's workspace (Undo leaves these files as they are)"
    ]


# ── Chat card text ───────────────────────────────────────────────────────────


def test_chat_card_lists_each_role_on_its_own_lines() -> None:
    (op,) = parse_operations([MARKETING])

    lines = format_operation_lines(op)

    assert lines[:3] == ["team.create", "    prefix=acme", "    roles[1]:"]
    assert "        id=cmo" in lines
    assert "        name=CMO" in lines
    assert "        skills=[seo-audit, web-research]" in lines
    assert "    roles[6]:" in lines
    # Nothing is cut: every persona reads in full.
    assert "        persona=A careful editor who checks every claim." in lines


async def test_the_coordinator_agents_md_with_its_roster_stays_within_8_kb(
    tmp_path: Path,
) -> None:
    roles = [{"id": "lead", "instructions": "x" * 7000}] + [
        {"id": f"role{n}", "description": "d" * 300} for n in range(11)
    ]
    team = {"op": "team.create", "roles": roles}

    with pytest.raises(SetupOperationError, match=r"lead's AGENTS.md would be \d+ bytes"):
        await _apply(GatewayConfig(), [team], tmp_path / "ws", dry_run=True)
    with pytest.raises(ValueError, match="roster"):
        agent_roles.plan_custom_team(
            [
                agent_roles.CustomRole(
                    key=r["id"],
                    name=r["id"],
                    **{k: v for k, v in r.items() if k in ("instructions", "description")},
                )
                for r in roles
            ],
            workspace_root=tmp_path / "ws",
        )
    assert not (tmp_path / "ws").exists()

    # The same instructions with a short roster fit.
    team["roles"] = [roles[0], {"id": "helper"}]
    await _apply(GatewayConfig(), [team], tmp_path / "ws")
    text = (tmp_path / "ws" / "lead" / "AGENTS.md").read_text(encoding="utf-8")
    assert len(text.encode("utf-8")) <= agent_roles.MAX_SEED_FILE_BYTES


async def test_a_role_without_instructions_gets_the_human_approval_rule(tmp_path: Path) -> None:
    cfg = GatewayConfig()
    team = {"op": "team.create", "roles": [{"id": "lead"}, {"id": "helper"}]}

    await _apply(cfg, [team], tmp_path / "ws")

    for agent_id in ("lead", "helper"):
        text = (tmp_path / "ws" / agent_id / "AGENTS.md").read_text(encoding="utf-8")
        assert "explicit human approval before any external send" in text
