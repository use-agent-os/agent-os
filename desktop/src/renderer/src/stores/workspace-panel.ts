import { create } from 'zustand'
import type { FilesReveal } from '@/lib/workspace-files-view'
import {
  clampPanelWidth,
  PANEL_DEFAULT,
  panelLayout,
  type PanelLayout,
} from '~/views/workspace/layout'
// A cycle on purpose: the two stores call each other only from actions, never
// while either module is still loading. The panel closes the other sheets
// when it opens; they close the panel when it is a sheet (the one-sheet rule).
import { useUi } from './ui'

/**
 * The workspace panel (design.md D2): one Files tab and one Browser tab,
 * beside the chat or over the window. Open, tab and preferred width survive
 * a relaunch; the rest is for this run of the app.
 */

export type WorkspaceTab = 'files' | 'browser'

const OPEN_KEY = 'agentos-desktop.workspacePanel.open'
const TAB_KEY = 'agentos-desktop.workspacePanel.tab'
const WIDTH_KEY = 'agentos-desktop.workspacePanel.width'

/** The agent whose workspace Files shows when no conversation is open. */
export const UNBOUND_AGENT = 'main'

function read(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function write(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    /* storage unavailable */
  }
}

function loadOpen(): boolean {
  return read(OPEN_KEY) === 'true'
}

function loadTab(): WorkspaceTab {
  return read(TAB_KEY) === 'browser' ? 'browser' : 'files'
}

function loadWidth(): number {
  const raw = read(WIDTH_KEY)
  return raw === null || raw.trim() === '' ? PANEL_DEFAULT : clampPanelWidth(Number(raw))
}

/**
 * Where the panel puts focus once it is on screen. `tab`: the selected tab's
 * button (a deliberate open: toggle, shortcut, sidebar row, "Open in
 * Browser"). `reveal`: nothing; the Files tab focuses what it reveals.
 */
export interface FocusRequest {
  target: 'tab' | 'reveal'
  nonce: number
}

export interface WorkspacePanelState {
  open: boolean
  tab: WorkspaceTab
  /** The preferred width beside the chat. A concession never rewrites it. */
  width: number
  /** The user expanded the panel over the window. Not persisted; a close resets it. */
  expanded: boolean
  /** The session the chat view shows (also a new one not sent yet); null off a session route. */
  sessionKey: string | null
  /** That session's agent; `main` with no session bound. */
  agentId: string
  /** A one-shot request for Files to show a path; a new nonce asks again. */
  reveal: FilesReveal | null
  /**
   * The width of the Chat-mode frame the panel can sit in, published by the
   * session route; null where there is none (Trading mode, other routes).
   */
  dockFrame: number | null
  /** Set by a deliberate open; the panel answers each nonce once. */
  focusRequest: FocusRequest | null
  /** The control that opened the panel: focus goes back to it on close. */
  opener: HTMLElement | null

  /** Open on `tab` (a deliberate open). Closes Jobs, Skills and Settings. */
  show(tab: WorkspaceTab, opener?: HTMLElement | null): void
  /** ⌘\ and the strip toggle: open on the last tab, or close. */
  toggle(opener?: HTMLElement | null): void
  /** ⇧⌘E / ⇧⌘B and the sidebar rows: close when that tab is showing, else open on it. */
  toggleTab(tab: WorkspaceTab, opener?: HTMLElement | null): void
  /** A deliberate close: focus goes back to the opener when focus was in the panel. */
  close(): void
  /** Closed as a side effect (the one-sheet rule): focus is left alone. */
  dismiss(): void
  selectTab(tab: WorkspaceTab): void
  setExpanded(expanded: boolean): void
  /** A new preferred width; `persist` when the gesture that set it has ended. */
  setWidth(width: number, persist?: boolean): void
  /** Persist the preferred width (a drag ended). */
  commitWidth(): void
  bind(sessionKey: string, agentId: string): void
  /** Drop the binding, if it is still this session's. */
  unbind(sessionKey: string): void
  /** Open Files on `path` (a workspace-relative path; `''` is the root). */
  revealPath(path: string, opener?: HTMLElement | null): void
  setDockFrame(width: number | null): void
}

/** Where the panel goes and how wide it is, from the state as it is now. */
export function selectLayout(
  s: Pick<WorkspacePanelState, 'dockFrame' | 'width' | 'expanded'>,
): PanelLayout {
  return panelLayout({ frameWidth: s.dockFrame, preferred: s.width, expanded: s.expanded })
}

/** Whether the panel is open and presented as a sheet right now. */
export function panelIsSheet(): boolean {
  const s = useWorkspacePanel.getState()
  return s.open && selectLayout(s).presentation === 'sheet'
}

/** The toaster's distance from the window's edges (sonner's own default). */
export const TOAST_EDGE = 24

/**
 * How far from the window's right edge toasts sit. Beside the chat the panel
 * takes the window's right edge, and a toast there would land on the panel's
 * footer: toasts go to the chat column's bottom-right instead, offset by the
 * width the panel shows. Closed or a sheet: undefined, toasts where they are.
 */
