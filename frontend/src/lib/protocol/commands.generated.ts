// Generated from src/agentos/gateway/contract/methods/commands.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type CommandsListParams = {
  surface?: string | null
}

export type CommandsListResult = {
  surface: string
  commands: SlashCommand[]
}

export type ArgumentChoice = {
  value: string
  description: string
}

export type CommandExecution = {
  kind: 'rpc' | 'local'
  action: string
  rpc_method?: string | null
}

export type SlashCommand = {
  name: string
  usage: string
  description: string
  aliases: string[]
  argument_choices: ArgumentChoice[]
  execution: CommandExecution
  rpc_method?: string | null
}

/** The methods `contract/methods/commands.py` specifies. */
export type CommandsMethods = {
  'commands.list_for_surface': { params: CommandsListParams; result: CommandsListResult }
}
