// Generated from src/agentos/gateway/contract/methods/tasks.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type TasksActiveParams = {
  includeLive?: boolean | null
  includeRecent?: boolean | null
  recentLimit?: number | null
  kinds?: ('main' | 'channel' | 'subagent' | 'acp' | 'cron' | 'heartbeat' | 'memory')[] | null
}

export type TasksActiveResult = {
  tasks: TaskRow[]
  now: number
}

/** What a coding-agent harness is doing. Never its command, paths or process. */
export type AcpActivity = {
  kind?: string | null
  toolCalls: number
  turnElapsedS?: number | null
  live: boolean
  agentName?: string | null
}

export type TaskRow = {
  taskId: string
  sessionKey: string
  agentId: string
  kind: 'main' | 'channel' | 'subagent' | 'acp' | 'cron' | 'heartbeat' | 'memory'
  status: string
  queuedAt: number
  startedAt?: number | null
  finishedAt?: number | null
  parentSessionKey?: string | null
  title?: string | null
  currentTool?: string | null
  toolStartedAt?: number | null
  acpActivity?: AcpActivity | null
  usage: TaskUsage
  cancel?: 'session' | 'acp' | null
}

/** The session's running totals: they move when one of its turns ends. */
export type TaskUsage = {
  totalTokens: number
  costUsd: number
}

/** The methods `contract/methods/tasks.py` specifies. */
export type TasksMethods = {
  'tasks.active': { params: TasksActiveParams; result: TasksActiveResult }
}
