import { act, fireEvent, render, screen } from '@testing-library/react'
import { useEffect } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { beforeEach, describe, expect, it } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { FakeRpc } from '@/test/fake-rpc'
import { providersFor } from '@/test/providers'
import { QuickActions } from '~/components/sidebar/QuickActions'
import { resetWorkspacePanelForTests } from '~/stores/workspace-panel'
import { useGitHubGateway, useGitHubOffered } from '~/views/github/use-github-sync'
import { ShortcutsPane } from '~/views/settings/panes/ShortcutsPane'
import { GitHubShortcut } from './AppShell'

// The ways to the GitHub page: the sidebar's row, ⇧⌘G, and the key in Settings. All
// three are there only while the gateway offers `work.status`.

const seen = { path: '' }
function Shell() {
  const { pathname, search } = useLocation()
  useEffect(() => {
    seen.path = `${pathname}${search}`
  }, [pathname, search])
  return (
    <>
      <QuickActions />
      <ShortcutsPane />
      {useGitHubOffered() ? <GitHubShortcut /> : null}
      <input aria-label="Composer" />
    </>
  )
}

function mount(methods: string[] | null, path = '/sessions') {
  const rpc = new FakeRpc()
  rpc.methods = methods
  render(
    <MemoryRouter initialEntries={[path]}>
      <KeyboardShortcutProvider>
        <Shell />
      </KeyboardShortcutProvider>
    </MemoryRouter>,
    { wrapper: providersFor(rpc).wrapper },
  )
  return rpc
}

const press = (target: Element | Document = document) =>
  act(
    () => void fireEvent.keyDown(target, { key: 'G', code: 'KeyG', metaKey: true, shiftKey: true }),
  )
const rowLink = () => screen.queryByRole('link', { name: 'GitHub' })

beforeEach(() => {
  resetWorkspacePanelForTests()
  useGitHubGateway.setState({ epoch: 0, awaited: false, checking: false })
})

describe('on a gateway with GitHub work', () => {
  it('the row leads to the page and names its key', () => {
    mount(['work.status'])
    expect(rowLink()!.getAttribute('title')).toMatch(/^GitHub \(.+G\)$/)
    act(() => rowLink()!.click())
    expect(seen.path).toBe('/github')
  })

  it('⇧⌘G does the same, also from a text field', () => {
    mount(['work.status'])
    press(screen.getByRole('textbox', { name: 'Composer' }))
    expect(seen.path).toBe('/github')
  })

  it('⇧⌘G on the page leaves the opened ticket open', () => {
    mount(['work.status'], '/github?ticket=t7')
    press()
    expect(seen.path).toBe('/github?ticket=t7')
  })

  it('Settings lists the key', () => {
    mount(['work.status'])
    const line = screen.getByText('Open GitHub work').closest('.stg-keys__row')!
    expect(line.querySelector('.stg-keys__combo')).toHaveAttribute('aria-label', '⌘ ⇧ G')
  })
})

describe.each([
  ['an older gateway', ['sessions.list', 'work.tickets']],
  ['a gateway that is not known yet', null],
])('on %s', (_name, methods) => {
  it('there is no row, the key does nothing, and nothing is asked', () => {
    const rpc = mount(methods)
    expect(rowLink()).toBeNull()
    expect(screen.queryByText('Open GitHub work')).toBeNull()
    press()
    expect(seen.path).toBe('/sessions')
    expect(rpc.calls.filter((call) => call.method.startsWith('work.'))).toEqual([])
  })
})

it('comes and goes with the gateway that is connected, not with a short drop', () => {
  const rpc = mount(['work.status'])
  act(() => rpc.setState('disconnected'))
  expect(rowLink()).toBeInTheDocument()
  // Gone to another gateway: what the last one offered says nothing about this one.
  act(() => useGitHubGateway.setState({ awaited: true }))
  expect(rowLink()).toBeNull()
  rpc.methods = ['sessions.list']
  act(() => {
    rpc.setState('connected')
    useGitHubGateway.setState({ awaited: false })
  })
  expect(rowLink()).toBeNull()
})
