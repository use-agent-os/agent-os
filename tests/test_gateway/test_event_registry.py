"""Every event name the gateway's code sends is in the event registry.

The static guard walks ``src/agentos`` for calls to the helpers that send an
event (``send_event``, ``broadcast``, the ``emit`` wrappers, ...) and reads
the name each passes: a string literal, an f-string with a literal head, a
module constant (also an imported one), or a local variable assigned only
such values. A literal name must be registered (``FIXED_EVENTS`` in
``agentos/gateway/contract/events.py``); an f-string's head must be a
family's prefix. A name the walk cannot read (a parameter forwarded by a
wrapper) is checked at runtime instead: the suite runs with
``AGENTOS_RPC_CONTRACT=strict``, where the send path rejects it.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import structlog

from agentos.gateway.contract import events
from agentos.gateway.contract.enforce import CONTRACT_ENV

SRC = Path(events.__file__).resolve().parents[2]
REGISTRY_FILE = "src/agentos/gateway/contract/events.py"
#: Not walked: clients of the gateway, scripts that run on their own, the registry file.
SKIPPED = ("cli/", "skills/bundled/", "gateway/contract/events.py")

#: Calls that send an event, by the called name; any argument may be the name.
HELPER = re.compile(
    r"(^|_)(emit|emitter|broadcast|send_event|post_event|post_to_device_session"
    r"|notify_approval_event|send|record)(_|$)"
)
#: The primitives whose first argument is always the event: a one-word name
#: (``tick``) counts only here.
PRIMITIVES = frozenset({"send_event", "post_event", "broadcast", "broadcast_control", "_broadcast"})
DOTTED = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
WORD = re.compile(r"^[a-z][a-z0-9_]*$")
PREFIX = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*\.$")
CONSTANT = re.compile(r"^_?[A-Z][A-Z0-9_]*$")

#: Calls the walk matches that do not send an event: ``(file, name) → why``.
NOT_EVENTS: dict[tuple[str, str], str] = {
    ("mcp_server/bridge.py", "sessions.send"): "an RPC method the bridge calls",
    ("migration/hermes.py", "config.yaml"): "a file name for the migration report",
}


@dataclass(frozen=True)
class Sent:
    """One event name a call passes: ``name`` exact, or ``prefix`` (an f-string's head)."""

    path: str
    line: int
    helper: str
    name: str
    is_prefix: bool = False

    def where(self) -> str:
        return f"src/agentos/{self.path}:{self.line} ({self.helper})"


def _called_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _module_of(path: str) -> str:
    return "agentos." + path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def _string_constants(tree: ast.Module) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if (
            isinstance(target, ast.Name)
            and CONSTANT.match(target.id)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            found[target.id] = value.value
    return found


class _Walk:
    def __init__(self, constants: dict[str, dict[str, str]]) -> None:
        #: Module → its module-level string constants.
        self.constants = constants

    def file(self, path: str, tree: ast.Module) -> list[Sent]:
        local = self.constants.get(_module_of(path)) or _string_constants(tree)
        imported: dict[str, str] = {}
        scopes: list[ast.AST] = [tree]
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                scopes.append(node)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for alias in node.names:
                    value = self.constants.get(node.module, {}).get(alias.name)
                    if value is not None:
                        imported[alias.asname or alias.name] = value
        names = {**imported, **local}
        sent: list[Sent] = []
        for scope in scopes:
            calls = [
                node
                for node in self._own_nodes(scope)
                if isinstance(node, ast.Call) and HELPER.search(_called_name(node.func))
            ]
            if calls:
                assigned = self._local_assignments(scope)
                for call in calls:
                    sent.extend(self._call(path, call, names, assigned))
        return sent

    @staticmethod
    def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
        """The nodes of ``scope``, not those of the functions nested in it."""
        stack = list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            yield node
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                stack.extend(ast.iter_child_nodes(node))

    def _local_assignments(self, scope: ast.AST) -> dict[str, list[ast.expr]]:
        assigned: dict[str, list[ast.expr]] = {}
        for node in self._own_nodes(scope):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assigned.setdefault(target.id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign | ast.AugAssign) and isinstance(
                node.target, ast.Name
            ):
                if node.value is not None:
                    assigned.setdefault(node.target.id, []).append(node.value)
        return assigned

    def _values(
        self,
        expr: ast.expr,
        names: dict[str, str],
        assigned: dict[str, list[ast.expr]],
        depth: int = 0,
    ) -> list[tuple[str, bool]] | None:
        """``(text, is_prefix)`` the expression can be, or None when it cannot be read."""
        if isinstance(expr, ast.Constant):
            return [(expr.value, False)] if isinstance(expr.value, str) else None
        if isinstance(expr, ast.JoinedStr):
            head = expr.values[0] if expr.values else None
            if isinstance(head, ast.Constant) and isinstance(head.value, str):
                if len(expr.values) == 1:
                    return [(head.value, False)]
                return [(head.value, True)]
            return None
        if isinstance(expr, ast.IfExp):
            body = self._values(expr.body, names, assigned, depth)
            orelse = self._values(expr.orelse, names, assigned, depth)
            return None if body is None or orelse is None else body + orelse
        if isinstance(expr, ast.Name):
            if expr.id in names:
                return [(names[expr.id], False)]
            if depth == 0 and expr.id in assigned:
                found: list[tuple[str, bool]] = []
                for value in assigned[expr.id]:
                    one = self._values(value, names, assigned, depth + 1)
                    if one is None:
                        return None
                    found.extend(one)
                return found
        return None

    def _call(
        self,
        path: str,
        call: ast.Call,
        names: dict[str, str],
        assigned: dict[str, list[ast.expr]],
    ) -> Iterator[Sent]:
        helper = _called_name(call.func)
        if not HELPER.search(helper) or helper.startswith("log"):
            return
        if isinstance(call.func, ast.Name) and _is_logger(assigned.get(helper, [])):
            return  # ``emit = log.info``: a log line, not an event
        args = list(call.args[:3]) + [
            keyword.value for keyword in call.keywords if keyword.arg in ("event", "event_name")
        ]
        for position, arg in enumerate(args):
            for text, is_prefix in self._values(arg, names, assigned) or []:
                if is_prefix:
                    if PREFIX.match(text):
                        yield Sent(path, call.lineno, helper, text, is_prefix=True)
                elif DOTTED.match(text) or (
                    position == 0 and helper in PRIMITIVES and WORD.match(text)
                ):
                    yield Sent(path, call.lineno, helper, text)


def _is_log_method(expr: ast.expr) -> bool:
    """``log.info``, or a choice of such (``log.warning if denied else log.info``)."""
    if isinstance(expr, ast.IfExp):
        return _is_log_method(expr.body) and _is_log_method(expr.orelse)
    return (
        isinstance(expr, ast.Attribute)
        and isinstance(expr.value, ast.Name)
        and expr.value.id.lstrip("_").startswith("log")
    )


def _is_logger(values: list[ast.expr]) -> bool:
    """Whether a local is only ever bound to a log method."""
    return bool(values) and all(_is_log_method(value) for value in values)


def _sources() -> dict[str, str]:
    files: dict[str, str] = {}
    for file in sorted(SRC.rglob("*.py")):
        path = file.relative_to(SRC).as_posix()
        if not path.startswith(SKIPPED):
            files[path] = file.read_text(encoding="utf-8")
    return files


def walk(sources: dict[str, str]) -> list[Sent]:
    trees = {path: ast.parse(source) for path, source in sources.items()}
    walker = _Walk({_module_of(path): _string_constants(tree) for path, tree in trees.items()})
    found = [sent for path, tree in trees.items() for sent in walker.file(path, tree)]
    return sorted(found, key=lambda sent: (sent.path, sent.line, sent.name))


def problems(sent: list[Sent]) -> list[str]:
    """What the registry does not know, one line per call site."""
    registered = set(events.event_names())
    prefixes = {family.prefix for family in events.FAMILIES}
    found: list[str] = []
    for item in sent:
        if (item.path, item.name) in NOT_EVENTS:
            continue
        if item.is_prefix and item.name not in prefixes:
            found.append(
                f"{item.where()} builds event names from the prefix {item.name!r}, which is "
                f"no family's: add an EventFamily to FAMILIES in {REGISTRY_FILE}"
            )
        elif not item.is_prefix and item.name not in registered:
            found.append(
                f"{item.where()} sends {item.name!r}, which the event registry does not know: "
                f"add it to FIXED_EVENTS in {REGISTRY_FILE}"
            )
    return found


@pytest.fixture(scope="module")
def sent() -> list[Sent]:
    return walk(_sources())


def test_every_event_name_the_code_sends_is_registered(sent: list[Sent]) -> None:
    found = problems(sent)
    assert found == [], "\n".join(found)


def test_every_call_listed_as_not_an_event_is_still_there(sent: list[Sent]) -> None:
    found = {(item.path, item.name) for item in sent}
    assert sorted(set(NOT_EVENTS) - found) == []


def test_every_fixed_name_is_sent_somewhere(sent: list[Sent]) -> None:
    # The other way round: a registered name nothing sends is advertised in
    # ``hello-ok`` for nothing (as five names were before the registry).
    literal = {item.name for item in sent if not item.is_prefix}
    assert sorted(events.FIXED_EVENTS - literal) == []


def test_every_family_prefix_is_built_somewhere(sent: list[Sent]) -> None:
    built = {item.name for item in sent if item.is_prefix}
    assert {family.prefix for family in events.FAMILIES} <= built


def test_the_walk_still_finds_the_ways_names_are_written(sent: list[Sent]) -> None:
    # One known emitter per way of writing a name: if one goes, the walk broke.
    found = {(item.path, item.name, item.is_prefix) for item in sent}
    assert ("gateway/websocket.py", "tick", False) in found  # a one-word literal
    assert ("gateway/rpc_projects.py", "projects.changed", False) in found  # a dotted literal
    assert ("gateway/task_runtime.py", "task.", True) in found  # an f-string
    assert ("gateway/rpc_activity.py", "sessions.diff_notes.changed", False) in found  # a constant
    assert ("application/approval_queue.py", "approval.requested", False) in found  # imported
    assert ("gateway/boot.py", "session.event.", True) in found  # a local variable


FIXTURE = """
from agentos.app_events import IMPORTED_EVENT

LOCAL_EVENT = "fixture.local"

async def send(conn, registry, emitter, kind):
    await conn.send_event("fixture.literal", {})
    await registry.broadcast(LOCAL_EVENT, {})
    await registry.broadcast_control(IMPORTED_EVENT)
    await emitter("agent:main:x", f"fixture.family.{kind}", {})
    name = "fixture.local_variable" if kind else "sessions.changed"
    conn.post_event(name)
    await conn.send_event("sessions.changed", {})
    await conn.send_event(kind, {})  # forwarded: checked at runtime
    log.info("fixture.log_line")  # not a helper
"""


def test_the_guard_fails_on_unregistered_names_in_a_source() -> None:
    sources = {
        "gateway/fixture.py": FIXTURE,
        "app_events.py": 'IMPORTED_EVENT = "fixture.imported"\n',
    }
    found = problems(walk(sources))
    assert found == [
        "src/agentos/gateway/fixture.py:7 (send_event) sends 'fixture.literal', which the "
        f"event registry does not know: add it to FIXED_EVENTS in {REGISTRY_FILE}",
        "src/agentos/gateway/fixture.py:8 (broadcast) sends 'fixture.local', which the "
        f"event registry does not know: add it to FIXED_EVENTS in {REGISTRY_FILE}",
        "src/agentos/gateway/fixture.py:9 (broadcast_control) sends 'fixture.imported', "
        "which the event registry does not know: add it to FIXED_EVENTS in "
        f"{REGISTRY_FILE}",
        "src/agentos/gateway/fixture.py:10 (emitter) builds event names from the prefix "
        "'fixture.family.', which is no family's: add an EventFamily to FAMILIES in "
        f"{REGISTRY_FILE}",
        "src/agentos/gateway/fixture.py:12 (post_event) sends 'fixture.local_variable', "
        "which the event registry does not know: add it to FIXED_EVENTS in "
        f"{REGISTRY_FILE}",
    ]


def test_the_guard_accepts_registered_names_and_family_prefixes() -> None:
    source = (
        "async def send(conn, kind):\n"
        '    await conn.send_event("tick", {})\n'
        '    await conn.send_event(f"session.event.{kind}", {})\n'
        '    await conn.send_event(f"session.event.task_group.{kind}", {})\n'
    )
    assert problems(walk({"gateway/fixture.py": source})) == []


# --- the registry itself ---------------------------------------------------


def test_families_follow_their_source_of_truth() -> None:
    from agentos.engine.types import RepetitionStopEvent
    from agentos.session.models import AgentTaskStatus

    names = set(events.event_names())
    assert {f"task.{status.value}" for status in AgentTaskStatus} <= names
    assert f"session.event.{RepetitionStopEvent().kind}" in names
    for phase in ("waiting", "synthesizing", "done", "failed"):
        assert f"session.event.task_group.{phase}" in names


def test_event_names_are_sorted_and_unique() -> None:
    names = events.event_names()
    assert names == sorted(set(names))
    assert events.FIXED_EVENTS <= set(names)


def test_names_advertised_before_the_registry_but_never_sent_are_gone() -> None:
    names = set(events.event_names())
    assert names.isdisjoint({"agent", "session.message", "presence", "heartbeat", "cron"})


# --- the runtime check ------------------------------------------------------


def test_off_checks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "off")

    def boom() -> frozenset[str]:
        raise AssertionError("the registry was read")

    monkeypatch.setattr(events, "_registered", boom)
    events.check_event("not.registered")


def test_strict_rejects_an_unregistered_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")
    events.check_event("sessions.changed")
    with pytest.raises(events.UnregisteredEventError, match="add it to FIXED_EVENTS"):
        events.check_event("not.registered")
    assert events.take_rejected() == ["not.registered"]
    assert events.take_rejected() == []


def test_observe_logs_an_unregistered_name_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "observe")
    monkeypatch.setattr(events, "_reported", set())
    with structlog.testing.capture_logs() as logs:
        events.check_event("not.registered")
        events.check_event("not.registered")
        events.check_event("sessions.changed")
    assert logs == [
        {
            "event": "gateway.event_unregistered",
            "event_name": "not.registered",
            "log_level": "warning",
        }
    ]


def test_observe_never_raises_even_when_the_registry_breaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "observe")

    def boom() -> frozenset[str]:
        raise RuntimeError("broken registry")

    monkeypatch.setattr(events, "_registered", boom)
    events.check_event("sessions.changed")
