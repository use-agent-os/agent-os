import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { renderShell, resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { LIST_PANE_WIDTH_KEY, resetShellForTests, useShell } from './shell-store'

beforeEach(resetShellState)

function rail() {
  return screen.getByRole('navigation', { name: 'Main navigation' })
}

describe('navigation rail', () => {
  it('orders agent switcher, New session, Sessions, every page, then Search, Settings, status', async () => {
    renderShell()
    await screen.findByRole('navigation', { name: 'Main navigation' })
    // The two rail menus load just after first paint.
    await within(rail()).findByRole('button', { name: 'Agent: main' })
    await within(rail()).findByRole('button', { name: /^Status and account: / })
    const names = [...rail().querySelectorAll('button, a')].map((el) =>
      el.getAttribute('aria-label'),
    )
    expect(names.slice(0, -1)).toEqual([
      'Agent: main',
      'New session',
      'Sessions',
      'Home',
      'Inbox',
      'Task Manager',
      'GitHub',
      'Scheduled jobs',
      'Usage',
      'Trading',
      'Timeline',
      'Search',
      'Settings',
    ])
    expect(names.at(-1)).toMatch(/^Status and account: /)
  })

  it('begins with the AgentOS mark, which is only to be seen', async () => {
    renderShell()
    await screen.findByRole('navigation', { name: 'Main navigation' })
    await within(rail()).findByRole('button', { name: 'Agent: main' })
    const mark = rail().firstElementChild!
    expect(mark).toHaveClass('shell-brand-mark')
    expect(mark).toHaveAttribute('aria-hidden', 'true')
    expect(mark).not.toHaveAttribute('tabindex')
    expect(rail().querySelectorAll(':scope > .shell-brand-mark')).toHaveLength(1)
  })

  it('labels every item and shows its name as a tooltip on keyboard focus', async () => {
    renderShell()
    await screen.findByRole('navigation', { name: 'Main navigation' })
    await within(rail()).findByRole('button', { name: 'Agent: main' })
    await within(rail()).findByRole('button', { name: /^Status and account: / })
    for (const item of rail().querySelectorAll<HTMLElement>('button, a')) {
      act(() => item.focus())
      const tip = await screen.findByRole('tooltip')
      const name = item.getAttribute('aria-label')!
      // The status menu's tooltip adds how fresh the state is to its name.
      expect(name.startsWith('Status') ? name : tip.textContent).toContain(
        name.startsWith('Status') ? tip.textContent!.split(' · ')[0] : name,
      )
      act(() => item.blur())
      await waitFor(() => expect(screen.queryByRole('tooltip')).not.toBeInTheDocument())
    }
  })

  it('steps the list pane aside in Settings and brings it back on the way out', async () => {
    const { router } = renderShell('/home')
    expect(await screen.findByTestId('list-pane')).toBeInTheDocument()
    await act(() => router.navigate('/settings/appearance'))
    await waitFor(() => expect(screen.queryByTestId('list-pane')).not.toBeInTheDocument())
    await act(() => router.navigate('/home'))
    expect(await screen.findByTestId('list-pane')).toBeInTheDocument()
  })

  it('opens /new from New session with the active agent preselected', async () => {
    const user = userEvent.setup()
    const { router } = renderShell()
    useShell.getState().chooseAgent('research')
    await user.click(await within(rail()).findByRole('button', { name: 'New session' }))
    expect(router.state.location.pathname).toBe('/new')
    expect(router.state.location.search).toBe('?agent=research')
  })

  it('switching agent filters Sessions with a visible, clearable filter', async () => {
    const user = userEvent.setup()
    renderShell(
      '/home',
      shellRpc([
        sessionRow('agent:main:webchat:a', { display_name: 'Main chat' }),
        sessionRow('agent:research:webchat:b', { display_name: 'Research chat' }),
      ]),
    )
    expect(await screen.findByText('Main chat')).toBeInTheDocument()
    await user.click(await within(rail()).findByRole('button', { name: 'Agent: main' }))
    await user.click(await screen.findByRole('menuitemradio', { name: 'research' }))
    await waitFor(() => expect(screen.queryByText('Main chat')).not.toBeInTheDocument())
    expect(screen.getByText('Research chat')).toBeInTheDocument()
    const filters = screen.getByRole('group', { name: 'Active filters' })
    expect(within(filters).getByText('Agent: research')).toBeInTheDocument()
    await user.click(within(filters).getByRole('button', { name: 'Clear filters' }))
    expect(await screen.findByText('Main chat')).toBeInTheDocument()
    // New session still preselects the chosen agent.
    expect(useShell.getState().activeAgent).toBe('research')
  })
})

describe('list pane', () => {
  it('collapses when Sessions is pressed again, keeping the rail', async () => {
    const user = userEvent.setup()
    renderShell()
    const sessions = await within(rail()).findByRole('button', { name: 'Sessions' })
    expect(sessions).toHaveAttribute('aria-pressed', 'true')
    await user.click(sessions)
    expect(screen.queryByTestId('list-pane')).not.toBeInTheDocument()
    expect(within(rail()).getByRole('button', { name: 'Sessions' })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
    expect(rail()).toBeInTheDocument()
    await user.click(sessions)
    expect(await screen.findByTestId('list-pane')).toBeInTheDocument()
  })

  it('closes and reopens with Ctrl+B', async () => {
    const user = userEvent.setup()
    renderShell()
    expect(await screen.findByTestId('list-pane')).toBeInTheDocument()
    await user.keyboard('{Control>}b{/Control}')
    expect(screen.queryByTestId('list-pane')).not.toBeInTheDocument()
    await user.keyboard('{Control>}b{/Control}')
    expect(
      within(await screen.findByTestId('list-pane')).getByRole('heading', { name: 'Sessions' }),
    ).toBeInTheDocument()
  })

  it('remembers its width across a reload and starts expanded', async () => {
    renderShell()
    const handle = await screen.findByRole('separator', { name: 'Resize sidebar' })
    fireEvent.pointerDown(handle, { clientX: 288 })
    fireEvent.pointerMove(handle, { clientX: 320 })
    fireEvent.pointerUp(handle, { clientX: 320 })
    expect(localStorage.getItem(LIST_PANE_WIDTH_KEY)).toBe('320')
    useShell.setState({ paneOpen: false })
    // "Reload": fresh store state, same storage.
    resetShellForTests()
    expect(useShell.getState().paneWidth).toBe(320)
    expect(useShell.getState().paneOpen).toBe(true)
  })

  it('resizes from the keyboard within bounds', async () => {
    const user = userEvent.setup()
    renderShell()
    const handle = await screen.findByRole('separator', { name: 'Resize sidebar' })
    act(() => handle.focus())
    await user.keyboard('{End}')
    expect(handle).toHaveAttribute('aria-valuenow', '420')
    await user.keyboard('{Home}')
    expect(handle).toHaveAttribute('aria-valuenow', '240')
  })

  it('gives way in a narrow window, says and drags the width that is drawn, and keeps the stored one', async () => {
    const wide = window.innerWidth
    const windowWidth = (width: number) => {
      window.innerWidth = width
      act(() => void window.dispatchEvent(new Event('resize')))
    }
    const user = userEvent.setup()
    try {
      windowWidth(800)
      renderShell()
      const pane = await screen.findByTestId('list-pane')
      const handle = within(pane).getByRole('separator')
      expect(pane).toHaveStyle({ width: '274px' })
      expect(handle).toHaveAttribute('aria-valuenow', '274')
      expect(handle).toHaveAttribute('aria-valuemax', '274')
      // To the right there is no room: nothing changes, nothing is stored.
      act(() => handle.focus())
      await user.keyboard('{ArrowRight}{End}')
      fireEvent.pointerDown(handle, { clientX: 354 })
      fireEvent.pointerMove(handle, { clientX: 400 })
      fireEvent.pointerUp(handle, { clientX: 400 })
      expect(localStorage.getItem(LIST_PANE_WIDTH_KEY)).toBeNull()
      windowWidth(1024)
      expect(pane).toHaveStyle({ width: '288px' })
      // To the left it follows from the first pixel.
      windowWidth(800)
      fireEvent.pointerDown(handle, { clientX: 354 })
      fireEvent.pointerMove(handle, { clientX: 344 })
      expect(pane).toHaveStyle({ width: '264px' })
      fireEvent.pointerUp(handle, { clientX: 344 })
      expect(localStorage.getItem(LIST_PANE_WIDTH_KEY)).toBe('264')
      windowWidth(600)
      expect(handle).toHaveAttribute('aria-valuenow', '240')
    } finally {
      window.innerWidth = wide
    }
  })
})

describe('titles', () => {
  it('titles the tab after the destination', async () => {
    renderShell('/usage')
    await waitFor(() => expect(document.title).toBe('Usage · AgentOS'))
  })

  it('titles a chat route after the session', async () => {
    renderShell(
      '/chat/main/webchat/dca',
      shellRpc([sessionRow('agent:main:webchat:dca', { display_name: 'Weekly DCA' })]),
    )
    await waitFor(() => expect(document.title).toBe('Weekly DCA · AgentOS'))
  })
})
