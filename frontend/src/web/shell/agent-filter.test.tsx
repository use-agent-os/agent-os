// The filter by agent beside the field of the Sessions list, in the pane and on a phone.
import '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { stubMatchMedia } from '@/test/web'
import { renderShell, resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { AGENTS_QUERY_KEY } from './session-data'
import { useShell } from './shell-store'
import { PHONE_QUERY } from './use-media-query'

const originalMatchMedia = window.matchMedia

beforeEach(resetShellState)
afterEach(() => {
  window.matchMedia = originalMatchMedia
})

const agents = (...ids: string[]) => ({ agents: ids.map((id) => ({ id, name: `The ${id}` })) })
const gateway = (...ids: string[]): FakeRpc =>
  shellRpc([
    sessionRow('agent:main:webchat:a', { display_name: 'Main chat' }),
    sessionRow('agent:research:webchat:b', { display_name: 'Research chat' }),
  ]).handle('agents.list', agents(...ids))

const pane = () => screen.getByTestId('list-pane')
const field = () => within(pane()).getByRole('searchbox', { name: 'Filter sessions' })
const button = (name: string) => screen.findByRole('button', { name })
const rail = () => screen.getByRole('navigation', { name: 'Main navigation' })
const checked = () =>
  screen
    .getAllByRole('menuitemradio')
    .map((item) => `${item.textContent}: ${item.getAttribute('aria-checked')}`)
const choose = async (user: ReturnType<typeof userEvent.setup>, from: string, name: string) => {
  await user.click(await button(from))
  await user.click(await screen.findByRole('menuitemradio', { name }))
  await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument())
}
const filterBy = async (user: ReturnType<typeof userEvent.setup>) => {
  await choose(user, 'Filter by agent', 'The research')
  await waitFor(() => expect(screen.queryByText('Main chat')).not.toBeInTheDocument())
}

