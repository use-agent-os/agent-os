// Generated from src/agentos/gateway/contract/methods/work_change.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

export type WorkChangeApproveParams = {
  ticketId: string
  attempt: number
  commit: string
  approvalDigest: string
}

export type WorkChangeApproveResult = {
  change: WorkChange
  ticket: WorkTicket
  approved: boolean
}

/** One change of the code. What it is made of is null until its run has finished it. */
export type WorkChange = {
  ticketId: string
  attempt: number
  latestAttempt: number
  state: 'writing' | 'ready' | 'approved' | 'published' | 'discarded' | 'superseded' | 'failed'
  stateReason?: string | null
  repo: string
  number: number
  baseBranch?: string | null
  baseSha?: string | null
  parentSha?: string | null
  commit?: string | null
  head?: WorkChangeHead | null
  pull?: WorkChangePull | null
  title?: string | null
  body?: string | null
  reply?: string | null
  commitMessage?: string | null
  summary?: string | null
  note?: string | null
  files: WorkChangeFile[]
  linesAdded: number
  linesRemoved: number
  checks?: WorkChangeChecks | null
  approvalDigest?: string | null
  approvedAt?: number | null
  pushedAt?: number | null
  createdAt: number
  updatedAt: number
}

export type WorkChangeChecks = {
  state: 'passed' | 'failed' | 'timed_out' | 'not_started'
  command: string[]
  exitCode?: number | null
  durationMs: number
  output: string
  outputCut: boolean
  startedAt: number
}

export type WorkChangeFile = {
  path: string
  oldPath?: string | null
  status: 'added' | 'modified' | 'deleted' | 'renamed'
  added: number
  removed: number
  flags: string[]
}

/** Where the change is pushed to: a branch in the agent account's fork. */
export type WorkChangeHead = {
  owner: string
  repo?: string | null
  branch: string
}

export type WorkChangePull = {
  number: number
  url: string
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

export type WorkChangeDiffParams = {
  ticketId: string
  attempt: number
  path: string
}

export type WorkChangeDiffResult = {
  path: string
  oldPath?: string | null
  text: string
  totalBytes: number
}

export type WorkChangeDiscardParams = {
  ticketId: string
  attempt: number
}

export type WorkChangeDiscardResult = {
  change: WorkChange
  ticket: WorkTicket
  discarded: boolean
}

export type WorkChangeGetParams = {
  ticketId: string
  attempt?: number | null
}

export type WorkChangeGetResult = {
  change?: WorkChange | null
}

export type WorkChangeReviseParams = {
  ticketId: string
  attempt: number
  note: string
}

export type WorkChangeReviseResult = {
  ticket: WorkTicket
}

/** The methods `contract/methods/work_change.py` specifies. */
export type WorkChangeMethods = {
  'work.change.approve': { params: WorkChangeApproveParams; result: WorkChangeApproveResult }
  'work.change.diff': { params: WorkChangeDiffParams; result: WorkChangeDiffResult }
  'work.change.discard': { params: WorkChangeDiscardParams; result: WorkChangeDiscardResult }
  'work.change.get': { params: WorkChangeGetParams; result: WorkChangeGetResult }
  'work.change.revise': { params: WorkChangeReviseParams; result: WorkChangeReviseResult }
}
