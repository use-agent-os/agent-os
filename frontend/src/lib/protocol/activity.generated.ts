// Generated from src/agentos/gateway/contract/methods/activity.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type ActivityTimelineParams = {
  sessionKey?: string | null
  kinds?: ('turn' | 'tool' | 'subagent' | 'cron' | 'compaction' | 'error' | 'approval')[] | null
  before?: string | null
  limit?: number | null
}

export type ActivityTimelineResult = {
  events: TimelineEvent[]
  nextCursor?: string | null
  truncated: boolean
  now: number
}

export type TimelineEvent = {
  id: string
  ts: number
  kind: 'turn' | 'tool' | 'subagent' | 'cron' | 'compaction' | 'error' | 'approval'
  sessionKey?: string | null
  title?: string | null
  state: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'needs_you' | 'unknown'
  ref: TimelineRef
}

/** Ids to open and counts; never text an agent, a tool or a person wrote. */
export type TimelineRef = {
  taskId?: string | null
  runKind?: string | null
  phase?: 'queued' | 'start' | 'end' | null
  unnamed?: 'acp' | 'not_identifier' | 'unregistered' | null
  durationMs?: number | null
  agentId?: string | null
  childSessionKey?: string | null
  childKind?: 'subagent' | 'acp' | null
  endedAt?: number | null
  approvalId?: string | null
  namespace?: string | null
  removed?: number | null
  kept?: number | null
  tokensBefore?: number | null
  tokensAfter?: number | null
}

/** The methods `contract/methods/activity.py` specifies. */
export type ActivityMethods = {
  'activity.timeline': { params: ActivityTimelineParams; result: ActivityTimelineResult }
}
