import { create } from 'zustand'
import { DEFAULT_SECTION, type SettingsSection } from '~/views/settings/sections'
import { closePanelIfSheet, useWorkspacePanel } from './workspace-panel'

export const SIDEBAR_MIN = 180
export const SIDEBAR_MAX = 420
export const SIDEBAR_DEFAULT = 220
/** Dragging narrower than this snaps the sidebar closed, like Finder. */
export const SIDEBAR_COLLAPSE_AT = 120

const WIDTH_KEY = 'agentos-desktop.sidebarWidth'

function loadWidth(): number {
  try {
    const raw = Number(localStorage.getItem(WIDTH_KEY))
    if (Number.isFinite(raw) && raw >= SIDEBAR_MIN && raw <= SIDEBAR_MAX) return raw
  } catch {
    /* storage unavailable */
  }
  return SIDEBAR_DEFAULT
}

function saveWidth(width: number): void {
  try {
    localStorage.setItem(WIDTH_KEY, String(width))
  } catch {
    /* storage unavailable */
  }
}

const FOLDERS_KEY = 'agentos-desktop.openFolders'

function loadOpenFolders(): ReadonlySet<string> {
  try {
    const raw = JSON.parse(localStorage.getItem(FOLDERS_KEY) || '[]')
    if (Array.isArray(raw)) return new Set(raw.filter((x) => typeof x === 'string'))
  } catch {
    /* storage unavailable or corrupt */
  }
  return new Set()
}

function saveOpenFolders(ids: ReadonlySet<string>): void {
  try {
    localStorage.setItem(FOLDERS_KEY, JSON.stringify([...ids]))
  } catch {
    /* storage unavailable */
  }
}

interface UiStore {
  sidebarOpen: boolean
  sidebarWidth: number
  sessionQuery: string
  /** The Scheduled jobs panel is a layer over the window, not a route. */
  jobsOpen: boolean
  /** Skills is the same kind of layer: browse, install, then back to the chat. */
  skillsOpen: boolean
  /** A status filter the Skills sheet should open on; read once on open. */
  skillsStatus: 'needs-setup' | null
  /** Settings is a sheet over the window too; remembers the section between opens. */
  settingsOpen: boolean
  settingsSection: SettingsSection
  /**
   * Text waiting to be dropped into the composer, written by Skills → "Use in
   * chat" and drained by the chat view once its composer is mounted. One-shot:
   * nothing is sent, the user still presses Return.
   */
  pendingPrompt: string | null
  /**
   * Bumped by a new-session action (⌘N, the chat's new-chat paths, the
   * sidebar's New session, the desk's "Start fresh"). The chat view focuses
   * its composer on every bump: it usually stays mounted across a new
   * session, so the composer's own focus-on-mount never runs again.
   */
  composerFocusRequest: number
  /**
   * ⇧⌘K asked for the sidebar's search field. One-shot: the field takes focus
   * once it is mounted (the sidebar may have been closed) and clears it.
   */
  searchFocusPending: boolean
  /** Project folders currently disclosed in the sidebar. */
  openFolders: ReadonlySet<string>
  /**
   * Folders whose "N more" was pressed: they list every chat, not just the
   * preview. For this run of the app only; a relaunch starts folded.
   */
  expandedFolders: ReadonlySet<string>
  /** The inline "new project" row is showing in the sidebar. */
  creatingProject: boolean
  toggleSidebar(): void
  setSidebarWidth(width: number): void
  resetSidebarWidth(): void
  setSessionQuery(q: string): void
  openJobs(): void
  closeJobs(): void
  toggleJobs(): void
  openSkills(): void
  /** Open Skills already filtered to the ones that need setup. */
  openSkillsNeedingSetup(): void
  closeSkills(): void
  toggleSkills(): void
  /** The workspace panel on Files (sidebar, ⇧⌘F): thin callers into stores/workspace-panel.ts. */
  openFiles(): void
  closeFiles(): void
  toggleFiles(opener?: HTMLElement | null): void
  openSettings(section?: SettingsSection): void
  closeSettings(): void
  toggleSettings(): void
  setSettingsSection(section: SettingsSection): void
  setPendingPrompt(text: string | null): void
  requestComposerFocus(): void
  /** Show the sidebar and put the caret in its search field (⇧⌘K). */
  requestSearchFocus(): void
  clearSearchFocus(): void
  toggleFolder(id: string): void
  setFolderOpen(id: string, open: boolean): void
  /** Replace the open set wholesale: the Projects header's collapse / expand all. */
  setOpenFolders(ids: Iterable<string>): void
  setFolderExpanded(id: string, expanded: boolean): void
  startCreatingProject(): void
  stopCreatingProject(): void
}

