import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { providersFor } from '@/test/providers'
import { resetWorkspacePanelForTests, useWorkspacePanel } from '~/stores/workspace-panel'
import { QUICK_ACTIONS, QuickActions } from './QuickActions'

function mount(path = '/') {
  const rpc = new FakeRpc()
  rpc.methods = ['work.status']
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QuickActions />
    </MemoryRouter>,
    { wrapper: providersFor(rpc).wrapper },
  )
}

beforeEach(() => resetWorkspacePanelForTests())

describe('QuickActions', () => {
  it('has no Trading entry: trading is a mode of the chat', () => {
    expect(QUICK_ACTIONS.some((a) => a.to === '/trading')).toBe(false)
    mount()
    expect(screen.queryByText('Trading')).toBeNull()
    expect(screen.getByText('New session')).toBeInTheDocument()
  })

  it('lists Files then Browser, between Scheduled jobs and Flows', () => {
    mount()
    const rows = Array.from(document.querySelectorAll('nav .mac-row')).map((r) => r.textContent)
    expect(rows.map((r) => r?.replace(/⌘N$/, ''))).toEqual([
      'New session',
      'Skills',
      'Scheduled jobs',
      'Files',
      'Browser',
      'Flows',
      'GitHub',
    ])
  })

  it('toggles the workspace panel on its tab and reads as expanded while that tab shows', () => {
    mount()
    const files = screen.getByRole('button', { name: 'Files' })
    const browser = screen.getByRole('button', { name: 'Browser' })
    for (const row of [files, browser]) {
      expect(row).toHaveAttribute('aria-controls', 'workspace-panel')
      expect(row).toHaveAttribute('aria-expanded', 'false')
      // No keycaps on the rows: the shortcut is in the tooltip.
      expect(row.querySelector('kbd')).toBeNull()
    }
    expect(files.getAttribute('title')).toMatch(/^Files \(.+F\)$/)
    expect(browser.getAttribute('title')).toMatch(/^Browser \(.+B\)$/)

    fireEvent.click(browser)
    expect(useWorkspacePanel.getState()).toMatchObject({ open: true, tab: 'browser' })
    expect(useWorkspacePanel.getState().opener).toBe(browser)
    expect(browser).toHaveAttribute('aria-expanded', 'true')
    expect(files).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(files)
    expect(useWorkspacePanel.getState()).toMatchObject({ open: true, tab: 'files' })
    expect(files).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(files)
    expect(useWorkspacePanel.getState().open).toBe(false)
    expect(files).toHaveAttribute('aria-expanded', 'false')
  })

  it.each([
    ['/flows', 'Flows'],
    ['/flows/f1', 'Flows'],
    ['/github?ticket=t7', 'GitHub'],
    // A session has a row of its own further down, and a new one is no place yet.
    ['/sessions', undefined],
    ['/sessions/agent%3Amain', undefined],
  ])('shows where one is: %s', (path, name) => {
    mount(path)
    const here = document.querySelectorAll('nav [aria-current]')
    expect([...here].map((row) => row.textContent)).toEqual(name ? [name] : [])
    for (const row of here) expect(row).toHaveAttribute('aria-current', 'page')
  })
})