describe('the filter by agent', () => {
  it('names no agent while nothing is filtered, and stands in the row of the field', async () => {
    renderShell('/home', gateway('main', 'research'))
    const filter = await button('Filter by agent')
    expect(filter).toHaveTextContent('')
    expect(filter).not.toHaveAttribute('data-on')
    expect(filter.querySelector('.lucide-bot')).not.toBeNull()
    expect(filter.querySelector('.shell-brand-mark')).toBeNull()
    expect(filter.parentElement).toContainElement(field())
    // Nowhere else: not in the menu, nor in More (menu.test.tsx has what that holds).
    expect(within(rail()).queryByRole('button', { name: /agent/i })).toBeNull()
  })

  it('has the face and the name of the agent it filters by', async () => {
    const user = userEvent.setup()
    renderShell('/home', gateway('main', 'research'))
    await filterBy(user)
    expect(screen.getByText('Research chat')).toBeInTheDocument()
    const filter = await button('Filter by agent: The research')
    await waitFor(() =>
      expect(filter.querySelector('[data-slot="subagent-avatar"]')).toBeInTheDocument(),
    )
    // Its look (shell.css `[data-on]`) is not the ring of the focus: it stays without it.
    await user.click(field())
    expect(filter).not.toHaveFocus()
    expect(filter).toHaveAttribute('data-on', 'true')
    await choose(user, 'Filter by agent: The research', 'The main')
    expect(
      (await button('Filter by agent: The main')).querySelector('.shell-brand-mark'),
    ).toBeInTheDocument()
  })

  it('offers All agents first, each agent, one of them checked, then Manage agents', async () => {
    const user = userEvent.setup()
    renderShell('/home', gateway('main', 'research'))
    await user.click(await button('Filter by agent'))
    expect(checked()).toEqual(['All agents: true', 'The main: false', 'The research: false'])
    expect(screen.getByRole('menu').lastElementChild).toHaveTextContent('Manage agents')
    await user.click(screen.getByRole('menuitemradio', { name: 'The research' }))
    await user.click(await button('Filter by agent: The research'))
    expect(checked()).toEqual(['All agents: false', 'The main: false', 'The research: true'])
  })

  it.each([
    ['All agents', (user) => choose(user, 'Filter by agent: The research', 'All agents')],
    ['Clear filters', async (user) => user.click(await button('Clear filters'))],
    ['its own line below the field', async (user) => user.click(await button('Agent: research'))],
  ] satisfies [string, (user: ReturnType<typeof userEvent.setup>) => Promise<void>][])(
    '%s takes the agent from the list and from New session',
    async (_, clear) => {
      const user = userEvent.setup()
      const { router } = renderShell('/home', gateway('main', 'research'))
      await filterBy(user)
      await user.click(within(rail()).getByRole('button', { name: 'New session' }))
      expect(router.state.location.search).toBe('?agent=research')
      await act(() => router.navigate('/home'))
      await clear(user)
      expect(await screen.findByText('Main chat')).toBeInTheDocument()
      expect(screen.queryByRole('group', { name: 'Active filters' })).not.toBeInTheDocument()
      expect(await button('Filter by agent')).toBeInTheDocument()
      await user.click(within(rail()).getByRole('button', { name: 'New session' }))
      expect(router.state.location.pathname + router.state.location.search).toBe('/new')
      expect(await button('Agent: The main. Switch agent')).toBeInTheDocument()
    },
  )

  it('is not there for one agent', async () => {
    const rpc = gateway('main')
    renderShell('/home', rpc)
    await screen.findByText('Main chat')
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /^Filter by agent/ })).not.toBeInTheDocument(),
    )
    expect(rpc.callsTo('agents.list').length).toBeGreaterThan(0)
  })

  it('stays while it filters by the last agent, and then leaves the focus in the field', async () => {
    const user = userEvent.setup()
    useShell.getState().setFilters({ agent: 'main' })
    renderShell('/home', gateway('main'))
    await choose(user, 'Filter by agent: The main', 'All agents')
    expect(screen.queryByRole('button', { name: /^Filter by agent/ })).not.toBeInTheDocument()
    await waitFor(() => expect(field()).toHaveFocus())
  })

  it('an agent that is deleted filters nothing any more', async () => {
    const user = userEvent.setup()
    const rpc = gateway('main', 'research', 'writer')
    const { queryClient } = renderShell('/home', rpc)
    await filterBy(user)
    rpc.handle('agents.list', agents('main', 'writer'))
    await act(() => queryClient.invalidateQueries({ queryKey: AGENTS_QUERY_KEY }))
    expect(await screen.findByText('Main chat')).toBeInTheDocument()
    expect(await button('Filter by agent')).toBeInTheDocument()
    expect(useShell.getState().filters.agent).toBeNull()
  })

  it('says in its menu that the agents could not be read, and All agents still works', async () => {
    const user = userEvent.setup()
    useShell.getState().setFilters({ agent: 'research' })
    const rpc = gateway().handle('agents.list', () => {
      throw new Error('no')
    })
    renderShell('/home', rpc)
    await user.click(await button('Filter by agent: research'))
    expect(
      await screen.findByRole('menuitem', { name: "Couldn't load agents" }, { timeout: 5000 }),
    ).toHaveAttribute('aria-disabled', 'true')
    await user.click(screen.getByRole('menuitemradio', { name: 'All agents' }))
    expect(await screen.findByText('Main chat')).toBeInTheDocument()
  })

  it('works from the keyboard, and the focus comes back without the tooltip', async () => {
    const user = userEvent.setup()
    renderShell('/home', gateway('main', 'research'))
    const filter = await button('Filter by agent')
    act(() => field().focus())
    await user.tab()
    expect(filter).toHaveFocus()
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Filter by agent')
    await user.keyboard('{Enter}')
    await screen.findByRole('menu')
    await user.keyboard('{End}{ArrowUp}{Enter}')
    await waitFor(() => expect(filter).toHaveFocus())
    expect(filter).toHaveAccessibleName('Filter by agent: The research')
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    // What clears the filter goes with it: on in the field.
    act(() => screen.getByRole('button', { name: 'Clear filters' }).focus())
    await user.keyboard('{Enter}')
    expect(field()).toHaveFocus()
    expect(filter).toHaveAccessibleName('Filter by agent')
  })

  it('is on the phone’s page of sessions, and no agent is in More', async () => {
    stubMatchMedia((q) => q === PHONE_QUERY)
    const user = userEvent.setup()
    renderShell('/home', gateway('main', 'research'))
    await user.click(within(rail()).getByRole('button', { name: 'Sessions' }))
    await choose(user, 'Filter by agent', 'The research')
    const list = screen.getByRole('region', { name: 'Session list' })
    expect(
      within(list).getByRole('button', { name: 'Filter by agent: The research' }),
    ).toHaveFocus()
    await user.click(within(rail()).getByRole('button', { name: 'More' }))
    const more = await screen.findByRole('region', { name: 'More' })
    await within(more).findByRole('button', { name: /^Status and account/ })
    expect(within(more).queryByRole('button', { name: /agent/i })).toBeNull()
  })
})
