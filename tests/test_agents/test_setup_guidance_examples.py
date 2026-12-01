"""The worked examples in the bundled agentos skill are real ``propose_setup`` calls.

An agent that copies one of them must file a valid proposal. This reads the examples out of
``SKILL.md`` and checks each against the tool's own JSON schema and against the real service,
on a config where the agents and the route the examples refer to exist.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.agents.registry import AgentRegistry
from agentos.agents.setup_ops import parse_operations
from agentos.agents.setup_schema import MAX_OPERATIONS
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.session.storage import SessionStorage
from agentos.tools.registry import get_default_registry

SKILL = Path(__file__).parents[2] / "src/agentos/skills/bundled/agentos/SKILL.md"
PROPOSER = {"agent_id": "main", "session_key": "agent:main:chat-1", "caller_kind": "agent"}
OPERATOR = sp.Decider(conn_id="operator", surface="control")

#: The requests the examples must cover (a custom team since #4124).
REQUIRED_REQUESTS = (
    "research team and route my telegram work group",
    "writer only the docs skills",
    "coordinator delegate to the reviewer",
    "marketing company",
)


def _section() -> str:
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("### Setting up agents and routes from chat")
    end = text.index("### Day-two operations")
    return text[start:end]


def _examples() -> list[tuple[str, dict[str, Any]]]:
    """``(request, call)`` for each worked example: the bold request, then its json fence."""
    pattern = re.compile(r'\*\*"([^"]+)"[^\n]*\n(?:(?!\*\*").)*?```json\n(.*?)```', re.DOTALL)
    return [(m.group(1), json.loads(m.group(2))) for m in pattern.finditer(_section())]


EXAMPLES = _examples()


def _schema() -> dict[str, Any]:
    tool = get_default_registry().get("propose_setup")
    assert tool is not None
    spec = tool.spec
    return {
        "type": "object",
        "properties": dict(spec.parameters),
        "required": list(spec.required),
        "additionalProperties": False,
    }


def test_the_skill_has_four_to_seven_worked_examples_covering_the_named_requests() -> None:
    requests = [request.lower() for request, _ in EXAMPLES]

    assert 4 <= len(EXAMPLES) <= 7
    for needle in REQUIRED_REQUESTS:
        assert any(needle in request for request in requests), needle


@pytest.mark.parametrize(("request_text", "call"), EXAMPLES, ids=[r[:40] for r, _ in EXAMPLES])
def test_an_example_is_one_call_that_matches_the_tools_schema(
    request_text: str, call: dict[str, Any]
) -> None:
    assert set(call) == {"summary", "changes"}
    assert 1 <= len(call["changes"]) <= MAX_OPERATIONS
    jsonschema.validate(call, _schema())
    # The ops parse with the real closed vocabulary: no unknown op or field slips through.
    parse_operations(call["changes"])


@pytest.fixture
async def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("agentos.gateway.config_persist.persist_config", lambda *a, **k: None)
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig()
    svc = sp.SetupProposalService(
        storage=storage, registry=AgentRegistry(cfg), workspace_root=tmp_path / "workspaces"
    )
    # What a user already has when they ask for the changes: an editorial team and a route.
    seed = await svc.propose(
        summary="Seed the editorial team",
        changes=[
            {"op": "team.create", "prefix": "editorial"},
            {
                "op": "binding.add",
                "agent_id": "editorial-coordinator",
                "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-100222"},
            },
        ],
        **PROPOSER,
    )
    await svc.approve(seed["id"], content_hash=seed["contentHash"], decider=OPERATOR)
    yield svc
    await storage.close()


@pytest.mark.parametrize(("request_text", "call"), EXAMPLES, ids=[r[:40] for r, _ in EXAMPLES])
async def test_an_example_files_a_pending_proposal_on_a_realistic_config(
    service: sp.SetupProposalService, request_text: str, call: dict[str, Any]
) -> None:
    before = service.registry.config.model_dump()

    view = await service.propose(**call, **PROPOSER)

    assert view["status"] == "pending"
    assert len(view["operations"]) == len(call["changes"])  # one proposal, the whole plan
    assert service.registry.config.model_dump() == before  # filing writes nothing


async def test_the_team_and_route_example_is_one_proposal_not_two(
    service: sp.SetupProposalService,
) -> None:
    [call] = [c for r, c in EXAMPLES if "research team" in r.lower()]

    view = await service.propose(**call, **PROPOSER)

    ops = [op["op"] for op in view["operations"]]
    assert ops == ["team.create", "binding.add"]
    assert "research-coordinator" in view["affected"]["agents"]
    assert view["affected"]["channels"] == ["telegram"]


def test_the_section_tells_the_agent_where_to_approve_and_not_to_ask_for_a_yes() -> None:
    section = _section().lower()

    assert "direct message" in section and "console" in section
    assert 'never ask them to reply "yes"' in section
    assert "ask_user" in section


def test_the_skill_describes_setting_up_from_chat_once() -> None:
    text = SKILL.read_text(encoding="utf-8")

    assert text.count("Setting up agents and routes from chat") == 1
    assert text.count("Setting up agents from chat") == 0  # the old comment inside the CLI block
