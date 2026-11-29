import { resetFilesForTests } from '@/lib/workspace-files-view'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { resetWorkspacePanelForTests, useWorkspacePanel } from '~/stores/workspace-panel'
import { WorkspacePanelHost } from './WorkspacePanel'

// The panel shell with the real Files tab in it: focus rules that depend on
// what the tab draws (a roving tree) are checked against the real thing.
const rpc = {
  call: vi.fn(async (method: string, params: { path?: string }) => {
    if (method !== 'workspace.files.list') throw new Error(`unexpected ${method}`)
    const path = params.path ?? ''
    const entries =
      path === ''
        ? ['a.txt', 'b.txt', 'c.txt'].map((name) => ({
            name,
            path: name,
            type: 'file',
            kind: 'text',
            openable: true,
            size: 1,
          }))
        : []
    return { path, entries, truncated: false, total: entries.length }
  }),
  waitForConnection: vi.fn(async () => {}),
  on: () => () => {},
  methods: null as readonly string[] | null,
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('~/views/browser/BrowserView', () => ({ BrowserView: () => <div /> }))

function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={['/flows']}>
      <QueryClientProvider client={client}>
        <KeyboardShortcutProvider>
          <button type="button">Outside</button>
          <WorkspacePanelHost />
          <button type="button">Also outside</button>
        </KeyboardShortcutProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  resetWorkspacePanelForTests()
  resetFilesForTests()
  useUi.setState({ jobsOpen: false, skillsOpen: false, settingsOpen: false })
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' } })
  Element.prototype.scrollIntoView = vi.fn()
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('workspace panel sheet with the Files tab', () => {
  it('keeps Tab inside the sheet from a row the arrow keys focused', async () => {
    const user = userEvent.setup()
    mount()
    act(() => useWorkspacePanel.getState().show('files'))
    const sheet = await screen.findByRole('dialog', { name: 'Workspace' })
    const first = await screen.findByRole('treeitem', { name: 'a.txt' })
    await screen.findByRole('treeitem', { name: 'c.txt' })
    await waitFor(() => expect(first).toHaveAttribute('tabindex', '0'))

    act(() => first.focus())
    await user.keyboard('{ArrowDown}')
    const second = screen.getByRole('treeitem', { name: 'b.txt' })
    expect(second).toHaveFocus()
    // The focused row is the tree's one stop.
    expect(second).toHaveAttribute('tabindex', '0')
    expect(first).toHaveAttribute('tabindex', '-1')

    await user.tab()
    expect(sheet).toContainElement(document.activeElement as HTMLElement)
    // The tree is the last stop of a tab with no file open: Tab wraps to the first.
    expect(screen.getByRole('tab', { name: 'Files' })).toHaveFocus()

    // And back: Shift+Tab from the first stop lands on the tree's stop.
    await user.tab({ shift: true })
    expect(sheet).toContainElement(document.activeElement as HTMLElement)
  })
})
