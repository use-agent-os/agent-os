import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useUi } from './ui'
import {
  closePanelIfSheet,
  panelIsSheet,
  resetWorkspacePanelForTests,
  selectLayout,
  useWorkspacePanel,
  WORKSPACE_PANEL_KEYS,
} from './workspace-panel'

const panel = () => useWorkspacePanel.getState()

beforeEach(() => {
  resetWorkspacePanelForTests()
  useUi.setState({ jobsOpen: false, skillsOpen: false, settingsOpen: false })
})
afterEach(() => {
  document.body.innerHTML = ''
})

describe('workspace panel store', () => {
  it('starts closed on Files at the default width, bound to no session', () => {
    expect(panel()).toMatchObject({
      open: false,
      tab: 'files',
      width: 440,
      expanded: false,
      sessionKey: null,
      agentId: 'main',
      reveal: null,
    })
  })

  it('opens on a tab, and a tab shortcut closes it when that tab is showing', () => {
    panel().toggleTab('browser')
    expect(panel()).toMatchObject({ open: true, tab: 'browser' })
    panel().toggleTab('files')
    expect(panel()).toMatchObject({ open: true, tab: 'files' })
    panel().toggleTab('files')
    expect(panel().open).toBe(false)
  })

  it('toggles on its last tab', () => {
    panel().show('browser')
    panel().toggle()
    expect(panel().open).toBe(false)
    panel().toggle()
    expect(panel()).toMatchObject({ open: true, tab: 'browser' })
  })

  it('asks for focus on every deliberate open', () => {
    panel().show('files')
    const first = panel().focusRequest
    panel().show('browser')
    expect(first?.target).toBe('tab')
    expect(panel().focusRequest?.nonce).toBeGreaterThan(first!.nonce)
  })

  it('opening the panel closes Jobs, Skills and Settings, wherever it is presented', () => {
    panel().setDockFrame(1400)
    useUi.setState({ settingsOpen: true })
    panel().show('files')
    expect(useUi.getState().settingsOpen).toBe(false)
    useUi.setState({ skillsOpen: true, skillsStatus: 'needs-setup' })
    panel().toggleTab('browser')
    expect(useUi.getState()).toMatchObject({ skillsOpen: false, skillsStatus: null })
  })

  it('a tab shortcut over another sheet shows the panel instead of closing it', () => {
    panel().setDockFrame(1400)
    panel().show('files')
    useUi.setState({ jobsOpen: true })
    panel().toggleTab('files')
    expect(panel().open).toBe(true)
    expect(useUi.getState().jobsOpen).toBe(false)
  })

  it('reveals a path with a new request each time, on Files', () => {
    panel().show('browser')
    panel().revealPath('report/q3.md')
    const first = panel().reveal
    expect(panel()).toMatchObject({ open: true, tab: 'files' })
    expect(first).toEqual({ path: 'report/q3.md', nonce: expect.any(Number) })
    panel().revealPath('report/q3.md')
    // Same path, a new object and a new nonce: Files handles each one once.
    expect(panel().reveal).not.toBe(first)
    expect(panel().reveal!.nonce).toBeGreaterThan(first!.nonce)
    expect(panel().focusRequest?.target).toBe('reveal')
  })

  it('a close drops the expanded flag and any pending reveal', () => {
    panel().show('files')
    panel().setExpanded(true)
    panel().revealPath('a.md')
    panel().close()
    expect(panel()).toMatchObject({ open: false, expanded: false, reveal: null })
  })

  it('a close returns focus to the opener when focus was in the panel', () => {
    const opener = document.createElement('button')
    const inside = document.createElement('button')
    const host = document.createElement('div')
    host.id = 'workspace-panel'
    host.appendChild(inside)
    document.body.append(opener, host)
    panel().show('files', opener)
    inside.focus()
    panel().close()
    expect(document.activeElement).toBe(opener)
  })

  it('a close leaves focus alone when it is elsewhere, and asks for the composer otherwise', () => {
    const composer = document.createElement('textarea')
    document.body.appendChild(composer)
    panel().show('files', null)
    composer.focus()
    panel().close()
    expect(document.activeElement).toBe(composer)

    // The opener is gone: focus goes to the composer (through the chat view).
    const gone = document.createElement('button')
    document.body.appendChild(gone)
    panel().show('files', gone)
    gone.remove()
    ;(document.activeElement as HTMLElement | null)?.blur()
    const before = useUi.getState().composerFocusRequest
    panel().close()
    expect(useUi.getState().composerFocusRequest).toBe(before + 1)
  })

  it('binds to the session on screen and its agent, and unbinds only its own', () => {
    panel().bind('agent:research:webchat:a1', 'research')
    expect(panel()).toMatchObject({ sessionKey: 'agent:research:webchat:a1', agentId: 'research' })
    panel().unbind('agent:main:webchat:other')
    expect(panel().agentId).toBe('research')
    panel().unbind('agent:research:webchat:a1')
    expect(panel()).toMatchObject({ sessionKey: null, agentId: 'main' })
  })

  it("drops a reveal meant for the previous session's workspace", () => {
    panel().bind('agent:main:webchat:a', 'main')
    panel().revealPath('a.md')
    panel().bind('agent:research:webchat:b', 'research')
    expect(panel().reveal).toBeNull()
  })

  it('keeps the preferred width between its limits', () => {
    panel().setWidth(9999)
    expect(panel().width).toBe(760)
    panel().setWidth(100)
    expect(panel().width).toBe(340)
  })
})

