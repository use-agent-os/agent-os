/**
 * Keeps the proposal store (`setup-proposals-store.ts`) current and carries
 * the operator's decisions. Loaded on demand: the console starts it after the
 * first hello, the desktop app imports it directly.
 *
 * Live updates come from `setup.proposal.created` / `.decided`, which the
 * gateway sends to proved operator connections only. A console that has not
 * unlocked approvals receives none, so the list is also read again every
 * `POLL_MS` while the tab is visible, and on every (re)connect. Reads are
 * allowed to an unproved console; decisions are not (`rpc_setup.py`).
 *
 * A gateway that predates the methods does not list them in its hello: the
 * store stays unsupported and no card is ever shown.
 */
import { noteRead, noteReadError, onAttentionRefresh } from '@/lib/attention-reads'
import { noteOperatorHello } from '@/lib/operator-standing'
import { useSetupProposals, type SetupProposal } from '@/lib/setup-proposals-store'
import { RpcError, type WsRpcClient } from '@/lib/ws-rpc'

export const SETUP_LIST_METHOD = 'setup.proposals.list'
export const POLL_MS = 20_000
const LIST_LIMIT = 50

type SetupRpc = Pick<WsRpcClient, 'call' | 'on' | 'methods' | 'state'>

function isProposal(value: unknown): value is SetupProposal {
  const p = value as Partial<SetupProposal> | null
  return !!p && typeof p.id === 'string' && typeof p.status === 'string'
}

/** Normalise a view from the wire: the collections a card reads are never missing. */
function normalise(raw: SetupProposal): SetupProposal {
  return {
    ...raw,
    operations: raw.operations ?? [],
    changes: raw.changes ?? [],
    risks: raw.risks ?? [],
    affected: { agents: raw.affected?.agents ?? [], channels: raw.affected?.channels ?? [] },
    requester: {
      agentId: raw.requester?.agentId ?? '',
      sessionKey: raw.requester?.sessionKey ?? null,
      callerKind: raw.requester?.callerKind ?? null,
    },
    requiresConsole: raw.requiresConsole === true,
    kind: raw.kind === 'revert' ? 'revert' : 'proposal',
    revertOf: raw.revertOf ?? null,
    revertedBy: raw.revertedBy ?? null,
    decidedAt: raw.decidedAt ?? null,
    decidedBy: raw.decidedBy ?? null,
    result: raw.result ?? null,
  }
}

async function load(rpc: SetupRpc): Promise<void> {
  const at = Date.now()
  try {
    const res = await rpc.call<{ proposals?: unknown[] }>(SETUP_LIST_METHOD, { limit: LIST_LIMIT })
    useSetupProposals.getState().replace((res?.proposals ?? []).filter(isProposal).map(normalise))
    noteRead('setup', at)
  } catch (error) {
    noteReadError('setup', at, error)
    // A connection the gateway binds to an agent (an exec window is open) may not
    // read; the card area then shows nothing but the standing says why.
    if (error instanceof RpcError && error.code === 'setup.operator_required') {
      useSetupProposals.getState().replace([])
      return
    }
    // Any other failure keeps what is on screen; the next poll tries again.
  }
}

/**
 * Start following the gateway. Returns the stop function. `hello` is the
 * handshake answer that led to loading this module (the console starts it
 * lazily after the first hello); later hellos arrive through the listener.
 */
export function startSetupSync(rpc: SetupRpc, hello?: unknown): () => void {
  const store = useSetupProposals.getState
  let timer: ReturnType<typeof setInterval> | null = null

  const onHello = (hello: unknown): void => {
    noteOperatorHello(hello)
    // `methods` is null when the gateway does not list them: try, a refusal hides the feature.
    const listed = rpc.methods
    const supported = listed === null ? true : listed.includes(SETUP_LIST_METHOD)
    store().setSupported(supported)
    if (supported) void load(rpc)
    else noteRead('setup', Date.now())
  }
  const poll = (): void => {
    if (rpc.state !== 'connected' || !store().supported) return
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    void load(rpc)
  }
  const upsert = (payload: unknown): void => {
    const proposal = (payload as { proposal?: unknown } | null)?.proposal
    if (isProposal(proposal)) store().upsert(normalise(proposal))
  }

  const offs = [
    rpc.on('_hello', onHello),
    rpc.on('setup.proposal.created', upsert),
    rpc.on('setup.proposal.decided', upsert),
    rpc.on('_state', (state) => {
      if (state === 'disconnected') store().reset()
    }),
    onAttentionRefresh('setup', () => {
      if (store().supported) return load(rpc)
    }),
  ]
  if (hello !== undefined) onHello(hello)
  timer = setInterval(poll, POLL_MS)
  return () => {
    offs.forEach((off) => off())
    if (timer) clearInterval(timer)
    timer = null
  }
}

