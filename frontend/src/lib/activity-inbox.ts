/**
 * The gateway's "needs you" inbox (`activity.inbox`): what waits on the
 * operator, with read marks every client shares. The attention inbox takes
 * its approvals and questions from the live stores it already had, and the
 * rest from here: subagent / coding-agent runs that ended and scheduled runs
 * that failed or were held back, until they are marked read
 * (`activity.mark_read`).
 *
 * Loaded on every hello and again on `activity.changed`, which the gateway
 * sends when the inbox changes (a child ends, a run fails, an item is marked
 * read on any device). A gateway without the method lists nothing here.
 */
import { create } from 'zustand'

export type ActivityKind = 'approval' | 'question' | 'child' | 'cron'
export type ActivityItemState = 'needs_you' | 'done' | 'failed' | 'idle'

/** One `activity.inbox` item. `title` and `preview` may be an agent's text: data, never markup. */
export interface ActivityItem {
  id: string
  kind: ActivityKind
  state: ActivityItemState
  needsInput: boolean
  read: boolean
  createdAt: number | null
  sessionKey: string | null
  title: string
  preview: string
  parentKey?: string | null
  status?: string
  outcome?: string
  childKind?: string
  jobId?: string
  runId?: string
  approvalId?: string
  namespace?: string
  onceOnly?: boolean
  needsPerson?: boolean
}

interface ActivityState {
  /** Every unread item the gateway listed, newest first. */
  items: ActivityItem[]
  loaded: boolean
  /** Ids marked read here and not yet confirmed by a reload. */
  hidden: string[]
  /** The gateway's time of the list shown (its `now`): "mark all read" reaches what came in up to it. */
  asOf: number | null
  set(items: ActivityItem[], asOf?: number | null): void
  hide(ids: string[]): void
  unhide(ids: string[]): void
  reset(): void
}

export const useActivityInbox = create<ActivityState>((set) => ({
  items: [],
  loaded: false,
  hidden: [],
  asOf: null,
  set: (items, asOf = null) => set({ items, loaded: true, hidden: [], asOf }),
  hide: (ids) => set((s) => ({ hidden: [...new Set([...s.hidden, ...ids])] })),
  unhide: (ids) => set((s) => ({ hidden: s.hidden.filter((id) => !ids.includes(id)) })),
  reset: () => set({ items: [], loaded: false, hidden: [], asOf: null }),
}))

const KINDS: readonly ActivityKind[] = ['approval', 'question', 'child', 'cron']
const STATES: readonly ActivityItemState[] = ['needs_you', 'done', 'failed', 'idle']

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function optional(value: unknown): string | undefined {
  return typeof value === 'string' && value ? value : undefined
}

/** One wire item, or null when it is not one this client knows. */
export function parseActivityItem(raw: unknown): ActivityItem | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  const kind = r.kind as ActivityKind
  const state = r.state as ActivityItemState
  if (typeof r.id !== 'string' || !r.id || !KINDS.includes(kind) || !STATES.includes(state)) {
    return null
  }
  const created = Number(r.createdAt)
  return {
    id: r.id,
    kind,
    state,
    needsInput: r.needsInput === true,
    read: r.read === true,
    createdAt: r.createdAt != null && Number.isFinite(created) ? created : null,
    sessionKey: optional(r.sessionKey) ?? null,
    title: text(r.title),
    preview: text(r.preview),
    parentKey: optional(r.parentKey) ?? null,
    status: optional(r.status),
    outcome: optional(r.outcome),
    childKind: optional(r.childKind),
    jobId: optional(r.jobId),
    runId: optional(r.runId),
    approvalId: optional(r.approvalId),
    namespace: optional(r.namespace),
    onceOnly: r.onceOnly === true,
    needsPerson: r.needsPerson === true,
  }
}

interface CallRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

interface EventRpc extends CallRpc {
  on(event: string, handler: (...args: unknown[]) => void): () => void
}

let loading: Promise<void> | null = null
let again = false

/** Read the inbox; a call while one runs is folded into one more read after it. */
export function loadActivityInbox(rpc: CallRpc): Promise<void> {
  if (loading) {
    again = true
    return loading
  }
  loading = (async () => {
    do {
      again = false
      try {
        const answer = await rpc.call<{ items?: unknown; now?: unknown } | null>(
          'activity.inbox',
          {},
        )
        const items = (Array.isArray(answer?.items) ? answer.items : [])
          .map(parseActivityItem)
          .filter((item): item is ActivityItem => item !== null)
        const asOf = Number.isSafeInteger(answer?.now) ? (answer!.now as number) : null
        useActivityInbox.getState().set(items, asOf)
      } catch {
        // An older gateway, or a refusal: nothing to list from here.
        if (!useActivityInbox.getState().loaded) useActivityInbox.getState().set([])
      }
    } while (again)
  })().finally(() => {
    loading = null
  })
  return loading
}

/** Keep the store in step with one client's connection. Returns the disposer. */
export function bindActivityInbox(rpc: EventRpc): () => void {
  const offs = [
    rpc.on('_hello', () => void loadActivityInbox(rpc)),
    rpc.on('activity.changed', () => void loadActivityInbox(rpc)),
  ]
  return () => {
    for (const off of offs) off()
  }
}

/**
 * Mark items read for every client (or `'all'`: every unread item up to the
 * list's time, past the ones listed too, on the gateway). They leave the list
 * at once; when the gateway refuses, they come back and the error is thrown.
 */
export async function markActivityRead(rpc: CallRpc, ids: string[] | 'all'): Promise<void> {
  const store = useActivityInbox.getState()
  const targets =
    ids === 'all'
      ? store.items.filter((item) => !item.needsInput).map((item) => item.id)
      : ids.filter((id) => store.items.some((item) => item.id === id && !item.needsInput))
  if (targets.length === 0) return
  store.hide(targets)
  try {
    await rpc.call(
      'activity.mark_read',
      ids !== 'all'
        ? { ids: targets }
        : store.asOf !== null
          ? { all: true, before: store.asOf }
          : { all: true },
    )
  } catch (error) {
    useActivityInbox.getState().unhide(targets)
    throw error
  }
  await loadActivityInbox(rpc)
}

/** The unread items that can be marked read (ended children, failed or held-back runs). */
export function readableActivity(state: Pick<ActivityState, 'items' | 'hidden'>): ActivityItem[] {
  return state.items.filter((item) => !item.needsInput && !state.hidden.includes(item.id))
}