describe('workspace panel persistence', () => {
  it('stores open, tab and width; the width only when the gesture ends', () => {
    panel().show('browser')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.open)).toBe('true')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.tab)).toBe('browser')
    panel().setWidth(500)
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBeNull()
    panel().setWidth(520)
    panel().commitWidth()
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBe('520')
    panel().setWidth(530, true)
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBe('530')
    panel().setExpanded(true)
    panel().close()
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.open)).toBe('false')
  })

  it('restart: open on Browser at 520 px; the expanded flag is not kept', async () => {
    panel().show('browser')
    panel().setWidth(520, true)
    panel().setExpanded(true)
    vi.resetModules()
    const fresh = await import('./workspace-panel')
    expect(fresh.useWorkspacePanel.getState()).toMatchObject({
      open: true,
      tab: 'browser',
      width: 520,
      expanded: false,
    })
  })

  it('restart: open on Session, the third tab', async () => {
    panel().show('files')
    panel().selectTab('session')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.tab)).toBe('session')
    vi.resetModules()
    const fresh = await import('./workspace-panel')
    expect(fresh.useWorkspacePanel.getState()).toMatchObject({ open: true, tab: 'session' })
  })

  it('clamps a stored width on load, and ignores one it cannot read', async () => {
    localStorage.setItem(WORKSPACE_PANEL_KEYS.width, '9999')
    localStorage.setItem(WORKSPACE_PANEL_KEYS.tab, 'nonsense')
    vi.resetModules()
    let fresh = await import('./workspace-panel')
    expect(fresh.useWorkspacePanel.getState()).toMatchObject({ width: 760, tab: 'files' })
    localStorage.setItem(WORKSPACE_PANEL_KEYS.width, 'wide')
    vi.resetModules()
    fresh = await import('./workspace-panel')
    expect(fresh.useWorkspacePanel.getState().width).toBe(440)
  })
})

describe('the one-sheet rule', () => {
  it('sheet and Settings: the panel is closed and Settings is shown', () => {
    panel().setDockFrame(null)
    panel().show('browser')
    expect(panelIsSheet()).toBe(true)
    useUi.getState().openSettings()
    expect(panel().open).toBe(false)
    expect(useUi.getState().settingsOpen).toBe(true)
  })

  it('side panel and Settings: still open on the same tab afterwards', () => {
    panel().setDockFrame(1400)
    panel().show('browser')
    expect(selectLayout(panel()).presentation).toBe('side')
    useUi.getState().openSettings()
    useUi.getState().closeSettings()
    expect(panel()).toMatchObject({ open: true, tab: 'browser' })
  })

  it('applies to Jobs and Skills too, and to an expanded panel', () => {
    panel().setDockFrame(1400)
    panel().show('files')
    panel().setExpanded(true)
    useUi.getState().openJobs()
    expect(panel().open).toBe(false)
    panel().show('files')
    useUi.getState().toggleSkills()
    expect(panel().open).toBe(true)
    panel().setExpanded(true)
    useUi.getState().openSkillsNeedingSetup()
    expect(panel().open).toBe(false)
    closePanelIfSheet()
    expect(panel().open).toBe(false)
  })
})

describe('the Files callers in the UI store', () => {
  it('open, toggle and close the panel on Files', () => {
    useUi.getState().openFiles()
    expect(panel()).toMatchObject({ open: true, tab: 'files' })
    useUi.getState().toggleFiles()
    expect(panel().open).toBe(false)
    useUi.getState().toggleFiles()
    expect(panel()).toMatchObject({ open: true, tab: 'files' })
    useUi.getState().closeFiles()
    expect(panel().open).toBe(false)
  })

  it('Files shortcut over Browser switches the tab instead of closing', () => {
    panel().show('browser')
    useUi.getState().toggleFiles()
    expect(panel()).toMatchObject({ open: true, tab: 'files' })
  })
})
