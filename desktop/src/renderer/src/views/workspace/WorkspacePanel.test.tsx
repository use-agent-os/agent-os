import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode, useEffect } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { ModalShell } from '@/components/ModalShell'
import { useUi } from '~/stores/ui'
import {
  resetWorkspacePanelForTests,
  useWorkspacePanel,
  WORKSPACE_PANEL_KEYS,
} from '~/stores/workspace-panel'
import {
  useWorkspaceDockSite,
  useWorkspaceShortcuts,
  WorkspacePanelHost,
  WorkspacePanelToggle,
  WorkspaceSide,
} from './WorkspacePanel'

// The two tab bodies are the other lanes' work: stand-ins that record what
// the shell hands them, count their mounts, and hold the kind of content the
// shell must not lose (a scroller, a field that takes Escape first).
type ViewProps = {
  sessionKey: string | null
  agentId?: string
  active: boolean
  reveal?: { path: string; nonce: number } | null
}
const seen = vi.hoisted(() => ({
  files: [] as ViewProps[],
  browser: [] as ViewProps[],
  session: [] as ViewProps[],
  mounts: { files: 0, browser: 0 },
  sessionMounts: 0,
}))
vi.mock('~/views/files/FilesView', () => ({
  FilesView: (props: ViewProps) => {
    seen.files.push(props)
    useEffect(() => {
      seen.mounts.files += 1
    }, [])
    return (
      <div data-testid="files-view">
        <div data-testid="files-scroll" />
        <input
          aria-label="Filter by name"
          onKeyDown={(e) => {
            // Like the real filter: Escape clears it first, and stops there.
            if (e.key === 'Escape' && e.currentTarget.value) {
              e.stopPropagation()
              e.currentTarget.value = ''
            }
          }}
        />
      </div>
    )
  },
}))
vi.mock('~/views/browser/BrowserView', () => ({
  BrowserView: (props: ViewProps) => {
    seen.browser.push(props)
    useEffect(() => {
      seen.mounts.browser += 1
    }, [])
    return <div data-testid="browser-view" />
  },
}))

vi.mock('~/views/session/SessionView', () => ({
  SessionView: (props: ViewProps) => {
    seen.session.push(props)
    useEffect(() => {
      seen.sessionMounts += 1
    }, [])
    return <div data-testid="session-view" />
  },
}))

// jsdom has no layout: the frame's width is set by hand, and ResizeObserver
// is a stand-in the test drives.
let frameWidth = 1400
const observers = new Set<ResizeObserverCallback>()
class FakeResizeObserver {
  constructor(private callback: ResizeObserverCallback) {}
  observe() {
    observers.add(this.callback)
  }
  disconnect() {
    observers.delete(this.callback)
  }
  unobserve() {}
}
function resizeFrame(width: number) {
  frameWidth = width
  act(() => {
    for (const cb of observers) {
      cb([{ contentRect: { width } } as ResizeObserverEntry], {} as ResizeObserver)
    }
  })
}

function Frame() {
  const dock = useWorkspaceDockSite(true)
  return (
    <div className="mode-body wsp-frame" ref={dock} data-testid="frame">
      <div className="chat-desktop">
        <textarea aria-label="Message" />
        <WorkspacePanelToggle />
      </div>
      <WorkspaceSide />
    </div>
  )
}

/** Jobs, as the app draws it: a modal shell while `jobsOpen`. */
function JobsStandIn() {
  const open = useUi((s) => s.jobsOpen)
  if (!open) return null
  return (
    <ModalShell
      role="dialog"
      labelledBy="jobs-title"
      overlayClassName="jobs-overlay"
      onClose={() => useUi.getState().closeJobs()}
    >
      <h2 id="jobs-title">Scheduled jobs</h2>
      <button type="button">New job</button>
    </ModalShell>
  )
}

function Shortcuts() {
  useWorkspaceShortcuts('App')
  return null
}

