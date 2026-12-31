"""``memory_search`` over the ``sessions`` source obeys ``[session_access]``.

A ``sessions`` source document is one session's transcript, so a hit from it
is a read of that session. The tool keeps only the hits of sessions the
caller may read, by the check ``session_search`` and ``sessions_history``
share: an OpenAI-compatible API turn reaches its own session and the ones it
spawned, and any other caller what ``[session_access]`` leaves visible.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.config import GatewayConfig, SessionAccessConfig
from agentos.memory.types import MemorySearchResult, MemorySource
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.builtin.memory_tools import create_memory_tools
from agentos.tools.registry import ToolRegistry
from agentos.tools.types import CallerKind, ToolAuthority, ToolContext, current_tool_context

OPS_MAIN = "agent:ops:main"
OPS_OTHER = "agent:ops:telegram:direct:42"
OPS_CHILD = "agent:ops:subagent:c1"
OPS_API = "agent:ops:openai-user:0123abcd"
OPS_API_CHILD = "agent:ops:subagent:api1"

#: session key -> (transcript id, the session that spawned it)
SESSIONS: dict[str, tuple[str, str | None]] = {
    OPS_MAIN: ("id-main", None),
    OPS_OTHER: ("id-other", None),
    OPS_CHILD: ("id-child", OPS_MAIN),
    OPS_API: ("id-api", None),
    OPS_API_CHILD: ("id-api-child", OPS_API),
}
NOTE_PATH = "memory/notes.md"


def _path(key: str) -> str:
    return f"sessions/ops/{SESSIONS[key][0]}.md"


class _Manager:
    """Session rows by key and by transcript id, as session storage serves them."""

    has_agent_registry = True

    def __init__(self) -> None:
        self.id_lookups: list[str] = []

    def _node(self, key: str) -> Any:
        session_id, spawned_by = SESSIONS[key]
        return SimpleNamespace(
            session_key=key,
            session_id=session_id,
            agent_id="ops",
            status="running",
            spawned_by=spawned_by,
            parent_session_key=spawned_by,
        )

    async def get_session(self, key: str) -> Any:
        return self._node(key) if key in SESSIONS else None

    async def get_session_by_id(self, session_id: str) -> Any:
        self.id_lookups.append(session_id)
        for key, (known, _spawned_by) in SESSIONS.items():
            if known == session_id:
                return self._node(key)
        return None

    async def get_agent_config(self, agent_id: str) -> dict | None:
        return {"id": agent_id}


class _Retriever:
    """Returns a hit for every indexed session of the agent, and one note."""

    def __init__(self, extra_paths: tuple[str, ...] = ()) -> None:
        self.extra_paths = extra_paths

    async def search(self, _query: str, opts: Any, **_kwargs: Any) -> list[MemorySearchResult]:
        hits = [
            MemorySearchResult(
                chunk_id=f"chunk-{key}",
                path=path,
                source=MemorySource.sessions,
                start_line=1,
                end_line=2,
                snippet=f"budget said in {key}",
                score=0.8,
                text=f"budget said in {key}",
            )
            for key, path in (
                *((key, _path(key)) for key in SESSIONS),
                *((path, path) for path in self.extra_paths),
            )
        ]
        hits.append(
            MemorySearchResult(
                chunk_id="note",
                path=NOTE_PATH,
                source=MemorySource.memory,
                start_line=1,
                end_line=2,
                snippet="budget note",
                score=0.7,
                text="budget note",
            )
        )
        return [hit for hit in hits if opts.source is None or hit.source is opts.source]


class _RankedRetriever:
    """Hits in rank order, honouring ``opts.max_results`` like the real one.

    The plain ``_Retriever`` above returns every hit whatever limit it was
    given, so it cannot show a readable hit being crowded out of the cut
    by stronger hidden ones ahead of it.
    """

    def __init__(self, ranked: list[tuple[str, MemorySource]]) -> None:
        self.ranked = ranked
        self.limits: list[int] = []

    async def search(self, _query: str, opts: Any, **_kwargs: Any) -> list[MemorySearchResult]:
        self.limits.append(opts.max_results)
        hits = [
            MemorySearchResult(
                chunk_id=f"chunk-{index}",
                path=path,
                source=source,
                start_line=1,
                end_line=2,
                snippet=f"budget hit {path}",
                score=0.9 - index * 0.01,
                text=f"budget hit {path}",
            )
            for index, (path, source) in enumerate(self.ranked)
            if opts.source is None or source is opts.source
        ]
        return hits[: opts.max_results]


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> _Manager:
    mgr = _Manager()
    monkeypatch.setattr(sessions_tool, "_session_manager", mgr)
    monkeypatch.setattr(sessions_tool, "_task_runtime", None)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    return mgr


def _configure(monkeypatch: pytest.MonkeyPatch, **access: Any) -> None:
    config = GatewayConfig(session_access=SessionAccessConfig(**access))
    monkeypatch.setattr(sessions_tool, "_gateway_config", config)


def _ctx(
    caller_kind: CallerKind = CallerKind.AGENT,
    *,
    session_key: str = OPS_MAIN,
    authority_ceiling: ToolAuthority | None = None,
) -> ToolContext:
    return ToolContext(
        session_key=session_key,
        agent_id="ops",
        caller_kind=caller_kind,
        authority_ceiling=authority_ceiling,
    )


async def _search(
    ctx: ToolContext | None,
    tmp_path: Any,
    *,
    retriever: _Retriever | _RankedRetriever | None = None,
    **kwargs: Any,
) -> str:
    registry = ToolRegistry()
    create_memory_tools(
        stores=SimpleNamespace(),  # type: ignore[arg-type]
        retrievers=retriever or _Retriever(),  # type: ignore[arg-type]
        memory_dir=str(tmp_path),
        registry=registry,
    )
    registered = registry.get("memory_search")
    assert registered is not None
    token = current_tool_context.set(ctx)
    try:
        return str(await registered.handler(query="budget", **kwargs))
    finally:
        current_tool_context.reset(token)


def _sessions_in(output: str) -> set[str]:
    return {key for key in SESSIONS if _path(key) in output}


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["sessions", "all"])
async def test_api_turn_finds_only_its_own_session_tree(
    manager: _Manager, tmp_path: Any, source: str
) -> None:
    ctx = _ctx(CallerKind.API, session_key=OPS_API)
    output = await _search(ctx, tmp_path, source=source)
    assert _sessions_in(output) == {OPS_API, OPS_API_CHILD}
    for hidden in (OPS_MAIN, OPS_OTHER, OPS_CHILD):
        assert f"budget said in {hidden}" not in output
    # Curated memory is not a session's transcript: untouched by the gate.
    assert (NOTE_PATH in output) is (source == "all")


@pytest.mark.asyncio
async def test_work_an_api_turn_started_is_held_to_the_same_tree(
    manager: _Manager, tmp_path: Any
) -> None:
    ceiling = ToolAuthority(caller_kind=CallerKind.API.value)
    ctx = _ctx(CallerKind.AGENT, session_key=OPS_API_CHILD, authority_ceiling=ceiling)
    output = await _search(ctx, tmp_path, source="sessions")
    assert _sessions_in(output) == {OPS_API_CHILD}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("visibility", "visible"),
    [
        ("tree", {OPS_MAIN, OPS_CHILD}),
        ("self", {OPS_MAIN}),
        ("agent", set(SESSIONS)),
    ],
)
async def test_session_hits_follow_session_access_visibility(
    manager: _Manager,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    visibility: str,
    visible: set[str],
) -> None:
    _configure(monkeypatch, visibility=visibility)
    for source in ("sessions", "all"):
        output = await _search(_ctx(), tmp_path, source=source)
        assert _sessions_in(output) == visible
        for key in set(SESSIONS) - visible:
            assert f"budget said in {key}" not in output


@pytest.mark.asyncio
async def test_only_hidden_hits_read_like_no_hits(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _configure(monkeypatch, visibility="self")
    ctx = _ctx(session_key="agent:ops:telegram:direct:77")
    assert await _search(ctx, tmp_path, source="sessions") == "No results found."


@pytest.mark.asyncio
async def test_a_document_no_session_answers_for_is_hidden(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Fail closed: a path that does not resolve to a visible session is dropped."""
    _configure(monkeypatch, visibility="tree")
    retriever = _Retriever(
        extra_paths=(
            "sessions/ops/id-gone.md",
            # The transcript id of a visible session, filed under another agent.
            "sessions/research/id-main.md",
        )
    )
    output = await _search(_ctx(), tmp_path, retriever=retriever, source="sessions")
    assert "id-gone" not in output
    assert "sessions/research/" not in output
    assert _sessions_in(output) == {OPS_MAIN, OPS_CHILD}


