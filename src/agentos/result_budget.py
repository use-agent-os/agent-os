"""Shared tool runtime/result guard helpers.

The runtime guards apply at tool boundaries, not at skill boundaries, so
installed skills cannot bypass explicit per-call resource caps. Model-context
budgeting is handled later in the agent/provider request view.

Lives at the top level (rather than inside ``agentos.tools``) so that the
engine layer can import these helpers without triggering the tool-registry
side effect in ``agentos.tools.__init__``. See
``tests/test_public_tool_surface.py::test_engine_types_import_does_not_register_builtin_tools``.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import structlog

WEB_FETCH_MIN_MAX_CHARS = 100

logger = structlog.get_logger(__name__)


class ToolResultBudgetClass(StrEnum):
    EXTERNAL = "external"
    LOCAL = "local"
    ARTIFACT = "artifact"
    ERROR = "error"
    CONTROL = "control"
    UNKNOWN = "unknown"


EXTERNAL_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "http_request",
        "web_fetch",
        "web_search",
        "x_search",
    }
)

# Tools discovered from a configured MCP server are registered under this
# prefix (``agentos.mcp.discovery``). Their output is authored by that server,
# so it is external content however the server is reached. The spec carries
# ``result_budget_class="external"`` too; the prefix covers the call sites that
# only have a tool name to go on (provider-request compaction).
MCP_TOOL_PREFIX = "mcp_"

CONTROL_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "sessions_yield",
    }
)


# The single-result ceiling a policy has unless its caller sets one. It is a
# safety bound for dispatch callers the engine does not sit behind and for a
# hook's replacement result, not a context budget: it matches the most the
# tool-result store keeps of one result (8 MiB; a character is at least one
# byte), which is far above what the engine sends (160k chars at most on a
# derived budget) and above every built-in tool's own output limit. A result
# the engine could keep whole therefore passes dispatch unchanged. Pass
# ``None`` for no limit.
DEFAULT_MAX_SINGLE_TOOL_RESULT_CHARS = 8 * 1024 * 1024


@dataclass(frozen=True)
class ToolResultBudgetPolicy:
    max_single_tool_result_chars: int | None = DEFAULT_MAX_SINGLE_TOOL_RESULT_CHARS
    max_single_external_result_chars: int | None = DEFAULT_MAX_SINGLE_TOOL_RESULT_CHARS
    max_tool_result_chars_per_turn: int | None = None
    max_external_tool_result_chars_per_turn: int | None = None
    min_error_result_chars: int = 512
    min_control_result_chars: int = 512


DEFAULT_TOOL_RESULT_BUDGET_POLICY = ToolResultBudgetPolicy()


@dataclass(frozen=True)
class ToolRunBudgetPolicy:
    max_web_search_calls_per_turn: int | None = None
    max_web_fetch_calls_per_turn: int | None = None
    max_external_text_chars_per_turn: int | None = None
    max_single_fetch_chars: int | None = 50_000
    max_web_search_results: int | None = 10


DEFAULT_TOOL_RUN_BUDGET_POLICY = ToolRunBudgetPolicy()


def build_webresearch_tool_run_budget_policy(
    *,
    max_web_search_calls_per_turn: int | None = None,
    max_web_fetch_calls_per_turn: int | None = None,
    max_external_text_chars_per_turn: int | None = None,
    max_single_fetch_chars: int | None = 50_000,
    max_web_search_results: int | None = 10,
) -> ToolRunBudgetPolicy:
    """Build an explicit webresearch budget policy for benchmark/profile use.

    The defaults intentionally match the normal runtime: no per-turn call-count
    caps and no aggregate external-text cap. Callers must opt in to tighter
    limits by passing concrete values.
    """
    return ToolRunBudgetPolicy(
        max_web_search_calls_per_turn=max_web_search_calls_per_turn,
        max_web_fetch_calls_per_turn=max_web_fetch_calls_per_turn,
        max_external_text_chars_per_turn=max_external_text_chars_per_turn,
        max_single_fetch_chars=max_single_fetch_chars,
        max_web_search_results=max_web_search_results,
    )


class ToolRunBudgetExceededError(RuntimeError):
    """Raised when a tool call would exceed the per-turn run budget."""

    def __init__(self, tool_name: str, message: str) -> None:
        super().__init__(message)
        self.tool_name = tool_name


@dataclass(frozen=True)
class ToolRunBudgetReservation:
    tool_name: str
    arguments: dict[str, Any]
    reserved_external_text_chars: int = 0
    counted_as_fetch: bool = False
    counted_as_search: bool = False
    counted_as_external_text: bool = False


class ToolRunBudgetTracker:
    """Concurrency-safe per-turn accounting for tool calls and raw text."""

    def __init__(self, policy: ToolRunBudgetPolicy | None = None) -> None:
        self.policy = policy or DEFAULT_TOOL_RUN_BUDGET_POLICY
        self._lock = asyncio.Lock()
        self._web_search_calls_used = 0
        self._web_fetch_calls_used = 0
        self._external_text_chars_used = 0
        self._external_text_chars_reserved = 0

    async def reserve_tool_call(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolRunBudgetReservation:
        args = dict(arguments)
        if tool_name == "web_search":
            async with self._lock:
                self._check_call_budget(
                    tool_name=tool_name,
                    used=self._web_search_calls_used,
                    limit=self.policy.max_web_search_calls_per_turn,
                )
                self._check_external_text_available(tool_name)
                self._web_search_calls_used += 1
            return ToolRunBudgetReservation(
                tool_name=tool_name,
                arguments=args,
                counted_as_search=True,
                counted_as_external_text=True,
            )

        if tool_name not in EXTERNAL_TOOL_NAMES:
            return ToolRunBudgetReservation(tool_name=tool_name, arguments=args)

        async with self._lock:
            self._check_call_budget(
                tool_name=tool_name,
                used=self._web_fetch_calls_used,
                limit=self.policy.max_web_fetch_calls_per_turn,
            )
            reserved = self._reserve_external_text_budget(tool_name, args)
            self._web_fetch_calls_used += 1
            return ToolRunBudgetReservation(
                tool_name=tool_name,
                arguments=args,
                reserved_external_text_chars=reserved,
                counted_as_fetch=True,
                counted_as_external_text=True,
            )

    async def commit_tool_result(
        self,
        reservation: ToolRunBudgetReservation,
        content: Any,
    ) -> None:
        if not reservation.counted_as_external_text:
            return
        text = content if isinstance(content, str) else str(content)
        async with self._lock:
            self._release_external_reservation(reservation)
            self._external_text_chars_used += len(text)

    async def abort_tool_result(self, reservation: ToolRunBudgetReservation) -> None:
        if (
            not reservation.counted_as_fetch
            and not reservation.counted_as_search
            and not reservation.counted_as_external_text
        ):
            return
        async with self._lock:
            self._release_external_reservation(reservation)
            if reservation.counted_as_fetch:
                self._web_fetch_calls_used = max(0, self._web_fetch_calls_used - 1)
            if reservation.counted_as_search:
                self._web_search_calls_used = max(0, self._web_search_calls_used - 1)

    async def snapshot(self) -> dict[str, int]:
        async with self._lock:
            return {
                "web_search_calls_used": self._web_search_calls_used,
                "web_fetch_calls_used": self._web_fetch_calls_used,
                "external_text_chars_used": self._external_text_chars_used,
                "external_text_chars_reserved": self._external_text_chars_reserved,
            }

    def _reserve_external_text_budget(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> int:
        cap = self.policy.max_single_fetch_chars
        remaining = self._external_text_remaining()
        if remaining is not None:
            if remaining <= 0:
                self._raise_external_text_exhausted(tool_name)
            cap = remaining if cap is None else min(cap, remaining)
        if cap is None:
            return 0
        cap = max(0, int(cap))
        if tool_name == "web_fetch":
            if cap < WEB_FETCH_MIN_MAX_CHARS:
                raise ToolRunBudgetExceededError(
                    tool_name,
                    (
                        "web_fetch cannot enforce the remaining run budget below "
                        f"{WEB_FETCH_MIN_MAX_CHARS} characters."
                    ),
                )
            requested = arguments.get("max_chars")
            try:
                requested_int = int(requested) if requested is not None else None
            except (TypeError, ValueError):
                requested_int = None
            if requested_int is None or requested_int > cap:
                arguments["max_chars"] = cap
        self._external_text_chars_reserved += cap
        return cap

    def _external_text_remaining(self) -> int | None:
        total = self.policy.max_external_text_chars_per_turn
        if total is None:
            return None
        return total - self._external_text_chars_used - self._external_text_chars_reserved

    def _check_external_text_available(self, tool_name: str) -> None:
        remaining = self._external_text_remaining()
        if remaining is not None and remaining <= 0:
            self._raise_external_text_exhausted(tool_name)

    def _raise_external_text_exhausted(self, tool_name: str) -> None:
        total = self.policy.max_external_text_chars_per_turn
        raise ToolRunBudgetExceededError(
            tool_name,
            f"Tool '{tool_name}' exceeded the external text run budget ({total}).",
        )

    def _release_external_reservation(
        self,
        reservation: ToolRunBudgetReservation,
    ) -> None:
        if reservation.reserved_external_text_chars:
            self._external_text_chars_reserved = max(
                0,
                self._external_text_chars_reserved
                - reservation.reserved_external_text_chars,
            )

    @staticmethod
    def _check_call_budget(
        *,
        tool_name: str,
        used: int,
        limit: int | None,
    ) -> None:
        if limit is not None and used >= limit:
            raise ToolRunBudgetExceededError(
                tool_name,
                f"Tool '{tool_name}' exceeded the per-turn call budget ({limit}).",
            )


@dataclass(frozen=True)
class ToolResultBudgetDecision:
    content: str
    changed: bool
    original_chars: int
    returned_chars: int
    budget_class: ToolResultBudgetClass


class ToolResultBudgetTracker:
    """Concurrency-safe per-turn accounting for normalized result previews."""

    def __init__(self, policy: ToolResultBudgetPolicy | None = None) -> None:
        self.policy = policy or DEFAULT_TOOL_RESULT_BUDGET_POLICY
        self._lock = asyncio.Lock()
        self._tool_chars_used = 0
        self._external_chars_used = 0

    async def normalize(
        self,
        *,
        tool_name: str,
        content: str,
        budget_class: ToolResultBudgetClass,
        is_error: bool = False,
    ) -> ToolResultBudgetDecision:
        if not isinstance(content, str):
            content = str(content)
        if is_error and budget_class is not ToolResultBudgetClass.CONTROL:
            budget_class = ToolResultBudgetClass.ERROR
        if budget_class is ToolResultBudgetClass.ARTIFACT:
            return ToolResultBudgetDecision(
                content=content,
                changed=False,
                original_chars=len(content),
                returned_chars=len(content),
                budget_class=budget_class,
            )
        if budget_class is ToolResultBudgetClass.EXTERNAL:
            single_limit = self.policy.max_single_external_result_chars
        else:
            single_limit = self.policy.max_single_tool_result_chars

        original_chars = len(content)
        async with self._lock:
            limits: list[int] = []
            if single_limit is not None:
                limits.append(max(0, int(single_limit)))
            if self.policy.max_tool_result_chars_per_turn is not None:
                limits.append(
                    max(
                        0,
                        int(self.policy.max_tool_result_chars_per_turn)
                        - self._tool_chars_used,
                    )
                )
            if (
                budget_class is ToolResultBudgetClass.EXTERNAL
                and self.policy.max_external_tool_result_chars_per_turn is not None
            ):
                limits.append(
                    max(
                        0,
                        int(self.policy.max_external_tool_result_chars_per_turn)
                        - self._external_chars_used,
                    )
                )
            if not limits:
                return ToolResultBudgetDecision(
                    content=content,
                    changed=False,
                    original_chars=original_chars,
                    returned_chars=original_chars,
                    budget_class=budget_class,
                )

            allowed = max(0, min(limits))
            if budget_class is ToolResultBudgetClass.ERROR:
                floor = self.policy.min_error_result_chars
                if single_limit is not None:
                    floor = min(int(single_limit), floor)
                allowed = max(allowed, floor)
            elif budget_class is ToolResultBudgetClass.CONTROL:
                floor = self.policy.min_control_result_chars
                if single_limit is not None:
                    floor = min(int(single_limit), floor)
                allowed = max(allowed, floor)
            if original_chars <= allowed:
                self._tool_chars_used += original_chars
                if budget_class is ToolResultBudgetClass.EXTERNAL:
                    self._external_chars_used += original_chars
                return ToolResultBudgetDecision(
                    content=content,
                    changed=False,
                    original_chars=original_chars,
                    returned_chars=original_chars,
                    budget_class=budget_class,
                )

            compacted = compact_tool_result_content(
                tool_name=tool_name,
                content=content,
                max_preview_chars=allowed,
                budget_class=budget_class,
                is_error=is_error,
            )
            returned_chars = _preview_chars(compacted)
            self._tool_chars_used += returned_chars
            if budget_class is ToolResultBudgetClass.EXTERNAL:
                self._external_chars_used += returned_chars
            return ToolResultBudgetDecision(
                content=compacted,
                changed=True,
                original_chars=original_chars,
                returned_chars=returned_chars,
                budget_class=budget_class,
            )


# How much of a tool's result is written to the transcript.
#
# The default suits volatile output: a shell command's stdout is worth a
# preview and nothing more, and keeping the whole of it would grow the session
# store without ever being read again. Instructions are the opposite kind of
# payload. A skill body is the reason the model knows how to do the task at
# all, and a later turn that replays only its first characters is a turn
# working from an instruction sheet with the ending torn off.
#
# So a tool may register the ceiling its own results are kept under. Nothing is
# assumed about any tool that does not, which is every tool but one today.
_PERSISTED_RESULT_BUDGETS: dict[str, Callable[[], int]] = {}


def register_persisted_result_budget(tool_name: str, resolver: Callable[[], int]) -> None:
    """Declare the ceiling ``tool_name``'s results are persisted under.

    The resolver is called each time a result is persisted rather than once at
    registration, for two reasons: the value usually comes from config, which is
    not necessarily loaded when tools are registered, and config can be changed
    while the gateway runs. A resolver returning ``0`` means the tool's results
    are never truncated.
    """

    _PERSISTED_RESULT_BUDGETS[tool_name] = resolver


def clear_persisted_result_budgets() -> None:
    """Drop every registration. For tests, and for re-registering a tool set."""

    _PERSISTED_RESULT_BUDGETS.clear()


def persisted_result_max_chars(tool_name: str, *, default: int) -> int:
    """The persistence ceiling for ``tool_name``, or ``default`` if it declared none."""

    resolver = _PERSISTED_RESULT_BUDGETS.get(tool_name)
    if resolver is None:
        return default
    try:
        declared = resolver()
    except Exception:  # pragma: no cover - persisting a turn is never worth failing on
        logger.debug("persisted_result_budget.resolver_failed", tool=tool_name, exc_info=True)
        return default
    if not isinstance(declared, int):
        return default
    if declared == 0:
        return sys.maxsize
    if declared < 0:
        return default
    return declared


def resolve_budget_class(tool_name: str, explicit: Any = None) -> ToolResultBudgetClass:
    if isinstance(explicit, ToolResultBudgetClass):
        return explicit
    if isinstance(explicit, str):
        try:
            return ToolResultBudgetClass(explicit)
        except ValueError:
            pass
    if tool_name in CONTROL_TOOL_NAMES:
        return ToolResultBudgetClass.CONTROL
    # Node responses are external data, but node calls do not spend web fetches.
    if (
        tool_name == "node"
        or tool_name in EXTERNAL_TOOL_NAMES
        or tool_name.startswith(MCP_TOOL_PREFIX)
    ):
        return ToolResultBudgetClass.EXTERNAL
    return ToolResultBudgetClass.UNKNOWN


def clamp_tool_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    policy: ToolRunBudgetPolicy,
) -> dict[str, Any]:
    next_args = dict(arguments)
    if tool_name == "web_fetch":
        requested = next_args.get("max_chars")
        cap = policy.max_single_fetch_chars
        if isinstance(requested, int):
            value = max(100, requested)
            next_args["max_chars"] = min(value, cap) if cap is not None else value
        elif requested is None and cap is not None:
            next_args["max_chars"] = cap
    elif tool_name == "web_search":
        requested = next_args.get("max_results")
        cap = policy.max_web_search_results
        if isinstance(requested, int):
            value = max(1, requested)
            next_args["max_results"] = min(value, cap) if cap is not None else value
        elif requested is None and cap is not None:
            next_args["max_results"] = cap
    return next_args


def compact_tool_result_content(
    *,
    tool_name: str,
    content: str,
    max_preview_chars: int,
    budget_class: ToolResultBudgetClass,
    is_error: bool = False,
) -> str:
    max_preview_chars = max(0, max_preview_chars)
    original_chars = len(content)
    if budget_class is ToolResultBudgetClass.CONTROL:
        return _compact_control_json(
            tool_name=tool_name,
            content=content,
            max_preview_chars=max_preview_chars,
            original_chars=original_chars,
            budget_class=budget_class,
        )
    preview = content[:max_preview_chars]
    payload: dict[str, Any] = {
        "result_truncated": True,
        "result_original_chars": original_chars,
        "tool": tool_name,
        "is_error": bool(is_error),
        "preview": preview,
    }
    return json.dumps(payload, ensure_ascii=False)


def _compact_control_json(
    *,
    tool_name: str,
    content: str,
    max_preview_chars: int,
    original_chars: int,
    budget_class: ToolResultBudgetClass,
) -> str:
    try:
        payload = json.loads(content)
    except (TypeError, ValueError):
        preview = content[:max_preview_chars]
        return json.dumps(
            {
                "result_truncated": True,
                "result_original_chars": original_chars,
                "tool": tool_name,
                "preview": preview,
            },
            ensure_ascii=False,
        )
    if not isinstance(payload, dict):
        preview = content[:max_preview_chars]
        return json.dumps(
            {
                "result_truncated": True,
                "result_original_chars": original_chars,
                "tool": tool_name,
                "preview": preview,
            },
            ensure_ascii=False,
        )

    compacted = dict(payload)
    for key, value in list(compacted.items()):
        if isinstance(value, str) and len(value) > max_preview_chars:
            compacted[key] = value[:max_preview_chars]
    compacted["result_truncated"] = True
    compacted["result_original_chars"] = original_chars
    return json.dumps(compacted, ensure_ascii=False)


def _preview_chars(rendered: str) -> int:
    try:
        payload = json.loads(rendered)
    except (TypeError, ValueError):
        return len(rendered)
    if isinstance(payload, dict):
        preview = payload.get("preview")
        if isinstance(preview, str):
            return len(preview)
        head = payload.get("head")
        tail = payload.get("tail")
        if isinstance(head, str) or isinstance(tail, str):
            return len(head or "") + len(tail or "")
        if payload.get("result_truncated") is True:
            return _string_value_chars(payload)
    return len(rendered)


def _string_value_chars(payload: dict[str, Any]) -> int:
    total = 0
    for value in payload.values():
        if isinstance(value, str):
            total += len(value)
    return total
