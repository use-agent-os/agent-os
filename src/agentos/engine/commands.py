"""Unified slash-command registry.

Source of truth for slash commands across chat surfaces. Per-surface adapters
in ``cli/repl/commands.py``, ``channels/command_registry.py``, and the web
frontend consume this single registry so the visible command set stays in
lockstep across surfaces.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Surface(StrEnum):
    """Chat surface that may render a slash command.

    Legacy names remain as enum aliases for existing in-process callers. Use
    :func:`parse_surface` for user/input parsing so old values such as ``web``
    and ``tui`` normalize to the canonical surface names.
    """

    WEB_CHAT = "web_chat"
    CLI_GATEWAY = "cli_gateway"
    CLI_STANDALONE = "cli_standalone"
    CHANNEL = "channel"

    WEB = "web_chat"
    TUI = "cli_gateway"
    CLI = "cli_gateway"


_SURFACE_ALIASES = {
    "web": Surface.WEB_CHAT,
    "tui": Surface.CLI_GATEWAY,
    "cli": Surface.CLI_GATEWAY,
}


def parse_surface(value: str) -> Surface:
    """Parse canonical and legacy surface names."""
    normalized = value.strip().lower()
    if normalized in _SURFACE_ALIASES:
        return _SURFACE_ALIASES[normalized]
    try:
        return Surface(normalized)
    except ValueError as exc:
        valid = ", ".join(sorted({s.value for s in Surface} | set(_SURFACE_ALIASES)))
        raise ValueError(f"unknown surface {value!r}; valid: {valid}") from exc


# Per-envelope params builder for channel-mode dispatch. Kept as a generic
# Callable to avoid a cycle with agentos.gateway.routing.RouteEnvelope at
# import time — the channel dispatcher passes its own envelope and we only
# require attribute access (`session_key`).
#
# The second argument is the command's argument text — everything after the
# command word, already stripped, "" when the user typed the bare command. A
# factory that ignores it (most do) simply takes it and drops it.
ParamsFactory = Callable[[Any, str], dict[str, Any]]


@dataclass(frozen=True)
class ArgumentChoice:
    """One user-visible argument option for slash-command completion."""

    value: str
    description: str


class ExecutionKind(StrEnum):
    """How a surface executes a slash command."""

    RPC = "rpc"
    LOCAL = "local"


@dataclass(frozen=True)
class CommandExecution:
    """Per-surface execution metadata for a slash command."""

    kind: ExecutionKind
    action: str
    rpc_method: str | None = None
    rpc_params: ParamsFactory | None = None


@dataclass(frozen=True)
class CommandDef:
    """One slash command as visible across all surfaces it supports.

    The same `CommandDef` instance is shared by every surface that lists the
    command. Per-surface execution metadata describes whether a surface calls
    gateway RPC or handles the command locally.
    """

    name: str
    usage: str
    description: str
    execution: Mapping[Surface, CommandExecution]
    aliases: tuple[str, ...] = ()
    argument_choices: tuple[ArgumentChoice, ...] = ()

    @property
    def surfaces(self) -> frozenset[Surface]:
        """Return surfaces where this command has visible execution."""
        return frozenset(self.execution.keys())

    @property
    def rpc_method(self) -> str | None:
        """Deprecated channel RPC method compatibility projection."""
        execution = self.execution_for(Surface.CHANNEL)
        return execution.rpc_method if execution is not None else None

    @property
    def rpc_params(self) -> ParamsFactory | None:
        """Deprecated channel RPC params compatibility projection."""
        execution = self.execution_for(Surface.CHANNEL)
        return execution.rpc_params if execution is not None else None

    def execution_for(self, surface: Surface | str) -> CommandExecution | None:
        """Return execution metadata for a surface, if visible there."""
        parsed = parse_surface(surface) if isinstance(surface, str) else surface
        return self.execution.get(parsed)

    def words(self) -> tuple[str, ...]:
        """Return name + aliases. Used by completion machinery."""
        return (self.name, *self.aliases)


class SlashCommandRegistry:
    """Per-surface lookup, alias resolution, and stable help generation.

    The registry is constructed once with the canonical command tuple. All
    lookups normalize the input head (lowercase, strip leading whitespace)
    so callers can pass user-typed text directly. Result lists are
    alphabetically ordered by canonical name to keep snapshot tests stable.
    """

    def __init__(self, commands: tuple[CommandDef, ...]) -> None:
        self._commands: tuple[CommandDef, ...] = tuple(sorted(commands, key=lambda c: c.name))
        self._by_word: dict[str, CommandDef] = {}
        for cmd in self._commands:
            for word in cmd.words():
                lower = word.lower()
                if lower in self._by_word:
                    raise ValueError(
                        f"duplicate slash word {word!r}: {self._by_word[lower].name} vs {cmd.name}"
                    )
                self._by_word[lower] = cmd

    def for_surface(self, surface: Surface | str) -> tuple[CommandDef, ...]:
        parsed = parse_surface(surface) if isinstance(surface, str) else surface
        return tuple(c for c in self._commands if c.execution_for(parsed) is not None)

    def find(self, value: str, surface: Surface | str | None = None) -> CommandDef | None:
        head = value.strip().split(maxsplit=1)[0].lower() if value.strip() else ""
        if not head:
            return None
        cmd = self._by_word.get(head)
        if cmd is None:
            return None
        if surface is not None and cmd.execution_for(surface) is None:
            return None
        return cmd

    def help_lines(self, surface: Surface | str) -> list[str]:
        """Return ``["/name — description", ...]`` for the surface, sorted."""
        return [f"{c.name} — {c.description}" for c in self.for_surface(surface)]


# ---------------------------------------------------------------------------
# Canonical registry: every slash command shipped today across the three
# surfaces. Sourced from:
#   - cli/repl/commands.py REGISTRY (TUI, 17)
#   - channels/command_registry.py DEFAULT_COMMAND_REGISTRY (channel, 9)
#   - frontend/src/views/chat/useSlashCommands.tsx (web, 3)
# Where canonical name diverges (TUI's /clear vs web/channel's /reset),
# we pick the cross-surface name and demote the other to alias.
# ---------------------------------------------------------------------------


def _key(envelope: Any, _args: str = "") -> dict[str, str]:
    return {"key": envelope.session_key}


def _session_key(envelope: Any, _args: str = "") -> dict[str, str]:
    return {"sessionKey": envelope.session_key}


def _channel_commands(_envelope: Any, _args: str = "") -> dict[str, str]:
    return {"surface": Surface.CHANNEL.value}


def _empty(_envelope: Any, _args: str = "") -> dict[str, Any]:
    return {}


def _args(_envelope: Any, args: str = "") -> dict[str, str]:
    """The text after the command word; the handler reads the session from the route."""

    return {"args": args.strip()}


def _tier_hold(tier: str) -> ParamsFactory:
    def factory(envelope: Any, _args: str = "") -> dict[str, str]:
        return {"key": envelope.session_key, "tier": tier}

    return factory


def _model_hold(envelope: Any, args: str = "") -> dict[str, str]:
    """`/use <model-id>` — pin the route to a directly-named model.

    The id is passed through verbatim; ``router.hold.set`` is what checks it
    against the active provider's catalog, so a typo comes back as one readable
    error instead of a hold that fails every later turn.
    """

    return {"key": envelope.session_key, "model": args.strip()}


def _plan_mode(envelope: Any, args: str = "") -> dict[str, str]:
    """`/plan [off]` — enter plan mode, or leave it with the `off` argument."""

    mode = "off" if args.strip().lower() in {"off", "exit", "stop"} else "on"
    return {"key": envelope.session_key, "mode": mode}


def _goal_args(envelope: Any, args: str = "") -> dict[str, str]:
    """`/goal [objective | pause | resume | clear]` — the text is parsed by the gateway."""

    return {"key": envelope.session_key, "args": args.strip()}


def _session_name(envelope: Any, args: str = "") -> dict[str, str]:
    """`/rename <name>` — label the current session so it is easy to find.

    The name is forwarded verbatim; ``sessions.rename`` normalizes it
    (whitespace collapse, length cap) and reads an empty string as "clear the
    custom name".
    """

    return {"key": envelope.session_key, "name": args.strip()}


def _rollback_args(envelope: Any, args: str = "") -> dict[str, str]:
    """`/rollback [list|diff <n>|<n> [path]] [--yes]` -- the text rides along verbatim.

    ``checkpoints.rollback`` parses it, so every surface shows the same replies.
    """

    return {"key": envelope.session_key, "args": args.strip()}


def _restart_mode(envelope: Any, args: str = "") -> dict[str, str]:
    """`/restart [force]` — drain the active turns (default) or cancel them.

    The session key travels along so the gateway can confirm in this chat
    once it is back; ``gateway.restart`` decides whether the caller may.
    """

    mode = "force" if args.strip().lower() == "force" else "safe"
    return {"key": envelope.session_key, "mode": mode, "reason": "slash_command"}


_W = Surface.WEB_CHAT
_T = Surface.CLI_GATEWAY
_S = Surface.CLI_STANDALONE
_C = Surface.CHANNEL


def _local(action: str) -> CommandExecution:
    return CommandExecution(kind=ExecutionKind.LOCAL, action=action)


def _rpc(method: str, params: ParamsFactory | None = None) -> CommandExecution:
    return CommandExecution(
        kind=ExecutionKind.RPC,
        action=method,
        rpc_method=method,
        rpc_params=params,
    )


_COMMANDS: tuple[CommandDef, ...] = (
    # ---- Cross-surface (web + tui + channel where applicable) -------------
    CommandDef(
        name="/new",
        usage="/new [title]",
        description="Start a new chat session.",
        execution={
            _W: _rpc("sessions.reset", _key),
            _T: _local("session.new"),
            _S: _local("session.new"),
            _C: _rpc("sessions.reset", _key),
        },
    ),
    CommandDef(
        name="/reset",
        usage="/reset",
        description="Clear the current conversation context.",
        execution={
            _W: _rpc("sessions.reset", _key),
            _T: _local("session.reset"),
            _S: _local("session.reset"),
            _C: _rpc("sessions.reset", _key),
        },
        aliases=("/clear",),
    ),
    CommandDef(
        name="/compact",
        usage="/compact",
        description="Compact older context in the current session.",
        execution={
            _W: _rpc("sessions.contextCompact", _key),
            _T: _local("session.compact"),
            _S: _local("session.compact"),
            _C: _rpc("sessions.contextCompact", _key),
        },
    ),
    # ---- Router tier holds (web + channel + cli) -------------------------
    # /c0-/c3 pin the Pilot Router to one configured tier for this session
    # (short-lived hold, same mechanism as the router_control tool); /auto
    # restores automatic routing. Tiers not present in the active router
    # config are rejected by the RPC (gateway) or the LOCAL handler
    # (standalone) with an operator-readable error. CLI surfaces reuse the
    # existing router.hold.* RPC when a gateway is reachable and hit the
    # in-process hold store directly under --standalone.
    *(
        CommandDef(
            name=f"/{tier}",
            usage=f"/{tier}",
            description=f"Pin the Pilot Router to tier {tier} for this session.",
            execution={
                _W: _rpc("router.hold.set", _tier_hold(tier)),
                _T: _rpc("router.hold.set", _tier_hold(tier)),
                _S: _local("router.hold.set"),
                _C: _rpc("router.hold.set", _tier_hold(tier)),
            },
        )
        for tier in ("c0", "c1", "c2", "c3")
    ),
    # `/use <model-id>` pins the route to a model that is not one of the four
    # configured tiers. It is a separate verb rather than an argument to
    # `/model`, whose argument already filters the listing — overloading it
    # would make `/model gpt` ambiguous between "show me the gpt models" and
    # "switch to gpt". The model rides on the default tier for its thinking
    # level and pricing baseline, and must belong to the active provider.
    CommandDef(
        name="/use",
        usage="/use <model-id>",
        description="Pin the route to a specific model for this session.",
        execution={
            _W: _rpc("router.hold.set", _model_hold),
            _T: _rpc("router.hold.set", _model_hold),
            _S: _local("router.hold.set_model"),
            _C: _rpc("router.hold.set", _model_hold),
        },
    ),
    CommandDef(
        name="/auto",
        usage="/auto",
        description="Restore automatic Pilot Router routing (clear tier hold).",
        execution={
            _W: _rpc("router.hold.clear", _key),
            _T: _rpc("router.hold.clear", _key),
            _S: _local("router.hold.clear"),
            _C: _rpc("router.hold.clear", _key),
        },
    ),
    # ---- TUI + Channel ----------------------------------------------------
    CommandDef(
        name="/help",
        usage="/help",
        description="Show available commands.",
        execution={
            _T: _local("help.show"),
            _S: _local("help.show"),
            _C: _rpc("commands.list_for_surface", _channel_commands),
        },
    ),
    CommandDef(
        name="/status",
        usage="/status",
        description="Show current session, model, and mode.",
        execution={
            _T: _local("status.show"),
            _S: _local("status.show"),
            _C: _rpc("status", _empty),
        },
        aliases=("/session",),
    ),
    CommandDef(
        name="/model",
        usage="/model [name]",
        description="List available models.",
        execution={
            _W: _rpc("models.list", _empty),
            _T: _local("model.list"),
            _S: _local("model.list"),
            _C: _rpc("models.list", _empty),
        },
    ),
    # ---- TUI only ---------------------------------------------------------
    CommandDef(
        name="/models",
        usage="/models",
        description="List available models (TUI variant).",
        execution={_T: _local("models.list")},
    ),
    CommandDef(
        name="/cost",
        usage="/cost",
        description="Show current REPL session usage.",
        execution={_T: _local("usage.cost"), _S: _local("usage.cost")},
    ),
    CommandDef(
        name="/usage",
        usage="/usage",
        description="Show gateway aggregate usage.",
        execution={
            _W: _rpc("usage.status"),
            _T: _rpc("usage.status"),
            _C: _rpc("usage.status", _empty),
        },
    ),
    CommandDef(
        name="/file",
        usage="/file <path> [prompt]",
        description="Upload a local file from this CLI machine.",
        execution={_T: _local("cli.file")},
    ),
    CommandDef(
        name="/save",
        usage="/save [file]",
        description="Export the current REPL transcript as markdown.",
        execution={_T: _local("transcript.save"), _S: _local("transcript.save")},
    ),
    CommandDef(
        name="/image",
        usage="/image <path> [prompt]",
        description="Attach an image and send a prompt.",
        execution={_T: _local("image.attach"), _S: _local("image.attach")},
    ),
    CommandDef(
        name="/path",
        usage="/path <path> [prompt]",
        description=(
            "Analyze a local path without uploading bytes; sends the path string as prompt text."
        ),
        execution={_T: _local("path.analyze"), _S: _local("path.analyze")},
    ),
    CommandDef(
        name="/approvals",
        usage="/approvals [reset]",
        description="Show or reset approval state.",
        execution={_T: _local("approvals.show")},
    ),
    CommandDef(
        name="/permissions",
        usage="/permissions [mode]",
        description="Show or set the session permission override.",
        # In a chat: only your own direct message, capped by permissions.owner_dm_mode
        # rules (rpc_permissions); anywhere else it answers with a refusal.
        execution={_T: _local("permissions.show"), _C: _rpc("permissions.chat", _args)},
        aliases=("/elevated",),
        argument_choices=(
            ArgumentChoice("off", "Clear session override; configured default resumes."),
            ArgumentChoice("on", "Host exec, approvals required."),
            ArgumentChoice(
                "bypass",
                "Host exec, approvals auto-granted; sensitive paths still blocked.",
            ),
            ArgumentChoice("full", "Host exec, approvals skipped; sensitive paths bypassed."),
            ArgumentChoice("status", "Show current session permissions override."),
        ),
    ),
    CommandDef(
        name="/forget",
        usage="/forget [target]",
        description="Clear cached approval decisions.",
        execution={_T: _local("approvals.forget")},
    ),
    CommandDef(
        name="/sessions",
        usage="/sessions [limit]",
        description="List recent sessions.",
        execution={_T: _local("sessions.list")},
    ),
    CommandDef(
        name="/resume",
        usage="/resume <id>",
        description="Resume an existing session.",
        execution={_T: _local("sessions.resume")},
    ),
    CommandDef(
        name="/delete",
        usage="/delete <id>",
        description="Delete a session.",
        execution={_T: _local("sessions.delete")},
    ),
    CommandDef(
        name="/rename",
        usage="/rename [name]",
        description="Rename the current session; no name clears it.",
        execution={
            _T: _local("session.rename"),
            _S: _local("session.rename"),
            _C: _rpc("sessions.rename", _session_name),
        },
    ),
    # ---- Plan mode (web + cli-gateway + channel) --------------------------
    # /plan flips the session into research-only planning; /plan off leaves
    # it (and is how a presented plan gets approved from text surfaces).
    # Standalone CLI has no gateway store, so the command is absent there.
    CommandDef(
        name="/plan",
        usage="/plan [off]",
        description="Toggle plan mode: research-only until the plan is approved.",
        execution={
            _W: _rpc("plan.mode.set", _plan_mode),
            _T: _rpc("plan.mode.set", _plan_mode),
            _C: _rpc("plan.mode.set", _plan_mode),
        },
        argument_choices=(ArgumentChoice("off", "Leave plan mode"),),
    ),
    # ---- Session goals (cli-gateway + channel) ----------------------------
    # The web console is not wired yet; the standalone CLI has no gateway
    # task queue to continue through.
    CommandDef(
        name="/goal",
        usage="/goal [objective] [--max-turns N] [--budget-tokens N]",
        description="Set a goal the agent keeps working on; pause, resume or clear it.",
        execution={
            _T: _rpc("goal.command", _goal_args),
            _C: _rpc("goal.command", _goal_args),
        },
        argument_choices=(
            ArgumentChoice("pause", "Stop continuing until resumed"),
            ArgumentChoice("resume", "Continue a paused, blocked or exhausted goal"),
            ArgumentChoice("clear", "Remove the goal"),
        ),
    ),
    # ---- File checkpoints (cli-gateway + standalone cli + channel) --------
    # Lists / diffs / restores the workspace snapshots taken before this
    # session's file-changing tool calls. Restoring needs --yes and is
    # refused from a channel (the RPC says so); the web console has no
    # entry yet.
    CommandDef(
        name="/rollback",
        usage="/rollback [list | diff <n> [path] | <n> [path] --yes]",
        description="List, diff or restore this session's file checkpoints.",
        execution={
            _T: _rpc("checkpoints.rollback", _rollback_args),
            _S: _local("checkpoints.rollback"),
            _C: _rpc("checkpoints.rollback", _rollback_args),
        },
        argument_choices=(
            ArgumentChoice("list", "List checkpoints, newest first"),
            ArgumentChoice("diff", "Show what changed since checkpoint <n>"),
        ),
    ),
    CommandDef(
        name="/exit",
        usage="/exit",
        description="Exit the REPL.",
        execution={_T: _local("repl.exit"), _S: _local("repl.exit")},
        aliases=("/quit",),
    ),
    CommandDef(
        name="/restart",
        usage="/restart [force]",
        description="Restart the gateway. Drains active turns first; 'force' cancels them.",
        execution={
            _W: _rpc("gateway.restart", _restart_mode),
            _C: _rpc("gateway.restart", _restart_mode),
        },
        argument_choices=(
            ArgumentChoice("force", "Cancel the active turns instead of draining them"),
        ),
    ),
    # ---- Channel only -----------------------------------------------------
    CommandDef(
        name="/abort",
        usage="/abort",
        description="Abort the in-progress turn.",
        execution={_C: _rpc("sessions.abort", _key)},
    ),
    CommandDef(
        name="/history",
        usage="/history",
        description="Show recent chat history.",
        execution={_C: _rpc("chat.history", _session_key)},
    ),
    CommandDef(
        name="/memory",
        usage="/memory",
        description="Show memory subsystem status.",
        execution={_C: _rpc("doctor.memory.status", _empty)},
    ),
    CommandDef(
        name="/skills",
        usage="/skills",
        description="List loaded skills.",
        execution={_C: _rpc("skills.list", _empty)},
    ),
)


DEFAULT_REGISTRY = SlashCommandRegistry(_COMMANDS)


__all__ = [
    "CommandDef",
    "CommandExecution",
    "DEFAULT_REGISTRY",
    "ExecutionKind",
    "ParamsFactory",
    "SlashCommandRegistry",
    "Surface",
    "parse_surface",
]