export function toastRightOffset(
  s: Pick<WorkspacePanelState, 'open' | 'dockFrame' | 'width' | 'expanded'>,
): number | undefined {
  if (!s.open) return undefined
  const layout = selectLayout(s)
  return layout.presentation === 'side' ? TOAST_EDGE + layout.width : undefined
}

/**
 * The one-sheet rule from the other side: Jobs, Skills and Settings call
 * this as they open. A sheet-presented panel closes; one beside the chat
 * stays where it is.
 */
export function closePanelIfSheet(): void {
  if (panelIsSheet()) useWorkspacePanel.getState().dismiss()
}

let nonce = 0
const next = () => (nonce += 1)

/** The other sheets go when the panel is opened, wherever it is presented. */
function closeOtherSheets(): void {
  const ui = useUi.getState()
  if (ui.jobsOpen || ui.skillsOpen || ui.settingsOpen) {
    useUi.setState({ jobsOpen: false, skillsOpen: false, skillsStatus: null, settingsOpen: false })
  }
}

function otherSheetOpen(): boolean {
  const ui = useUi.getState()
  return ui.jobsOpen || ui.skillsOpen || ui.settingsOpen
}

function focusIsInPanelOrNowhere(): boolean {
  const active = document.activeElement
  if (!active || active === document.body) return true
  return Boolean(active.closest('#workspace-panel'))
}

export const useWorkspacePanel = create<WorkspacePanelState>((set, get) => ({
  open: loadOpen(),
  tab: loadTab(),
  width: loadWidth(),
  expanded: false,
  sessionKey: null,
  agentId: UNBOUND_AGENT,
  reveal: null,
  dockFrame: null,
  focusRequest: null,
  opener: null,

  show: (tab, opener) => {
    closeOtherSheets()
    write(OPEN_KEY, 'true')
    write(TAB_KEY, tab)
    set({
      open: true,
      tab,
      focusRequest: { target: 'tab', nonce: next() },
      // Re-showing an open panel keeps the control that first opened it.
      opener: get().open ? get().opener : (opener ?? activeElement()),
    })
  },
  toggle: (opener) => {
    const s = get()
    if (s.open && !otherSheetOpen()) s.close()
    else s.show(s.tab, opener)
  },
  toggleTab: (tab, opener) => {
    const s = get()
    if (s.open && s.tab === tab && !otherSheetOpen()) s.close()
    else s.show(tab, opener)
  },
  close: () => {
    const { open, opener } = get()
    if (!open) return
    if (focusIsInPanelOrNowhere()) {
      if (opener?.isConnected && !opener.closest('#workspace-panel')) opener.focus()
      else useUi.getState().requestComposerFocus()
    }
    get().dismiss()
  },
  dismiss: () => {
    if (!get().open) return
    write(OPEN_KEY, 'false')
    set({ open: false, expanded: false, reveal: null, opener: null, focusRequest: null })
  },
  selectTab: (tab) => {
    if (get().tab === tab) return
    write(TAB_KEY, tab)
    set({ tab })
  },
  setExpanded: (expanded) => set({ expanded }),
  setWidth: (width, persist = false) => {
    const clamped = clampPanelWidth(width)
    if (persist) write(WIDTH_KEY, String(clamped))
    if (clamped !== get().width) set({ width: clamped })
  },
  commitWidth: () => write(WIDTH_KEY, String(get().width)),
  bind: (sessionKey, agentId) => {
    const s = get()
    if (s.sessionKey === sessionKey && s.agentId === agentId) return
    set({ sessionKey, agentId, reveal: null })
  },
  unbind: (sessionKey) => {
    if (get().sessionKey !== sessionKey) return
    set({ sessionKey: null, agentId: UNBOUND_AGENT, reveal: null })
  },
  revealPath: (path, opener) => {
    closeOtherSheets()
    write(OPEN_KEY, 'true')
    write(TAB_KEY, 'files')
    set({
      open: true,
      tab: 'files',
      reveal: { path, nonce: next() },
      focusRequest: { target: 'reveal', nonce: next() },
      opener: get().open ? get().opener : (opener ?? activeElement()),
    })
  },
  setDockFrame: (dockFrame) => {
    if (get().dockFrame !== dockFrame) set({ dockFrame })
  },
}))

function activeElement(): HTMLElement | null {
  const active = document.activeElement
  return active instanceof HTMLElement && active !== document.body ? active : null
}

/** Back to a fresh, closed, unbound panel with nothing persisted (tests). */
export function resetWorkspacePanelForTests(): void {
  for (const key of [OPEN_KEY, TAB_KEY, WIDTH_KEY]) {
    try {
      localStorage.removeItem(key)
    } catch {
      /* storage unavailable */
    }
  }
  useWorkspacePanel.setState({
    open: false,
    tab: 'files',
    width: PANEL_DEFAULT,
    expanded: false,
    sessionKey: null,
    agentId: UNBOUND_AGENT,
    reveal: null,
    dockFrame: null,
    focusRequest: null,
    opener: null,
  })
}

/** The keys the panel persists under (tests and docs). */
export const WORKSPACE_PANEL_KEYS = { open: OPEN_KEY, tab: TAB_KEY, width: WIDTH_KEY } as const