@pytest.mark.asyncio
async def test_transcript_ids_are_resolved_through_the_managers_storage(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """``SessionManager`` serves rows by key; by transcript id only its storage does."""
    wrapper = SimpleNamespace(
        has_agent_registry=True,
        get_session=manager.get_session,
        get_agent_config=manager.get_agent_config,
        storage=manager,
    )
    monkeypatch.setattr(sessions_tool, "_session_manager", wrapper)
    _configure(monkeypatch, visibility="tree")
    output = await _search(_ctx(), tmp_path, source="sessions")
    assert _sessions_in(output) == {OPS_MAIN, OPS_CHILD}


@pytest.mark.asyncio
async def test_no_session_manager_hides_every_session_hit(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(sessions_tool, "_session_manager", None)
    _configure(monkeypatch, visibility="tree")
    output = await _search(_ctx(), tmp_path, source="all")
    assert _sessions_in(output) == set()
    assert NOTE_PATH in output


@pytest.mark.asyncio
async def test_defaults_and_operators_are_unchanged(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    # Default ``[session_access]``: every hit, for an agent and with no context.
    assert _sessions_in(await _search(_ctx(), tmp_path, source="sessions")) == set(SESSIONS)
    assert _sessions_in(await _search(None, tmp_path, source="sessions")) == set(SESSIONS)
    # Your own console is exempt from the section.
    _configure(monkeypatch, visibility="self")
    for kind in (CallerKind.WEB, CallerKind.CLI):
        output = await _search(_ctx(kind), tmp_path, source="all")
        assert _sessions_in(output) == set(SESSIONS)
        assert NOTE_PATH in output
    # Nothing was looked up where nothing is filtered.
    assert manager.id_lookups == []


@pytest.mark.asyncio
async def test_the_default_source_never_reaches_sessions(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _configure(monkeypatch, visibility="self")
    output = await _search(_ctx(), tmp_path)
    assert NOTE_PATH in output
    assert _sessions_in(output) == set()
    # No session hit to judge, so no lookup either.
    assert manager.id_lookups == []


@pytest.mark.asyncio
async def test_hidden_hits_do_not_crowd_out_readable_ones(manager: _Manager, tmp_path: Any) -> None:
    """Over-fetch before the readability filter, then trim to the request.

    The three strongest hits are sessions an API turn may not read and the
    two it may read rank behind them, so cutting at ``max_results=2``
    before filtering would return nothing at all.
    """
    ranked = [
        (_path(OPS_MAIN), MemorySource.sessions),
        (_path(OPS_OTHER), MemorySource.sessions),
        (_path(OPS_CHILD), MemorySource.sessions),
        (_path(OPS_API), MemorySource.sessions),
        (_path(OPS_API_CHILD), MemorySource.sessions),
    ]
    retriever = _RankedRetriever(ranked)
    ctx = _ctx(CallerKind.API, session_key=OPS_API)
    output = await _search(ctx, tmp_path, retriever=retriever, source="sessions", max_results=2)
    assert _sessions_in(output) == {OPS_API, OPS_API_CHILD}
    for hidden in (OPS_MAIN, OPS_OTHER, OPS_CHILD):
        assert f"budget hit {_path(hidden)}" not in output
    # Bounded over-fetch: four times the request, not an open-ended scan.
    assert retriever.limits == [8]


@pytest.mark.asyncio
async def test_over_fetch_trims_back_to_the_requested_count(
    manager: _Manager, tmp_path: Any
) -> None:
    """``source="all"`` over-fetches too, and never returns more than asked."""
    ranked = [
        (_path(OPS_MAIN), MemorySource.sessions),
        (_path(OPS_OTHER), MemorySource.sessions),
        (_path(OPS_API), MemorySource.sessions),
        (NOTE_PATH, MemorySource.memory),
        (_path(OPS_API_CHILD), MemorySource.sessions),
        ("memory/more.md", MemorySource.memory),
    ]
    retriever = _RankedRetriever(ranked)
    ctx = _ctx(CallerKind.API, session_key=OPS_API)
    output = await _search(ctx, tmp_path, retriever=retriever, source="all", max_results=3)
    assert _sessions_in(output) == {OPS_API, OPS_API_CHILD}
    assert NOTE_PATH in output
    # The fourth readable hit was fetched, then trimmed away.
    assert "memory/more.md" not in output
    assert "[3]" in output
    assert "[4]" not in output
    assert retriever.limits == [12]


@pytest.mark.asyncio
async def test_curated_memory_search_does_not_over_fetch(manager: _Manager, tmp_path: Any) -> None:
    """No session hit can be filtered out of a curated search: no over-fetch."""
    ranked = [
        ("memory/one.md", MemorySource.memory),
        ("memory/two.md", MemorySource.memory),
        ("memory/three.md", MemorySource.memory),
    ]
    retriever = _RankedRetriever(ranked)
    output = await _search(_ctx(), tmp_path, retriever=retriever, source="memory", max_results=2)
    assert "memory/one.md" in output
    assert "memory/two.md" in output
    assert "memory/three.md" not in output
    assert retriever.limits == [2]
