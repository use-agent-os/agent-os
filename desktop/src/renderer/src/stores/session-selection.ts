import { create } from 'zustand'
import type { SessionRow } from './sessions'

/**
 * The ids from `anchor` to `id`, both included, in the order `order` shows
 * them. Just `id` when the anchor is not on screen; nothing when `id` is not.
 */
export function rangeKeys(order: readonly string[], anchor: string | null, id: string): string[] {
  const to = order.indexOf(id)
  if (to < 0) return []
  const from = anchor === null ? -1 : order.indexOf(anchor)
  if (from < 0) return [id]
  return order.slice(Math.min(from, to), Math.max(from, to) + 1)
}

interface SessionSelectionStore {
  /** The rows the sidebar shows right now, top to bottom, each once. */
  visible: readonly SessionRow[]
  /** Visible session keys in display order. */
  order: readonly string[]
  /** Selected session keys; always a subset of `visible`. */
  keys: ReadonlySet<string>
  /** Where a Shift-click range starts (a session key): the last row clicked without Shift. */
  anchor: string | null
  /** The rows the batch delete alert is asking about, until it goes. */
  pendingDelete: readonly SessionRow[] | null
  /** The list changed: drop whatever it no longer shows. */
  setVisible(visible: readonly SessionRow[]): void
  /** A plain click: nothing selected, and the row becomes the anchor. */
  click(key: string): void
  /** Cmd-click: in or out of the selection, and the new anchor. */
  toggle(key: string): void
  /** Shift-click: exactly the rows from the anchor to this one. */
  extend(key: string): void
  /** Replace the selection (a right-click outside it, the rows a delete kept). */
  select(keys: Iterable<string>): void
  /** Cmd+A: every row on screen. */
  selectAll(): void
  clear(): void
  askDelete(rows: readonly SessionRow[]): void
  closeDelete(): void
}

/**
 * Which sidebar rows are selected, the way Finder and Mail select in a list.
 * Kept apart from the open chat: a plain click still navigates and clears it.
 * Only rows on screen can be selected, so a delete never takes one unseen: a
 * search, a filter or a collapsed session that hides a row also deselects it.
 */
export const useSessionSelection = create<SessionSelectionStore>((set, get) => {
  const shown = (key: string) => get().visible.some((r) => r.key === key)
  return {
    visible: [],
    order: [],
    keys: new Set(),
    anchor: null,
    pendingDelete: null,
    setVisible: (visible) => {
      const { keys, anchor } = get()
      const order = visible.map((row) => row.key)
      const on = new Set(order)
      const kept = [...keys].filter((k) => on.has(k))
      set({
        visible,
        order,
        keys: kept.length === keys.size ? keys : new Set(kept),
        anchor: anchor !== null && order.includes(anchor) ? anchor : null,
      })
    },
    click: (key) => set({ keys: new Set(), anchor: key }),
    toggle: (key) => {
      if (!shown(key)) return
      const next = new Set(get().keys)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      set({ keys: next, anchor: key })
    },
    extend: (key) => {
      const { order, anchor } = get()
      const id = key
      const range = rangeKeys(order, anchor, id)
      if (range.length === 0) return
      set({
        keys: new Set(range),
        anchor: anchor !== null && order.includes(anchor) ? anchor : id,
      })
    },
    select: (keys) => {
      const next = new Set([...keys].filter(shown))
      const first = get().order.find((id) => next.has(id))
      set({ keys: next, anchor: first ?? get().anchor })
    },
    selectAll: () => set({ keys: new Set(get().visible.map((r) => r.key)) }),
    clear: () => {
      if (get().keys.size > 0) set({ keys: new Set() })
    },
    askDelete: (rows) => set({ pendingDelete: rows }),
    closeDelete: () => set({ pendingDelete: null }),
  }
})

/** The selected rows, in the order the sidebar shows them. */
export function selectedRows(
  state: Pick<SessionSelectionStore, 'visible' | 'keys'> = useSessionSelection.getState(),
): SessionRow[] {
  return state.visible.filter((r) => state.keys.has(r.key))
}