function mount({ chat = true, strict = false }: { chat?: boolean; strict?: boolean } = {}) {
  const tree = (
    <MemoryRouter initialEntries={[chat ? '/sessions/agent%3Amain%3Awebchat%3Ac1' : '/flows']}>
      <KeyboardShortcutProvider>
        <button type="button">Opener</button>
        {chat ? <Frame /> : null}
        <WorkspacePanelHost />
        <JobsStandIn />
        <Shortcuts />
      </KeyboardShortcutProvider>
    </MemoryRouter>
  )
  // The app renders under StrictMode: effects run, are cleaned up and run again.
  return render(strict ? <StrictMode>{tree}</StrictMode> : tree)
}

const panel = () => useWorkspacePanel.getState()
const host = () => document.getElementById('workspace-panel')!
const sideCard = () => document.querySelector<HTMLElement>('.wsp[data-presentation="side"]')
const column = () => document.querySelector<HTMLElement>('.wsp-col')
const separator = () => screen.getByRole('separator', { name: 'Resize workspace panel' })
const tab = (name: 'Files' | 'Browser' | 'Session') => screen.getByRole('tab', { name })
const lastFiles = () => seen.files.at(-1)!
const lastBrowser = () => seen.browser.at(-1)!
const lastSession = () => seen.session.at(-1)!

beforeEach(() => {
  resetWorkspacePanelForTests()
  useUi.setState({ jobsOpen: false, skillsOpen: false, settingsOpen: false })
  frameWidth = 1400
  seen.files.length = 0
  seen.browser.length = 0
  seen.mounts.files = 0
  seen.mounts.browser = 0
  seen.session.length = 0
  seen.sessionMounts = 0
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement,
  ) {
    const width = this.classList.contains('mode-body') ? frameWidth : 0
    return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0 } as DOMRect
  })
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  observers.clear()
})

describe('workspace panel presentations', () => {
  it('default window: beside the chat, and the composer still takes typing', async () => {
    frameWidth = 980 // 1200 wide, sidebar 220
    mount()
    act(() => panel().show('files'))
    expect(sideCard()).toContainElement(host())
    expect(column()!.style.getPropertyValue('--wsp-w')).toBe('420px')
    expect(screen.queryByRole('dialog')).toBeNull()
    const composer = screen.getByRole('textbox', { name: 'Message' })
    await userEvent.type(composer, 'still here')
    expect(composer).toHaveValue('still here')
  })

  it('minimum window: a sheet over the window', () => {
    frameWidth = 680 // 900 wide, sidebar 220
    mount()
    act(() => panel().show('files'))
    expect(screen.getByRole('dialog', { name: 'Workspace' })).toContainElement(host())
    expect(column()).toBeNull()
  })

  it('off a Chat-mode session route (Trading mode, other routes): a sheet', () => {
    mount({ chat: false })
    act(() => panel().show('browser'))
    expect(screen.getByRole('dialog', { name: 'Workspace' })).toContainElement(host())
    const dock = screen.getByRole('button', { name: 'Dock beside the chat' })
    expect(dock).toHaveAttribute('aria-disabled', 'true')
    expect(dock).toHaveAttribute('title', 'The panel docks beside a chat in Chat mode')
  })

  it('narrowing while open: a sheet, with the same tab bodies, never remounted', () => {
    frameWidth = 1100
    mount()
    act(() => panel().show('files'))
    const files = screen.getByTestId('files-view')
    expect(sideCard()).toContainElement(files)

    resizeFrame(679)
    const sheet = screen.getByRole('dialog', { name: 'Workspace' })
    expect(sheet).toContainElement(files)
    expect(screen.getByTestId('files-view')).toBe(files)
    const dock = within(sheet).getByRole('button', { name: 'Dock beside the chat' })
    expect(dock).toHaveAttribute('aria-disabled', 'true')
    expect(dock).toHaveAttribute('title', 'No room beside the chat at this window size')

    resizeFrame(1100)
    expect(sideCard()).toContainElement(screen.getByTestId('files-view'))
    expect(screen.getByTestId('files-view')).toBe(files)
    expect(seen.mounts).toEqual({ files: 1, browser: 1 })
    expect(panel().tab).toBe('files')
  })

  it('expand and dock move the content, keeping scroll and focus, with no fade in', async () => {
    mount()
    act(() => panel().show('files'))
    const scroller = screen.getByTestId('files-scroll')
    scroller.scrollTop = 120
    const expand = screen.getByRole('button', { name: 'Expand over the window' })
    expand.focus()
    fireEvent.click(expand)

    const sheet = screen.getByRole('dialog', { name: 'Workspace' })
    expect(sheet).toHaveAttribute('data-presentation', 'sheet')
    expect(sheet).toHaveAttribute('data-swap', 'true')
    expect(sheet).toContainElement(scroller)
    expect(scroller.scrollTop).toBe(120)
    // The same button, now Dock, keeps focus, after the modal shell's own.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole('button', { name: 'Dock beside the chat' }),
      ),
    )
    expect(document.activeElement).toBe(expand)
    // The column it left collapses under the sheet, empty and undrawn.
    expect(sideCard()).toHaveAttribute('data-vacated', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Dock beside the chat' }))
    await waitFor(() => expect(sideCard()).toContainElement(scroller))
    expect(scroller.scrollTop).toBe(120)
    expect(seen.mounts.files).toBe(1)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })
})

