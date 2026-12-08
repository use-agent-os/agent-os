"""Contract of the methods ``agentos.gateway.rpc_commands`` registers."""

from __future__ import annotations

from typing import Literal

from agentos.gateway.contract.spec import MethodSpec, WireModel


class CommandsListParams(WireModel):
    #: ``web_chat``, ``cli_gateway``, ``cli_standalone``, or a legacy name
    #: (``web``, ``tui``); ``web`` when absent.
    surface: str | None = None


class ArgumentChoice(WireModel):
    value: str
    description: str


class CommandExecution(WireModel):
    kind: Literal["rpc", "local"]
    action: str
    rpc_method: str | None = None


class SlashCommand(WireModel):
    name: str
    usage: str
    description: str
    aliases: list[str]
    argument_choices: list[ArgumentChoice]
    execution: CommandExecution
    #: Same as ``execution.rpc_method``; present only for RPC commands.
    rpc_method: str | None = None


class CommandsListResult(WireModel):
    #: The canonical surface name the list is for.
    surface: str
    commands: list[SlashCommand]


SPECS: dict[str, MethodSpec] = {
    "commands.list_for_surface": MethodSpec(params=CommandsListParams, result=CommandsListResult),
}

PENDING: frozenset[str] = frozenset()
