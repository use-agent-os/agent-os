import { create } from 'zustand'

const KEY = 'agentos-desktop.openSessions'
/** Sessions come and go; the newest this many open parents are remembered. */
const LIMIT = 500

function load(): ReadonlySet<string> {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '[]')
    if (Array.isArray(raw)) return new Set(raw.filter((x) => typeof x === 'string'))
  } catch {
    /* storage unavailable or corrupt */
  }
  return new Set()
}

function save(keys: ReadonlySet<string>): void {
  try {
    localStorage.setItem(KEY, JSON.stringify([...keys].slice(-LIMIT)))
  } catch {
    /* storage unavailable */
  }
}

interface SessionTreeStore {
  /** Sessions whose subagents show beneath them. Closed unless listed. */
  open: ReadonlySet<string>
  /**
   * Parents closed by hand while a search or a filter holds them open to
   * show a match. For that search only: never stored, cleared when it ends.
   */
  shut: ReadonlySet<string>
  setOpen(key: string, open: boolean): void
  /** Open each of these, one closed for a search too: the parents of the session on screen. */
  openAll(keys: readonly string[]): void
  setShut(key: string, shut: boolean): void
  clearShut(): void
}

/** Which sessions in the sidebar are disclosed. Survives a relaunch, like the open folders. */
export const useSessionTree = create<SessionTreeStore>((set, get) => ({
  open: load(),
  shut: new Set(),
  setOpen: (key, open) => {
    if (get().open.has(key) === open) return
    const next = new Set(get().open)
    if (open) next.add(key)
    else next.delete(key)
    save(next)
    set({ open: next })
  },
  openAll: (keys) => {
    const { open, shut } = get()
    if (keys.some((key) => shut.has(key))) {
      set({ shut: new Set([...shut].filter((key) => !keys.includes(key))) })
    }
    const missing = keys.filter((key) => !open.has(key))
    if (missing.length === 0) return
    const next = new Set([...open, ...missing])
    save(next)
    set({ open: next })
  },
  setShut: (key, shut) => {
    if (get().shut.has(key) === shut) return
    const next = new Set(get().shut)
    if (shut) next.add(key)
    else next.delete(key)
    set({ shut: next })
  },
  clearShut: () => {
    if (get().shut.size > 0) set({ shut: new Set() })
  },
}))

/** Re-read what is stored, as a relaunch would (tests). */
export function reloadSessionTree(): void {
  useSessionTree.setState({ open: load(), shut: new Set() })
}
