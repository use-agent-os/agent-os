// Generated from src/agentos/gateway/contract/methods/work.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type WorkEventsParams = {
  limit?: number | null
  cursor?: string | null
  ticketId?: string | null
}

export type WorkEventsResult = {
  events: WorkEvent[]
  nextCursor?: string | null
}

export type WorkEvent = {
  eventId: string
  repoThread: string
  actorLogin: string
  actorId?: number | null
  mentioned: boolean
  decision: 'accepted' | 'joined' | 'would_accept' | 'refused'
  reason: string
  excerpt: string
  url: string
  ticketId?: string | null
  createdAt: number
  receivedAt: number
}

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type WorkStatusResult = {
  state: 'off' | 'blocked' | 'held' | 'failing' | 'ready'
  reason?: string | null
  repo?: string | null
  agentId?: string | null
  acceptMode: 'off' | 'observe'
  accountLogin?: string | null
  lastOkAt?: number | null
  lastError?: string | null
  failures: number
  nextPollAt?: number | null
  change: WorkChangeStatus
}

export type WorkChangeStatus = {
  state: 'off' | 'blocked' | 'ready'
  reason?: string | null
}

export type WorkStopParams = {
  ticketId: string
}

export type WorkStopResult = {
  ticket: WorkTicket
  stopped: boolean
}

export type WorkTicket = {
  ticketId: string
  repo: string
  number: number
  isPull: boolean
  title: string
  url: string
  stage: 'queued' | 'running' | 'replying' | 'answered' | 'needs_you' | 'stopped'
  stageReason?: string | null
  openedBy: string
  agentId: string
  sessionKey?: string | null
  attempt: number
  replyUrl?: string | null
  change?: WorkTicketChange | null
  createdAt: number
  updatedAt: number
  endedAt?: number | null
}

export type WorkTicketChange = {
  attempt: number
  state: 'writing' | 'ready' | 'approved' | 'published' | 'discarded' | 'superseded' | 'failed'
}

export type WorkTicketsParams = {
  limit?: number | null
  cursor?: string | null
  stage?: 'queued' | 'running' | 'replying' | 'answered' | 'needs_you' | 'stopped' | null
}

export type WorkTicketsResult = {
  tickets: WorkTicket[]
  nextCursor?: string | null
}

/** The methods `contract/methods/work.py` specifies. */
export type WorkMethods = {
  'work.events': { params: WorkEventsParams; result: WorkEventsResult }
  'work.status': { params: NoParams; result: WorkStatusResult }
  'work.stop': { params: WorkStopParams; result: WorkStopResult }
  'work.tickets': { params: WorkTicketsParams; result: WorkTicketsResult }
}
