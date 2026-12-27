"""Architecture import-contract regression tests."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "src" / "agentos"

APPROVED_PACKAGE_IMPORTS: frozenset[tuple[str, str]] = frozenset({
    # agentos.learning (background learning review + skill curator) is wired in
    # lazily by the engine, gateway boot, CLI and the skill tool, and reuses the
    # memory/skill/provider/session helpers so proposals pass the same validation.
    ("engine", "learning"),
    ("gateway", "learning"),
    ("tools", "learning"),
    ("learning", "memory"),
    ("learning", "provider"),
    ("learning", "session"),
    ("learning", "skills"),
    ("learning", "tools"),
    # agentos.session_messaging (one session reaching another) holds the rules
    # the session tools and the console's sessions.send RPC share. It imports
    # nothing else from agentos (the caller, the key rules, the runtime and the
    # session manager are passed in), so these edges are leaves and cannot
    # participate in a cycle.
    ("engine", "session_messaging"),
    ("gateway", "session_messaging"),
    ("session", "session_messaging"),
    ("tools", "session_messaging"),
    # agentos.work (GitHub mentions answered as tickets) imports nothing else
    # from agentos: the gateway passes in the clock, the store, the GitHub
    # client's process runner and the turn starter. A leaf, so no cycle.
    ("gateway", "work"),
    # A ticket's prompt fences what people wrote on GitHub with
    # safety.injection_guard, as the engine and the tools do for web content.
    # agentos.safety imports nothing from agentos, so no cycle.
    ("gateway", "safety"),
    # agentos.util holds dependency-free shared primitives (BoundedRegistry).
    # It imports nothing from agentos, so these edges are leaves and cannot
    # participate in a cycle.
    ("application", "util"),
    ("acp", "util"),
    ("channels", "util"),
    ("engine", "util"),
    ("gateway", "util"),
    ("memory", "util"),
    ("sandbox", "util"),
    ("session", "util"),
    ("tools", "util"),
    # The ACP permission/elicitation bridges queue operator prompts on the
    # application ApprovalQueue (application does not import acp).
    ("acp", "application"),
    ("agents", "gateway"),
    ("agents", "identity"),
    ("agents", "onboarding"),
    ("agents", "session"),
    ("channels", "engine"),
    ("channels", "contracts"),
    ("channels", "gateway"),
    ("channels", "session"),
    ("channels", "tools"),
    # The ACP consumer (agentos.acp) depends only on stdlib + typing at its
    # core; the CLI and the acp.* RPC read its registry and contract types.
    ("cli", "acp"),
    # agentos.checkpoints (shadow-git file snapshots) imports only agentos.paths;
    # the engine, CLI and gateway sit on top of it, so these edges are acyclic.
    ("cli", "checkpoints"),
    ("cli", "agents"),
    ("cli", "compat"),
    ("cli", "contracts"),
    ("cli", "dist"),
    ("cli", "engine"),
    ("cli", "gateway"),
    ("cli", "health"),
    ("cli", "learning"),
    ("cli", "memory"),
    # ``agentos mcp`` manages client-side MCP servers (probe + config types),
    # parallel to cli->mcp_server. agentos.mcp depends only on leaf packages
    # (env, env_policy, paths, safety, tools), so this edge cannot form a cycle.
    ("cli", "mcp"),
    ("cli", "mcp_server"),
    ("cli", "migration"),
    ("cli", "observability"),
    ("cli", "onboarding"),
    ("cli", "persistence"),
    ("cli", "sandbox"),
    ("cli", "session"),
    ("cli", "skills"),
    ("cli", "tools"),
    ("engine", "agents"),
    ("engine", "channels"),
    ("engine", "checkpoints"),
    # agentos.compat is a leaf utility package that depends on no other
    # agentos subpackage. cli/gateway/memory/scheduler/session already point
    # at it; the engine joins them for the shared ``accepts_keyword_arg``
    # signature probe.
    ("engine", "compat"),
    ("engine", "contracts"),
    ("engine", "gateway"),
    ("engine", "identity"),
    # The runtime lazily imports agentos.mcp.prompt to render the Connected
    # MCP Servers system-prompt section. agentos.mcp never imports the engine
    # (only leaf packages), so this edge cannot form a cycle.
    ("engine", "mcp"),
    ("engine", "memory"),
    ("engine", "observability"),
    ("engine", "persistence"),
    ("engine", "plugins"),
    ("engine", "provider"),
    ("engine", "safety"),
    ("engine", "session"),
    ("engine", "skills"),
    ("engine", "agentos_router"),
    ("engine", "tools"),
    # llm_judge router strategy (spec 2026-07-11): the judge builds a
    # self-contained provider client, and gateway boot/doctor + onboarding
    # resolve the judge target for observability and setup.
    ("agentos_router", "provider"),
    # The v4 bundle's BGE channel reuses the single BGE ONNX export shipped
    # under memory/models/bge_onnx (~23MB) instead of carrying a second copy,
    # and resolves it via LocalEmbeddingProvider.resolve_onnx_dir rather than
    # duplicating the path convention.
    ("agentos_router", "memory"),
    # The env catalog describes every variable AgentOS reads. Provider keys are
    # derived from the onboarding setup specs that already declare them, and
    # skill-declared variables come from loaded manifests — deriving both keeps
    # the catalog correct when a provider or skill is added, where a hand-kept
    # list would drift. Both imports are lazy (inside the builder), so nothing
    # is pulled in until a surface actually asks for a listing.
    ("env_catalog.py", "onboarding"),
    ("env_catalog.py", "skills"),
    # The channel pairing store tells the "needs you" inbox when a request is
    # created, approved or denied (agentos.session.activity_events: a listener
    # list with no agentos imports of its own), so every client re-reads it.
    ("channel_pairing.py", "session"),
    ("gateway", "acp"),
    ("gateway", "agentos_router"),
    ("gateway", "compat"),
    ("onboarding", "agentos_router"),
    # ACP coding-harness consumer: agentos.acp is a leaf (contract types,
    # registry, session manager, projector, worktrees) that imports nothing
    # else from agentos; the gateway dispatch/boot wiring and the spawn tools
    # sit on top of it.
    ("gateway", "acp"),
    ("gateway", "agents"),
    ("gateway", "application"),
    ("gateway", "checkpoints"),
    ("gateway", "chat"),
    ("gateway", "channels"),
    ("gateway", "contracts"),
    ("gateway", "engine"),
    ("gateway", "health"),
    ("gateway", "identity"),
    ("gateway", "mcp"),
    ("gateway", "memory"),
    ("gateway", "observability"),
    ("gateway", "onboarding"),
    ("gateway", "persistence"),
    ("gateway", "provider"),
    ("gateway", "sandbox"),
    ("gateway", "scheduler"),
    ("gateway", "search"),
    ("gateway", "session"),
    ("gateway", "skills"),
    ("gateway", "tools"),
    # The wallet/trading engine is a leaf the gateway exposes over RPC; it
    # never imports back into the gateway (events arrive through an injected
    # broadcast callable), so this edge cannot form a cycle.
    ("gateway", "trading"),
    # Image Flows is a leaf like trading: agentos.flows imports no other
    # package; the gateway's flows_wiring injects providers, the auxiliary
    # client and accounting, and events leave through a broadcast callable.
    ("gateway", "flows"),
    ("identity", "safety"),
    ("identity", "session"),
    # MCP tool output is server-authored; discovery wraps it in the shared
    # untrusted envelope. safety is side-effect-free and imports nothing back.
    ("mcp", "safety"),
    ("mcp", "tools"),
    ("memory", "agents"),
    ("memory", "compat"),
    ("memory", "engine"),
    ("memory", "gateway"),
    ("memory", "identity"),
    ("memory", "provider"),
    ("memory", "session"),
    ("memory", "tools"),
    ("migration", "gateway"),
    # Importers decide whether a MEMORY.md / USER.md holds anything the user
    # wrote by asking the curated store's own template rules
    # (memory.curated_template), instead of keeping a copy of them.
    ("migration", "memory"),
    ("migration", "onboarding"),
    ("onboarding", "channels"),
    ("onboarding", "gateway"),
    ("onboarding", "provider"),
    ("onboarding", "search"),
    ("persistence", "skills"),
    ("provider", "engine"),
    # Auto mode's judge: one auxiliary-model call (provider), the router's
    # cheapest-tier hint (gateway.session_titler, lazily) and the owner-turn
    # checks on a ToolContext (tools).
    ("permission_judge.py", "gateway"),
    ("permission_judge.py", "provider"),
    ("permission_judge.py", "tools"),
    ("router_control.py", "engine"),
    # The router strategy registry's asset probes lazily reach into the Pilot
    # strategy (for its default artifact dir) and the MiniLM embedder resolver
    # to report missing bundle files for boot/doctor preflight — mirroring the
    # approved ("agentos_router", "memory") edge, one level up.
    ("router_strategies.py", "agentos_router"),
    ("router_strategies.py", "memory"),
    ("sandbox", "application"),
    ("sandbox", "gateway"),
    ("sandbox", "safety"),
    ("sandbox", "tools"),
    ("scheduler", "agents"),
    ("scheduler", "channels"),
    ("scheduler", "compat"),
    ("scheduler", "engine"),
    ("scheduler", "gateway"),
    ("scheduler", "session"),
    ("scheduler", "skills"),
    ("scheduler", "tools"),
    ("session", "compat"),
    ("session", "engine"),
    ("session", "gateway"),
    ("session", "memory"),
    ("session", "persistence"),
    ("session", "provider"),
    ("session", "tools"),
    ("skills", "engine"),
    ("skills", "gateway"),
    ("skills", "memory"),
    ("skills", "observability"),
    ("skills", "persistence"),
    ("skills", "provider"),
    ("skills", "safety"),
    ("skills", "tools"),
    ("tools", "acp"),
    ("tools", "agents"),
    ("tools", "channels"),
    ("tools", "engine"),
    # The flow_list / flow_run tools call the Image Flows service in-process;
    # agentos.flows is a leaf, so this edge cannot form a cycle.
    ("tools", "flows"),
    ("tools", "gateway"),
    ("tools", "identity"),
    ("tools", "memory"),
    ("tools", "provider"),
    ("tools", "safety"),
    ("tools", "sandbox"),
    ("tools", "scheduler"),
    ("tools", "search"),
    ("tools", "session"),
    ("tools", "skills"),
})

APPROVED_CYCLIC_PACKAGES: frozenset[str] = frozenset({
    # agentos_router joined via llm_judge's provider client
    # (agentos_router -> provider -> engine -> agentos_router).
    "agentos_router",
    "agents",
    "channels",
    "engine",
    "gateway",
    "identity",
    "learning",
    "mcp",
    "memory",
    "onboarding",
    "persistence",
    "provider",
    "sandbox",
    "scheduler",
    "session",
    "skills",
    "tools",
})


def _top_level_packages() -> set[str]:
    return {
        path.name
        for path in PACKAGE_ROOT.iterdir()
        if path.is_dir() and not path.name.startswith("__")
    }


def _resolve_relative_import(file_path: Path, node: ast.ImportFrom) -> list[str]:
    rel_path = file_path.relative_to(PACKAGE_ROOT)
    package_parts = ("agentos", *rel_path.parent.parts)
    if node.level > len(package_parts):
        return []

    base_parts = package_parts[: len(package_parts) - node.level + 1]
    module_parts = tuple(node.module.split(".")) if node.module else ()
    resolved = ".".join((*base_parts, *module_parts))
    if resolved == "agentos":
        return [f"agentos.{alias.name}" for alias in node.names if alias.name != "*"]
    return [resolved]


def _module_imports(tree: ast.AST, file_path: Path) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                modules.extend(_resolve_relative_import(file_path, node))
            elif node.module:
                modules.append(node.module)
    return modules


def _package_import_edges() -> set[tuple[str, str]]:
    packages = _top_level_packages()
    edges: set[tuple[str, str]] = set()
    for file_path in PACKAGE_ROOT.rglob("*.py"):
        if "__pycache__" in file_path.parts:
            continue
        source_pkg = file_path.relative_to(PACKAGE_ROOT).parts[0]
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for module in _module_imports(tree, file_path):
            if not module.startswith("agentos."):
                continue
            parts = module.split(".")
            if len(parts) < 2:
                continue
            target_pkg = parts[1]
            if target_pkg in packages and target_pkg != source_pkg:
                edges.add((source_pkg, target_pkg))
    return edges


def _strongly_connected_components(
    edges: set[tuple[str, str]], packages: set[str]
) -> list[frozenset[str]]:
    adjacency: dict[str, set[str]] = {package: set() for package in packages}
    for source, target in edges:
        adjacency.setdefault(source, set()).add(target)
        adjacency.setdefault(target, set())

    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indexes: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    components: list[frozenset[str]] = []

    def visit(package: str) -> None:
        nonlocal index
        indexes[package] = index
        lowlinks[package] = index
        index += 1
        stack.append(package)
        on_stack.add(package)

        for target in adjacency.get(package, set()):
            if target not in indexes:
                visit(target)
                lowlinks[package] = min(lowlinks[package], lowlinks[target])
            elif target in on_stack:
                lowlinks[package] = min(lowlinks[package], indexes[target])

        if lowlinks[package] == indexes[package]:
            component: set[str] = set()
            while True:
                target = stack.pop()
                on_stack.remove(target)
                component.add(target)
                if target == package:
                    break
            components.append(frozenset(component))

    for package in sorted(adjacency):
        if package not in indexes:
            visit(package)
    return components


def test_package_imports_do_not_add_new_edges() -> None:
    """New top-level package imports must update the architecture contract deliberately."""
    actual_edges = _package_import_edges()
    unexpected = actual_edges - APPROVED_PACKAGE_IMPORTS
    assert not unexpected, "Unexpected package import edges: " + ", ".join(
        f"{source}->{target}" for source, target in sorted(unexpected)
    )


def test_relative_imports_are_resolved_for_edge_detection() -> None:
    tree = ast.parse("from ..gateway.routing import build_channel_route_envelope\n")
    fake_file = PACKAGE_ROOT / "scheduler" / "handlers.py"

    assert "agentos.gateway.routing" in _module_imports(tree, fake_file)


def test_new_packages_do_not_join_existing_circular_dependency_baseline() -> None:
    """The known cyclic package set is a shrink target, not an expansion point."""
    actual_edges = _package_import_edges()
    cyclic_packages = frozenset(
        package
        for component in _strongly_connected_components(actual_edges, _top_level_packages())
        if len(component) > 1
        for package in component
    )
    unexpected = cyclic_packages - APPROVED_CYCLIC_PACKAGES
    assert not unexpected, "Packages unexpectedly joined import cycles: " + ", ".join(
        sorted(unexpected)
    )


def test_contracts_package_stays_implementation_free() -> None:
    actual_edges = _package_import_edges()
    implementation_edges = {
        target for source, target in actual_edges if source == "contracts"
    }

    assert not implementation_edges, (
        "contracts must not import implementation packages: "
        + ", ".join(sorted(implementation_edges))
    )