describe('workspace panel under StrictMode', () => {
  it('expand keeps focus on the same control, now Dock, after the shell focused its first', async () => {
    mount({ strict: true })
    act(() => panel().show('files'))
    const expand = screen.getByRole('button', { name: 'Expand over the window' })
    act(() => expand.focus())
    fireEvent.click(expand)
    await screen.findByRole('dialog', { name: 'Workspace' })
    const dock = screen.getByRole('button', { name: 'Dock beside the chat' })
    await waitFor(() => expect(dock).toHaveFocus())
    // And it stays there once the shell and the panel are done.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(dock).toHaveFocus()
  })

  it('a deliberate open focuses the selected tab in a sheet', async () => {
    frameWidth = 680
    mount({ strict: true })
    act(() => panel().show('browser'))
    await waitFor(() => expect(tab('Browser')).toHaveFocus())
  })

  it('docking keeps focus on the control in the panel', async () => {
    mount({ strict: true })
    act(() => panel().show('files'))
    act(() => panel().setExpanded(true))
    await screen.findByRole('dialog', { name: 'Workspace' })
    const filter = screen.getByRole('textbox', { name: 'Filter by name' })
    act(() => filter.focus())
    act(() => panel().setExpanded(false))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(filter).toHaveFocus()
  })
})

