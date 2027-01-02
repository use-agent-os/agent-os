import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes, useNavigate } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { useApprovals } from '@/services/approval-monitor'
import { ApprovalDialog } from '~/components/approval/ApprovalDialog'
import { useGateway } from '~/stores/gateway'
import { useTradingUi } from '~/stores/trading-ui'
import { useUi } from '~/stores/ui'
import { SessionRoute } from '~/views/trading/desk/SessionRoute'
import { renderDesk } from '~/views/trading/test-utils'
import { AppShell } from './AppShell'

// The chat is drawn anew behind what lies over it, and its box took the focus each time:
// what was being typed in Settings, a dialog or the session search went on into a message.
// The shell, the chat, Settings, the search field and the approval dialog are the app's own.

const rpcCall = vi.fn()
const rpc = { call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('~/stores/gateway', async (original) => ({
  ...(await original<typeof import('~/stores/gateway')>()),
  bindGatewayEvents: () => () => {},
}))
vi.mock('~/stores/updates', async (original) => ({
  ...(await original<typeof import('~/stores/updates')>()),
  bindUpdateEvents: () => () => {},
}))
vi.mock('~/stores/bootstrap', async (original) => ({
  ...(await original<typeof import('~/stores/bootstrap')>()),
  bindBootstrapEvents: () => () => {},
}))
vi.mock('~/lib/use-notifications', () => ({ useNotificationSignals: () => {} }))
vi.mock('~/lib/use-tray-summary', () => ({ useTraySummary: () => {} }))
vi.mock('~/lib/use-quick-ask', async (original) => ({
  ...(await original<typeof import('~/lib/use-quick-ask')>()),
  useQuickAskRouting: () => {},
}))
vi.mock('~/views/github/use-github-sync', () => ({
  useGitHubOffered: () => false,
  useGitHubSync: () => {},
}))
vi.mock('~/components/Sidebar', async () => {
  const { SearchField } = await import('~/components/sidebar/SearchField')
  const { QuickActions } = await import('~/components/sidebar/QuickActions')
  return {
    Sidebar: () => (
      <>
        <QuickActions />
        <SearchField />
      </>
    ),
  }
})
vi.mock('~/components/Toolbar', () => ({ Toolbar: () => null }))
vi.mock('~/components/UpdateNotices', () => ({ UpdateNotices: () => null }))
vi.mock('~/components/pet/PetOverlay', () => ({ PetOverlay: () => null }))
vi.mock('~/views/setup/SetupOverlay', () => ({ SetupOverlay: () => null }))
vi.mock('~/views/jobs/JobsPanel', () => ({ JobsPanel: () => null }))
vi.mock('~/views/skills/SkillsPanel', () => ({ SkillsPanel: () => null }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))

const CHAT = '/sessions/agent%3Amain%3Awebchat%3Ax'
let go: ReturnType<typeof useNavigate>
function Nav() {
  const navigate = useNavigate()
  // eslint-disable-next-line react-hooks/globals
  go = navigate
  return null
}

const gateway = (state: string) =>
  act(() =>
    useGateway.setState({
      status: { state, pid: 1, url: 'http://x', error: null },
    } as Parameters<typeof useGateway.setState>[0]),
  )

const composer = () => document.querySelector<HTMLTextAreaElement>('textarea')!
const search = () => screen.getByRole('searchbox', { name: /search sessions/i })
const settingsSearch = () => screen.getByRole('searchbox', { name: /search settings/i })

beforeEach(() => {
  Element.prototype.scrollTo = () => {} // Not in jsdom.
  rpcCall.mockReset()
  rpcCall.mockImplementation(async () => ({}))
  localStorage.clear()
  useTradingUi.setState({ deskMode: false, walletSheet: null })
  useUi.setState({ settingsOpen: false, sessionQuery: '', pendingPrompt: null })
  gateway('running')
})

afterEach(() => {
  cleanup()
  useApprovals.getState().clear()
})

async function mount() {
  renderDesk(
    <KeyboardShortcutProvider>
      <Nav />
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/sessions/:key?" element={<SessionRoute />} />
          <Route path="*" element={<p>elsewhere</p>} />
        </Route>
      </Routes>
      <ApprovalDialog />
    </KeyboardShortcutProvider>,
  )
  act(() => void go(CHAT))
  await waitFor(() => expect(composer()).toHaveFocus())
  return userEvent.setup()
}

/** The chat leaves and comes back: another page, and the chat again. */
const drawnAnew = () => {
  act(() => void go('/flows'))
  act(() => void go(CHAT))
}

const PLACES: [string, () => Promise<HTMLElement>][] = [
  ['the session search', async () => search()],
  [
    'Settings',
    async () => {
      act(() => useUi.getState().openSettings())
      return settingsSearch()
    },
  ],
  [
    'the reason for an approval',
    async () => {
      act(() =>
        useApprovals.getState().upsert({
          id: 'f1',
          namespace: 'flow',
          toolName: 'flow_run',
          command: 'flow_run',
          warning: 'made up',
        } as never),
      )
      fireEvent.click(await screen.findByRole('button', { name: 'Add Reason…' }))
      return document.querySelector<HTMLInputElement>('[aria-modal="true"] input')!
    },
  ],
]
const HAPPENS: [string, () => void][] = [
  ['the chat is drawn anew', drawnAnew],
  ['the home comes up', () => act(() => void go('/sessions'))],
  ['the app offers the focus', () => act(() => useUi.getState().offerComposerFocus())],
]

describe('what is typed beside the chat stays where it is typed', () => {
  it.each(
    PLACES.flatMap(([place, field]) =>
      HAPPENS.map(([what, happens]) => [place, what, field, happens] as const),
    ),
  )('in %s, when %s', async (_place, _what, field, happens) => {
    const user = await mount()
    const place = await field()
    await user.click(place)
    await user.keyboard('made-')
    happens()
    expect(composer()).toBeInTheDocument()
    await user.keyboard('up')
    expect(composer()).toHaveValue('')
    expect(place).toHaveFocus()
    expect(place).toHaveValue('made-up')
  })

  it('nor is it taken behind a dialog whose field was switched off', async () => {
    await mount()
    act(() => useUi.getState().openSettings())
    act(() => (document.activeElement as HTMLElement).blur())
    drawnAnew()
    expect(document.body).toHaveFocus()
  })
})

describe('the chat still has the focus', () => {
  const MOVES: [string, (user: ReturnType<typeof userEvent.setup>) => unknown][] = [
    ['on Cmd+N from the session search', (user) => user.keyboard('{Meta>}n{/Meta}')],
    [
      'on New session in the sidebar',
      (user) => user.click(screen.getByRole('link', { name: /New session/ })),
    ],
    ['for a text used in the chat', () => act(() => useUi.getState().setPendingPrompt('try '))],
  ]
  it.each(MOVES)('%s', async (_how, moves) => {
    const user = await mount()
    await user.click(search())
    await moves(user)
    await waitFor(() => expect(composer()).toHaveFocus())
    await user.keyboard('hello')
    expect(composer().value).toMatch(/hello$/)
    expect(search()).toHaveValue('')
  })

  it('when it is drawn anew and nobody types, the focus on a button or nowhere', async () => {
    await mount()
    act(() => screen.getByRole('link', { name: /New session/ }).focus())
    drawnAnew()
    expect(composer()).toHaveFocus()
    act(() => composer().blur())
    drawnAnew()
    expect(composer()).toHaveFocus()
  })

  it('once a dialog has closed behind which it was drawn anew', async () => {
    await mount()
    act(() => useUi.getState().openSettings())
    drawnAnew()
    act(() => useUi.getState().closeSettings())
    await waitFor(() => expect(composer()).toHaveFocus())
  })
})
