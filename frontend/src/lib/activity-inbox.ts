/**
 * The gateway's "needs you" inbox (`activity.inbox`): what waits on the
 * operator, with read marks every client shares. The attention inbox takes
 * its approvals and questions from the live stores it already had, and the
 * rest from here: subagent / coding-agent runs that ended and scheduled runs
 * that failed or were held back, until they are marked read
 * (`activity.mark_read`).
 *
 * This module is the store and its types, all the initial bundle needs for
 * the attention badge. Reading and marking the list (`activity-sync.ts`) is
 * loaded on the first hello.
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

/** The unread items that can be marked read (ended children, failed or held-back runs). */
export function readableActivity(state: Pick<ActivityState, 'items' | 'hidden'>): ActivityItem[] {
  return state.items.filter((item) => !item.needsInput && !state.hidden.includes(item.id))
}