describe('workspace panel side column', () => {
  it('opens from width 0 on a deliberate open, with the arrival edge', async () => {
    mount()
    act(() => panel().show('files'))
    expect(column()).toHaveAttribute('data-anim', 'open')
    expect(sideCard()).toHaveAttribute('data-arrive', 'true')
    await waitFor(() => expect(column()).toHaveAttribute('data-state', 'open'))
    await waitFor(() => expect(column()).not.toHaveAttribute('data-anim'))
  })

  it('docks at full width on its first frame, with no width transition', async () => {
    mount()
    act(() => panel().show('files'))
    await waitFor(() => expect(column()).not.toHaveAttribute('data-anim'))
    await waitFor(() => expect(sideCard()).not.toHaveAttribute('data-arrive'))
    act(() => panel().setExpanded(true))
    await waitFor(() => expect(column()).toBeNull())
    act(() => panel().setExpanded(false))
    // Not an open: the content is on screen already, so the column does not
    // grow from 0 under the fading scrim (an empty frame for ~200 ms).
    expect(column()).toHaveAttribute('data-state', 'open')
    expect(column()).not.toHaveAttribute('data-anim')
    expect(sideCard()).not.toHaveAttribute('data-arrive')
    expect(sideCard()).toContainElement(host())
  })

  it('docks at full width when the window widens under a sheet', () => {
    frameWidth = 680
    mount()
    act(() => panel().show('files'))
    resizeFrame(1100)
    expect(column()).toHaveAttribute('data-state', 'open')
    expect(column()).not.toHaveAttribute('data-anim')
  })

  it('is simply there when a chat mounts with the panel already open', () => {
    act(() => panel().show('files'))
    mount()
    expect(column()).toHaveAttribute('data-state', 'open')
    expect(column()).not.toHaveAttribute('data-anim')
    expect(sideCard()).not.toHaveAttribute('data-arrive')
  })

  it('never puts a sheet up for the moment before the frame is measured', () => {
    const sheets: Element[] = []
    const watch = new MutationObserver((records) => {
      for (const r of records)
        r.addedNodes.forEach((n) => {
          if (n instanceof Element && n.matches('.wsp-sheet__overlay')) sheets.push(n)
        })
    })
    watch.observe(document.body, { childList: true, subtree: true })
    act(() => panel().show('browser'))
    mount()
    watch.disconnect()
    expect(sheets).toEqual([])
    expect(sideCard()).toContainElement(host())
    expect(seen.mounts).toEqual({ files: 1, browser: 1 })
  })

  it('at a narrow window, a relaunch shows the sheet and no column at all', () => {
    frameWidth = 680
    act(() => panel().show('files'))
    mount()
    expect(screen.getByRole('dialog', { name: 'Workspace' })).toContainElement(host())
    expect(column()).toBeNull()
  })

  it('collapses, then unmounts the column and the tab bodies', async () => {
    mount()
    act(() => panel().show('files'))
    act(() => panel().close())
    expect(column()).toHaveAttribute('data-state', 'closed')
    expect(column()).toHaveAttribute('data-anim', 'close')
    // The content leaves with its card: still there, no longer active.
    expect(lastFiles().active).toBe(false)
    await waitFor(() => expect(column()).toBeNull())
    await waitFor(() => expect(screen.queryByTestId('files-view')).toBeNull())
  })
})

