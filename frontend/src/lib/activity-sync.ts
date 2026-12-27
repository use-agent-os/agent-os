/**
 * Fills the activity store (`activity-inbox.ts`) from the gateway: read on
 * every hello and again on `activity.changed`, which the gateway sends when the
 * inbox changes (a child ends, a run fails, an item is marked read on any
 * device). A gateway without the method lists nothing here.
 */
import {
  useActivityInbox,
  type ActivityItem,
  type ActivityItemState,
  type ActivityKind,
} from '@/lib/activity-inbox'
import { noteRead, noteReadError, onAttentionRefresh } from '@/lib/attention-reads'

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
      const at = Date.now()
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
        noteRead('activity', at)
      } catch (error) {
        // An older gateway, or a refusal: nothing to list from here.
        if (!useActivityInbox.getState().loaded) useActivityInbox.getState().set([])
        noteReadError('activity', at, error)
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
    onAttentionRefresh('activity', () => loadActivityInbox(rpc)),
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