/** Chrome state. The sidebar width and open folders survive a relaunch. */
export const useUi = create<UiStore>((set) => ({
  sidebarOpen: true,
  sidebarWidth: loadWidth(),
  sessionQuery: '',
  jobsOpen: false,
  skillsOpen: false,
  skillsStatus: null,
  settingsOpen: false,
  settingsSection: DEFAULT_SECTION,
  pendingPrompt: null,
  composerFocusRequest: 0,
  searchFocusPending: false,
  openFolders: loadOpenFolders(),
  expandedFolders: new Set(),
  creatingProject: false,
  toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
  setSidebarWidth: (width) => {
    const clamped = Math.round(Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, width)))
    saveWidth(clamped)
    set({ sidebarWidth: clamped, sidebarOpen: true })
  },
  resetSidebarWidth: () => {
    saveWidth(SIDEBAR_DEFAULT)
    set({ sidebarWidth: SIDEBAR_DEFAULT, sidebarOpen: true })
  },
  setSessionQuery: (sessionQuery) => set({ sessionQuery }),
  // One sheet at a time: opening any of Jobs, Skills, Files or Settings closes
  // the others. The workspace panel counts only while it is a sheet: beside
  // the chat it stays where it is (closePanelIfSheet).
  openJobs: () => {
    closePanelIfSheet()
    set({ jobsOpen: true, skillsOpen: false, settingsOpen: false })
  },
  closeJobs: () => set({ jobsOpen: false }),
  toggleJobs: () => {
    closePanelIfSheet()
    set((s) => ({
      jobsOpen: !s.jobsOpen,
      skillsOpen: false,
      settingsOpen: false,
    }))
  },
  openSkills: () => {
    closePanelIfSheet()
    set({
      skillsOpen: true,
      skillsStatus: null,
      jobsOpen: false,
      settingsOpen: false,
    })
  },
  openSkillsNeedingSetup: () => {
    closePanelIfSheet()
    set({
      skillsOpen: true,
      skillsStatus: 'needs-setup',
      jobsOpen: false,
      settingsOpen: false,
    })
  },
  closeSkills: () => set({ skillsOpen: false, skillsStatus: null }),
  toggleSkills: () => {
    closePanelIfSheet()
    set((s) => ({
      skillsOpen: !s.skillsOpen,
      jobsOpen: false,
      settingsOpen: false,
    }))
  },
  // Files is the workspace panel's Files tab now; the panel closes the other
  // sheets itself.
  openFiles: () => useWorkspacePanel.getState().show('files'),
  closeFiles: () => useWorkspacePanel.getState().close(),
  toggleFiles: (opener) => useWorkspacePanel.getState().toggleTab('files', opener),
  openSettings: (section) => {
    closePanelIfSheet()
    set((s) => ({
      settingsOpen: true,
      jobsOpen: false,
      skillsOpen: false,
      settingsSection: section ?? s.settingsSection,
    }))
  },
  closeSettings: () => set({ settingsOpen: false }),
  toggleSettings: () => {
    closePanelIfSheet()
    set((s) => ({
      settingsOpen: !s.settingsOpen,
      jobsOpen: false,
      skillsOpen: false,
    }))
  },
  setSettingsSection: (settingsSection) => set({ settingsSection }),
  setPendingPrompt: (pendingPrompt) => set({ pendingPrompt }),
  requestComposerFocus: () => set((s) => ({ composerFocusRequest: s.composerFocusRequest + 1 })),
  requestSearchFocus: () => set({ sidebarOpen: true, searchFocusPending: true }),
  clearSearchFocus: () => set({ searchFocusPending: false }),
  toggleFolder: (id) =>
    set((s) => {
      const next = new Set(s.openFolders)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      saveOpenFolders(next)
      return { openFolders: next }
    }),
  setFolderOpen: (id, open) =>
    set((s) => {
      if (s.openFolders.has(id) === open) return s
      const next = new Set(s.openFolders)
      if (open) next.add(id)
      else next.delete(id)
      saveOpenFolders(next)
      return { openFolders: next }
    }),
  setOpenFolders: (ids) => {
    const next = new Set(ids)
    saveOpenFolders(next)
    set({ openFolders: next })
  },
  setFolderExpanded: (id, expanded) =>
    set((s) => {
      if (s.expandedFolders.has(id) === expanded) return s
      const next = new Set(s.expandedFolders)
      if (expanded) next.add(id)
      else next.delete(id)
      return { expandedFolders: next }
    }),
  startCreatingProject: () => set({ creatingProject: true, sidebarOpen: true }),
  stopCreatingProject: () => set({ creatingProject: false }),
}))