describe('workspace panel resize', () => {
  it('keyboard: arrows move the edge 16 px (64 with Shift), Home and End go to the limits', () => {
    mount()
    act(() => panel().show('files'))
    const sep = separator()
    expect(sep).toHaveAttribute('aria-valuenow', '440')
    expect(sep).toHaveAttribute('aria-valuemin', '340')
    expect(sep).toHaveAttribute('aria-valuemax', '760')
    expect(sep).toHaveAttribute('aria-controls', 'workspace-panel')
    expect(sep).toHaveAttribute('tabindex', '0')
    for (let i = 0; i < 3; i++) fireEvent.keyDown(sep, { key: 'ArrowLeft' })
    expect(separator()).toHaveAttribute('aria-valuenow', '488')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBe('488')
    fireEvent.keyDown(sep, { key: 'ArrowLeft', shiftKey: true })
    expect(separator()).toHaveAttribute('aria-valuenow', '552')
    fireEvent.keyDown(sep, { key: 'ArrowRight' })
    expect(separator()).toHaveAttribute('aria-valuenow', '536')
    fireEvent.keyDown(sep, { key: 'Home' })
    expect(separator()).toHaveAttribute('aria-valuenow', '340')
    fireEvent.keyDown(sep, { key: 'End' })
    expect(separator()).toHaveAttribute('aria-valuenow', '760')
    expect(column()!.style.getPropertyValue('--wsp-w')).toBe('760px')
  })

  it('reports the range the frame lets the edge reach', () => {
    frameWidth = 980 // the default window: 1200 wide, sidebar 220
    mount()
    act(() => panel().show('files'))
    const sep = separator()
    expect(sep).toHaveAttribute('aria-valuenow', '420')
    expect(sep).toHaveAttribute('aria-valuemin', '340')
    expect(sep).toHaveAttribute('aria-valuemax', '420')
    fireEvent.keyDown(sep, { key: 'End' })
    expect(separator()).toHaveAttribute('aria-valuenow', '420')
    resizeFrame(1100)
    expect(separator()).toHaveAttribute('aria-valuemax', '540')
    resizeFrame(1600)
    expect(separator()).toHaveAttribute('aria-valuemax', '760')
  })

  it('drag: 80 px toward the chat is 80 px wider, stored when the drag ends', () => {
    mount()
    act(() => panel().show('files'))
    const sep = separator()
    fireEvent.pointerDown(sep, { button: 0, clientX: 1000, pointerId: 1 })
    fireEvent.pointerMove(sep, { clientX: 960, pointerId: 1 })
    expect(document.body.dataset.dragging).toBe('true')
    expect(separator()).toHaveAttribute('data-dragging', 'true')
    fireEvent.pointerMove(sep, { clientX: 920, pointerId: 1 })
    expect(separator()).toHaveAttribute('aria-valuenow', '520')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBeNull()
    fireEvent.pointerUp(sep, { clientX: 920, pointerId: 1 })
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBe('520')
    expect(document.body.dataset.dragging).toBeUndefined()
    expect(separator()).not.toHaveAttribute('data-dragging')
  })

  it('a click without a drag steps through 340, 440 and 760', () => {
    mount()
    act(() => panel().show('files'))
    const click = () => {
      fireEvent.pointerDown(separator(), { button: 0, clientX: 900, pointerId: 1 })
      fireEvent.pointerMove(separator(), { clientX: 901, pointerId: 1 })
      fireEvent.pointerUp(separator(), { clientX: 901, pointerId: 1 })
    }
    click()
    expect(separator()).toHaveAttribute('aria-valuenow', '760')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.width)).toBe('760')
    click()
    expect(separator()).toHaveAttribute('aria-valuenow', '340')
    click()
    expect(separator()).toHaveAttribute('aria-valuenow', '440')
  })
})

