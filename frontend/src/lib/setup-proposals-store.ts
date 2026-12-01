/**
 * Setup proposals an agent filed (`setup.proposals.*`), as the console holds
 * them. The store is tiny on purpose: the attention badge reads it from the
 * initial bundle, while everything that fills or renders it (`setup-sync.ts`,
 * `setup-proposals.ts`, the cards) loads on demand.
 */
import { create } from 'zustand'

export type ProposalStatus = 'pending' | 'approved' | 'denied' | 'expired' | 'failed' | 'applied'

/** One typed operation as the agent filed it (snake_case, closed vocabulary). */
export interface SetupOperation {
  op: string
  [field: string]: unknown
}

export interface SetupChange {
  /** `agents.<id>`, `bindings.<match>`, `session_access`, … */
  path: string
  before: unknown
  after: unknown
}

export interface SetupResult {
  warnings?: unknown[]
  applied?: unknown
  restartRequired?: boolean
  restartReasons?: string[]
  /** An undo's agents that were removed, by id: their workspace folders stay on disk. */
  keptWorkspaces?: Record<string, string>
  error?: { code?: string; message?: string }
  reason?: string
}

/** The gateway's `view` of a proposal (camelCase; ms timestamps). */
export interface SetupProposal {
  id: string
  status: ProposalStatus
  /** Written by the agent: untrusted text, shown as such and never rendered as markup. */
  summary: string
  operations: SetupOperation[]
  changes: SetupChange[]
  risks: string[]
  affected: { agents: string[]; channels: string[] }
  requester: { agentId: string; sessionKey: string | null; callerKind: string | null }
  baseRevision: string
  contentHash: string
  createdAt: number
  expiresAt: number
  decidedAt: number | null
  /**
   * Chat channels cannot approve it: it widens session access, changes the
   * requesting agent's own definition, routes or persona files, or overwrites an
   * existing agent's persona files. Only the console decides.
   */
  requiresConsole?: boolean
  /** `revert` for the undo of an applied proposal; `revertOf` names that proposal. */
  kind?: 'proposal' | 'revert'
  revertOf?: string | null
  /** Set on an applied proposal once an undo was applied: the undo's id. */
  revertedBy?: string | null
  /**
   * Who decided: an operator connection (`surface` `control`, ...), a chat
   * approver (`surface` `channel` / `channel_code`, with the channel entry's name
   * and the approver's platform user id), or the gateway applying the operator's
   * own request at once (`surface` `auto`, with `origin`: the surface that turn
   * came from).
   */
  decidedBy: {
    kind?: string
    connId?: string
    surface?: string
    origin?: string
    channel?: string
    senderId?: string
  } | null
  result: SetupResult | null
}

interface SetupProposalsState {
  /** The gateway lists the methods (a hello from a gateway that predates them says no). */
  supported: boolean
  loaded: boolean
  items: Record<string, SetupProposal>
  /** Pages that need the page's single unlock bar even without a pending request (Settings → Agents). */
  unlockWanted: number
  setSupported(supported: boolean): void
  upsert(proposal: SetupProposal): void
  replace(proposals: SetupProposal[]): void
  reset(): void
}

export const useSetupProposals = create<SetupProposalsState>((set) => ({
  supported: false,
  loaded: false,
  items: {},
  unlockWanted: 0,
  setSupported: (supported) => set({ supported }),
  upsert: (proposal) => set((s) => ({ items: { ...s.items, [proposal.id]: proposal } })),
  replace: (proposals) =>
    set({ loaded: true, items: Object.fromEntries(proposals.map((p) => [p.id, p])) }),
  reset: () => set({ supported: false, loaded: false, items: {} }),
}))

/** Whether the page needs its unlock bar: a request waits, or a page asked for it. */
export const selectWantsUnlock = (s: {
  items: Record<string, SetupProposal>
  unlockWanted: number
}): boolean => s.unlockWanted > 0 || Object.values(s.items).some((p) => p.status === 'pending')

/** Proposals waiting for a decision, oldest first (what the badge and the inbox count). */
export function pendingProposals(
  items: Record<string, SetupProposal>,
  now: number = Date.now(),
): SetupProposal[] {
  return Object.values(items)
    .filter((p) => p.status === 'pending' && p.expiresAt > now)
    .sort((a, b) => a.createdAt - b.createdAt)
}