// ── the operator's decisions ─────────────────────────────────────────────────

/** The refusal code of a failed call (`setup.hash_mismatch`, …), or null. */
export function rpcErrorCode(error: unknown): string | null {
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' && code ? code : null
}

/** Approve with the id and the content hash the card showed: the gateway re-checks both. */
export async function approveProposal(rpc: SetupRpc, proposal: SetupProposal): Promise<void> {
  try {
    const res = await rpc.call<{ proposal: SetupProposal }>('setup.proposals.approve', {
      id: proposal.id,
      contentHash: proposal.contentHash,
    })
    store(res.proposal)
  } catch (error) {
    await refresh(rpc, proposal.id)
    throw error
  }
}

export async function denyProposal(
  rpc: SetupRpc,
  proposal: SetupProposal,
  reason?: string,
): Promise<void> {
  try {
    const trimmed = reason?.trim()
    const res = await rpc.call<{ proposal: SetupProposal }>('setup.proposals.deny', {
      id: proposal.id,
      ...(trimmed ? { reason: trimmed } : {}),
    })
    store(res.proposal)
  } catch (error) {
    await refresh(rpc, proposal.id)
    throw error
  }
}

/**
 * Undo an applied proposal: the gateway applies the inverse change, or refuses
 * (the config changed since) with the paths in the error's details. Both
 * proposals are read again so the card shows the outcome.
 */
export async function undoProposal(rpc: SetupRpc, proposal: SetupProposal): Promise<SetupProposal> {
  try {
    const res = await rpc.call<{ proposal: SetupProposal }>('setup.proposals.revert', {
      id: proposal.id,
    })
    store(res.proposal)
    await refresh(rpc, proposal.id)
    return res.proposal
  } catch (error) {
    await refresh(rpc, proposal.id)
    throw error
  }
}

/** The safe restart the settings page uses: active turns drain first. */
export async function restartGatewaySafely(
  rpc: SetupRpc,
  sessionKey?: string | null,
): Promise<void> {
  await rpc.call('gateway.restart', {
    mode: 'safe',
    reason: 'setup',
    ...(sessionKey ? { key: sessionKey } : {}),
  })
}

function store(proposal: SetupProposal | undefined): void {
  if (proposal && isProposal(proposal)) useSetupProposals.getState().upsert(normalise(proposal))
}

/** Re-read one proposal (after a refusal it may have expired or gone stale). */
export async function refresh(rpc: SetupRpc, id: string): Promise<void> {
  try {
    const res = await rpc.call<{ proposal: SetupProposal }>('setup.proposals.get', { id })
    store(res.proposal)
  } catch {
    /* gone or unreadable: the next poll settles it */
  }
}

/** Load one proposal the transcript names (it may be older than the list's window). */
export async function ensureProposal(rpc: SetupRpc, id: string): Promise<void> {
  if (useSetupProposals.getState().items[id]) return
  await refresh(rpc, id)
}

// ── approving from a chat channel ────────────────────────────────────────────

/** A channel whose approvers decide with a one-time code, and who may be given one. */
export interface CodeChannel {
  channel: string
  approvers: string[]
}

/** The one-time code for one approver on one channel: shown once, never stored. */
export interface ApprovalCode {
  proposalId: string
  channel: string
  approver: string
  code: string
  command: string
  expiresAt: number
  attempts: number
}

/** Channels that approve with a code (email). Empty on a gateway without them. */
export async function loadCodeChannels(rpc: SetupRpc): Promise<CodeChannel[]> {
  try {
    const res = await rpc.call<{ codeChannels?: CodeChannel[] }>('setup.approvers.list', {})
    return (res?.codeChannels ?? []).filter((c) => c.channel && c.approvers?.length > 0)
  } catch {
    return []
  }
}

/** Mint the code (the gateway binds it to one approver and the proposal's content hash). */
export async function mintApprovalCode(
  rpc: SetupRpc,
  proposalId: string,
  channel: string,
  approver?: string,
): Promise<ApprovalCode> {
  return rpc.call<ApprovalCode>('setup.proposals.code', {
    id: proposalId,
    channel,
    ...(approver ? { approver } : {}),
  })
}