describe('workspace panel tabs', () => {
  it('keeps both bodies mounted and tells only the selected tab of an open panel it is active', () => {
    mount()
    act(() => panel().show('files'))
    expect(lastFiles().active).toBe(true)
    expect(lastBrowser().active).toBe(false)
    const browserPane = document.getElementById('wsp-pane-browser')!
    expect(browserPane).toHaveAttribute('aria-hidden', 'true')
    expect(browserPane).toHaveAttribute('inert')
    expect(browserPane).toHaveAttribute('role', 'tabpanel')
    expect(document.getElementById('wsp-pane-files')).not.toHaveAttribute('inert')

    fireEvent.click(tab('Browser'))
    expect(lastFiles().active).toBe(false)
    expect(lastBrowser().active).toBe(true)
    expect(tab('Browser')).toHaveAttribute('aria-selected', 'true')
    expect(tab('Files')).toHaveAttribute('tabindex', '-1')
    expect(seen.mounts).toEqual({ files: 1, browser: 1 })
  })

  it('moves and selects with the arrow keys, Home and End', () => {
    mount()
    act(() => panel().show('files'))
    tab('Files').focus()
    fireEvent.keyDown(tab('Files'), { key: 'ArrowRight' })
    expect(panel().tab).toBe('browser')
    expect(document.activeElement).toBe(tab('Browser'))
    fireEvent.keyDown(tab('Browser'), { key: 'Home' })
    expect(panel().tab).toBe('files')
    fireEvent.keyDown(tab('Files'), { key: 'End' })
    expect(panel().tab).toBe('session')
    expect(document.activeElement).toBe(tab('Session'))
    // Files, Browser, Session, and round again.
    fireEvent.keyDown(tab('Session'), { key: 'ArrowLeft' })
    expect(panel().tab).toBe('browser')
    fireEvent.keyDown(tab('Browser'), { key: 'ArrowRight' })
    fireEvent.keyDown(tab('Session'), { key: 'ArrowRight' })
    expect(panel().tab).toBe('files')
  })

  it('has a third tab, Session: mounted once with the others, active only when selected', () => {
    mount()
    act(() => panel().show('files'))
    act(() => panel().bind('agent:research:webchat:r1', 'research'))
    expect(lastSession()).toMatchObject({ sessionKey: 'agent:research:webchat:r1', active: false })
    const pane = document.getElementById('wsp-pane-session')!
    expect(pane).toHaveAttribute('role', 'tabpanel')
    expect(pane).toHaveAttribute('aria-labelledby', 'wsp-tab-session')
    expect(pane).toHaveAttribute('inert')

    fireEvent.click(tab('Session'))
    expect(panel().tab).toBe('session')
    expect(localStorage.getItem(WORKSPACE_PANEL_KEYS.tab)).toBe('session')
    expect(tab('Session')).toHaveAttribute('aria-selected', 'true')
    expect(tab('Session')).toHaveAttribute('aria-controls', 'wsp-pane-session')
    expect(pane).not.toHaveAttribute('inert')
    expect(lastSession().active).toBe(true)
    expect(lastFiles().active).toBe(false)
    expect(lastBrowser().active).toBe(false)
    const scope = screen.getByText('research').closest('.wsp-scope')!
    expect(within(scope as HTMLElement).getByText('subagents and changes')).toBeInTheDocument()

    // Closed: no tab is active, so the Session tab stops polling and ticking.
    act(() => panel().close())
    expect(lastSession().active).toBe(false)
    expect(seen.sessionMounts).toBe(1)
  })

  it('follows the session on screen and its agent; with none, main and no session', () => {
    mount()
    act(() => panel().show('files'))
    expect(lastFiles()).toMatchObject({ sessionKey: null, agentId: 'main' })
    expect(lastBrowser().sessionKey).toBeNull()
    expect(screen.getByText('main').closest('.wsp-scope')).toHaveAttribute(
      'title',
      'No conversation is open. Files shows the main agent.',
    )
    act(() => panel().bind('agent:research:webchat:r1', 'research'))
    expect(lastFiles()).toMatchObject({
      sessionKey: 'agent:research:webchat:r1',
      agentId: 'research',
    })
    expect(lastBrowser().sessionKey).toBe('agent:research:webchat:r1')
    const scope = screen.getByText('research').closest('.wsp-scope')!
    expect(scope).toHaveAttribute('title', 'The research agent in this conversation')
    expect(within(scope as HTMLElement).getByText('workspace, read-only')).toBeInTheDocument()
  })

  it('hands Files each reveal as it comes', () => {
    mount()
    act(() => panel().revealPath('report/q3.md'))
    expect(lastFiles()).toMatchObject({ active: true, reveal: { path: 'report/q3.md' } })
  })
})

describe('workspace panel focus and dismissal', () => {
  it('a deliberate open focuses the selected tab, even in a sheet that focuses its first button', async () => {
    frameWidth = 680
    mount()
    const opener = screen.getByRole('button', { name: 'Opener' })
    opener.focus()
    act(() => panel().show('browser', opener))
    await waitFor(() => expect(document.activeElement).toBe(tab('Browser')))
  })

  it('Escape in a sheet closes it and returns focus to the opener', async () => {
    frameWidth = 680
    mount()
    const opener = screen.getByRole('button', { name: 'Opener' })
    opener.focus()
    act(() => panel().show('files', opener))
    await waitFor(() => expect(document.activeElement).toBe(tab('Files')))
    fireEvent.keyDown(tab('Files'), { key: 'Escape' })
    expect(panel().open).toBe(false)
    expect(document.activeElement).toBe(opener)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('Escape in a sheet the user asked for docks it beside the chat, keeping focus', async () => {
    mount()
    act(() => panel().show('files'))
    const expand = screen.getByRole('button', { name: 'Expand over the window' })
    act(() => expand.focus())
    fireEvent.click(expand)
    expect(screen.getByRole('dialog', { name: 'Workspace' })).toContainElement(host())
    await waitFor(() => expect(document.activeElement).toBe(expand))
    fireEvent.keyDown(expand, { key: 'Escape' })
    expect(panel().open).toBe(true)
    expect(panel().expanded).toBe(false)
    expect(sideCard()).toContainElement(host())
    expect(document.activeElement).toBe(expand)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('Escape in a sheet with no chat to dock beside closes it', () => {
    mount({ chat: false })
    act(() => panel().show('files'))
    fireEvent.keyDown(tab('Files'), { key: 'Escape' })
    expect(panel().open).toBe(false)
  })

  it('Escape in an expanded sheet goes to a field with something to undo first', async () => {
    mount()
    act(() => panel().show('files'))
    act(() => panel().setExpanded(true))
    const filter = screen.getByRole('textbox', { name: 'Filter by name' })
    await userEvent.type(filter, 'abc')
    fireEvent.keyDown(filter, { key: 'Escape' })
    expect(filter).toHaveValue('')
    expect(panel().expanded).toBe(true)
    fireEvent.keyDown(filter, { key: 'Escape' })
    expect(panel()).toMatchObject({ open: true, expanded: false })
  })

  it('Escape goes to a field with something to undo first', async () => {
    frameWidth = 680
    mount()
    act(() => panel().show('files'))
    const filter = screen.getByRole('textbox', { name: 'Filter by name' })
    await userEvent.type(filter, 'abc')
    fireEvent.keyDown(filter, { key: 'Escape' })
    expect(panel().open).toBe(true)
    expect(filter).toHaveValue('')
    fireEvent.keyDown(filter, { key: 'Escape' })
    expect(panel().open).toBe(false)
  })

  it('Escape beside the chat sends focus to the composer and leaves the panel open', async () => {
    mount()
    act(() => panel().show('files'))
    await waitFor(() => expect(document.activeElement).toBe(tab('Files')))
    const before = useUi.getState().composerFocusRequest
    fireEvent.keyDown(tab('Files'), { key: 'Escape' })
    expect(panel().open).toBe(true)
    expect(useUi.getState().composerFocusRequest).toBe(before + 1)
  })

  it('keeps Tab inside a sheet', async () => {
    frameWidth = 680
    mount()
    act(() => panel().show('files'))
    const filter = screen.getByRole('textbox', { name: 'Filter by name' })
    filter.focus()
    fireEvent.keyDown(filter, { key: 'Tab' })
    expect(document.activeElement).toBe(tab('Files'))
    fireEvent.keyDown(tab('Files'), { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(filter)
  })

  it('a sheet that docks as the window widens keeps focus where it is in the panel', async () => {
    frameWidth = 680
    mount()
    const opener = screen.getByRole('button', { name: 'Opener' })
    opener.focus()
    act(() => panel().show('files', opener))
    await waitFor(() => expect(document.activeElement).toBe(tab('Files')))
    const filter = screen.getByRole('textbox', { name: 'Filter by name' })
    act(() => filter.focus())

    resizeFrame(1100)
    expect(sideCard()).toContainElement(filter)
    // The sheet leaves after its exit; its shell must not pull focus back to the opener.
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(filter).toHaveFocus()
  })

  it('opening Settings over a sheet leaves focus with Settings', async () => {
    frameWidth = 680
    mount()
    const opener = screen.getByRole('button', { name: 'Opener' })
    opener.focus()
    act(() => panel().show('files', opener))
    await waitFor(() => expect(document.activeElement).toBe(tab('Files')))
    // Settings takes focus as it opens (here a stand-in field), and the panel's sheet goes.
    const settingsField = document.createElement('input')
    document.body.appendChild(settingsField)
    act(() => {
      useUi.getState().openSettings()
      settingsField.focus()
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(settingsField).toHaveFocus()
    settingsField.remove()
  })

  it('Jobs opened over a sheet, then Escape: focus goes to the composer, not the page body', async () => {
    frameWidth = 680
    mount()
    act(() => panel().show('files'))
    await waitFor(() => expect(document.activeElement).toBe(tab('Files')))
    act(() => useUi.getState().openJobs())
    expect(panel().open).toBe(false)
    const jobs = await screen.findByRole('dialog', { name: 'Scheduled jobs' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'New job' })).toHaveFocus())
    // The panel's sheet has left, and the tab Jobs would hand focus back to with it.
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Workspace' })).toBeNull())
    const before = useUi.getState().composerFocusOffer
    fireEvent.keyDown(jobs, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // The panel's sheet may offer it in the same moment: nothing had it as that one opened.
    expect(useUi.getState().composerFocusOffer).toBeGreaterThan(before)
  })

  it('Close returns focus to the control that opened the panel', async () => {
    mount()
    const toggle = screen.getByRole('button', { name: 'Show workspace panel' })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-pressed', 'true')
    expect(toggle).toHaveAccessibleName('Hide workspace panel')
    await waitFor(() => expect(document.activeElement).toBe(tab('Files')))
    fireEvent.click(screen.getByRole('button', { name: 'Close panel' }))
    expect(panel().open).toBe(false)
    expect(document.activeElement).toBe(toggle)
  })

  it('sheet and Settings: the panel closes', async () => {
    frameWidth = 680
    mount()
    act(() => panel().show('files'))
    act(() => useUi.getState().openSettings())
    expect(panel().open).toBe(false)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('a side panel that would become a sheet while Settings is open closes; Settings stays', async () => {
    frameWidth = 1100
    mount()
    act(() => panel().show('files'))
    act(() => useUi.getState().openSettings())
    expect(panel().open).toBe(true)
    resizeFrame(679)
    expect(panel().open).toBe(false)
    expect(useUi.getState().settingsOpen).toBe(true)
    expect(screen.queryByRole('dialog', { name: 'Workspace' })).toBeNull()
    // Widening again does not bring it back over Settings.
    resizeFrame(1100)
    expect(panel().open).toBe(false)
    expect(screen.queryByRole('dialog', { name: 'Workspace' })).toBeNull()
  })

  it('a sheet never shows over another sheet, whatever turned the panel into one', () => {
    frameWidth = 1100
    mount()
    act(() => panel().show('browser'))
    act(() => useUi.getState().openJobs())
    act(() => panel().setExpanded(true))
    expect(panel().open).toBe(false)
    expect(useUi.getState().jobsOpen).toBe(true)
    expect(screen.queryByRole('dialog', { name: 'Workspace' })).toBeNull()
  })

  it('side panel and Settings: still open on the same tab', () => {
    mount()
    act(() => panel().show('browser'))
    act(() => useUi.getState().openSettings())
    act(() => useUi.getState().closeSettings())
    expect(sideCard()).toContainElement(host())
    expect(panel()).toMatchObject({ open: true, tab: 'browser' })
  })
})

describe('workspace panel shortcuts', () => {
  const press = (key: string, shiftKey = false) =>
    act(() => {
      document.body.dispatchEvent(
        new KeyboardEvent('keydown', { key, ctrlKey: true, shiftKey, bubbles: true }),
      )
    })

  it('mod+\\ toggles the panel on its last tab', () => {
    mount()
    act(() => panel().selectTab('browser'))
    press('\\')
    expect(panel()).toMatchObject({ open: true, tab: 'browser' })
    press('\\')
    expect(panel().open).toBe(false)
  })

  it('mod+shift+b opens Browser, and closes the panel while Browser is showing', () => {
    mount()
    act(() => panel().show('files'))
    press('B', true)
    expect(panel()).toMatchObject({ open: true, tab: 'browser' })
    press('B', true)
    expect(panel().open).toBe(false)
  })
})
