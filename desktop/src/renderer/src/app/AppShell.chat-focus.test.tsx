import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes, useNavigate } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { usePendingQuestions } from '@/lib/pending-questions'
import { useApprovals } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { ApprovalDialog } from '~/components/approval/ApprovalDialog'
import { dropTypedOn, MEANT_MS, TYPED_ON_MS } from '~/lib/typed-on'
import { useAttentionPanel } from '~/stores/attention'
import { useBootstrap } from '~/stores/bootstrap'
import { useGateway } from '~/stores/gateway'
import { useTradingUi } from '~/stores/trading-ui'
import { useUi } from '~/stores/ui'
import { resetWorkspacePanelForTests } from '~/stores/workspace-panel'
import { pressClock } from '~/test/press-clock'
import { SessionRoute } from '~/views/trading/desk/SessionRoute'
import { renderDesk } from '~/views/trading/test-utils'
import { AppShell } from './AppShell'

// The chat is drawn anew behind what lies over it, and its box took the focus each time:
// what was being typed in Settings, a dialog or the session search went on into a message.
// The shell, the chat, Settings, the search field, the approval dialog, set-up, the inbox and
// the workspace panel are the app's own.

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
vi.mock('~/components/Toolbar', async () => {
  const { AttentionPanel } = await import('~/components/AttentionPanel')
  return { Toolbar: () => <AttentionPanel /> }
})
vi.mock('~/components/UpdateNotices', () => ({ UpdateNotices: () => null }))
vi.mock('~/components/pet/PetOverlay', () => ({ PetOverlay: () => null }))
vi.mock('~/views/jobs/JobsPanel', () => ({ JobsPanel: () => null }))
vi.mock('~/views/skills/SkillsPanel', () => ({ SkillsPanel: () => null }))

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

const composer = () => document.querySelector<HTMLTextAreaElement>('.composer textarea')!

const ANSWERS: Record<string, unknown> = {
  'config.snapshot': {
    catalog: {
      providers: [
        {
          providerId: 'openrouter',
          label: 'OpenRouter',
          runtimeSupported: true,
          requiresApiKey: true,
          deployment: 'cloud',
          routerSupported: true,
        },
      ],
    },
    status: { hasConfig: false },
    config: { llm: {} },
    revision: 'r1',
  },
  'models.list': [],
  'router.hold.get': { enabled: true, hold: null, tiers: [] },
  'providers.status': { providers: [] },
  'workspace.files.list': {
    path: '',
    entries: [
      {
        name: 'a.txt',
        path: 'a.txt',
        openable: true,
        mtimeMs: 1,
        type: 'file',
        kind: 'text',
        size: 3,
      },
    ],
    truncated: false,
    total: 1,
  },
}
const search = () => screen.getByRole('searchbox', { name: /search sessions/i })
const settingsSearch = () => screen.getByRole('searchbox', { name: /search settings/i })

beforeEach(() => {
  Element.prototype.scrollTo = () => {} // Not in jsdom.
  document.body.tabIndex = -1
  // Room for the workspace panel beside the chat: too narrow, it is a dialog.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement,
  ) {
    const width = this.classList.contains('mode-body') ? 1400 : 0
    return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0 } as DOMRect
  })
  rpcCall.mockReset()
  rpcCall.mockImplementation(async (method: string) => ANSWERS[method] ?? {})
  localStorage.clear()
  useTradingUi.setState({ deskMode: false, walletSheet: null })
  useUi.setState({ settingsOpen: false, sessionQuery: '', pendingPrompt: null })
  useBootstrap.setState({ dismissed: true, provider: { selected: null, saved: null } })
  useConnection.getState().setState('connected')
  gateway('running')
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  useApprovals.getState().clear()
  usePendingQuestions.setState(usePendingQuestions.getInitialState())
  useAttentionPanel.setState({ open: false })
  resetWorkspacePanelForTests()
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

/** The gateway is away and comes back, and what needs it goes or is switched off meanwhile. */
function away() {
  act(() => useConnection.getState().setState('disconnected'))
  gateway('starting')
  // A browser takes the focus from a field that is switched off. jsdom leaves it there.
  const at = document.activeElement
  if (at instanceof HTMLInputElement && at.disabled) {
    fireEvent.focusOut(at)
    act(() => document.body.focus())
  }
}
async function back() {
  gateway('running')
  act(() => useConnection.getState().setState('connected'))
  await waitFor(() => expect(composer()).toBeInTheDocument())
}
/** The clock goes on by itself from here. */
function later(ms: number) {
  const now = performance.now.bind(performance)
  vi.spyOn(performance, 'now').mockImplementation(() => now() + ms)
}
/** A shortcut the app takes. A browser lets React act on it before the key reaches the window. */
async function shortcut(does: () => void) {
  const takes = (e: Event) => {
    e.preventDefault()
    act(does)
  }
  document.addEventListener('keydown', takes, { once: true })
  fireEvent.keyDown(document.activeElement!, { key: 'y', metaKey: true })
  await act(() => new Promise((done) => setTimeout(done)))
}
const sent = () => rpcCall.mock.calls.filter((c) => c[0] === 'chat.send')

describe('a word that is unfinished where the gateway takes the field away', () => {
  const drawSetup = () =>
    act(() =>
      useBootstrap.setState((s) => ({
        dismissed: false,
        provider: { selected: 'openrouter', saved: null },
        state: { ...s.state, phase: 'succeeded' },
      })),
    )
  /** The inbox with a question of each of these agents, and the fields for the answers. */
  const inbox = (...agents: string[]) => {
    for (const key of agents.map((agent) => `agent:main:webchat:${agent}`))
      act(() =>
        usePendingQuestions.getState().present({
          id: `question:${key}`,
          sessionKey: key,
          toolUseId: key,
          presentedAt: Date.now(),
          questions: [
            { question: `Which, ${key}?`, header: 'One', options: [], multiSelect: false },
          ],
        } as never),
      )
    fireEvent.click(document.querySelector('.attn > button')!)
    const fields = [...document.querySelectorAll<HTMLInputElement>('.attn__reply input')]
    expect(fields).toHaveLength(agents.length)
    return fields
  }
  const FIELDS: [string, () => Promise<HTMLInputElement>][] = [
    [
      'the provider key in set-up',
      async () => {
        drawSetup()
        return waitFor(() => {
          const key = document.querySelector<HTMLInputElement>(
            '.setup__overlay input[type="password"]',
          )
          expect(key).not.toBeNull()
          return key!
        })
      },
    ],
    ['the answer to an agent in the inbox', async () => inbox('y')[0]!],
    [
      'the search for a model beside the message box',
      async () => {
        const trigger = () => document.querySelector('.chat-route-trigger')!
        await waitFor(() => expect(trigger()).toBeEnabled())
        fireEvent.click(trigger())
        return document.querySelector<HTMLInputElement>('.chat-route-search')!
      },
    ],
    [
      'the filter of the files panel',
      async () => {
        act(() => useUi.getState().toggleFiles())
        return waitFor(() => {
          const filter = document.querySelector<HTMLInputElement>('.wsp input')
          expect(filter).not.toBeNull()
          return filter!
        })
      },
    ],
  ]
  it.each(FIELDS)('does not go on into a message: %s', async (_what, field) => {
    const user = await mount()
    const place = await field()
    await user.click(place)
    await user.keyboard('made-')
    expect(place).toHaveValue('made-')
    away()
    await user.keyboard('up')
    await back()
    await user.keyboard('-word{Enter}')
    expect(composer()).toHaveValue('')
    expect(sent()).toEqual([])
  })

  const BEFORE: [string, (user: ReturnType<typeof userEvent.setup>) => unknown][] = [
    ['clicked just now', () => {}],
    ['clicked two seconds ago', () => later(2_000)],
    [
      'clicked once more in the half word',
      async (user) => {
        await user.keyboard('made-')
        await user.click(document.activeElement!)
      },
    ],
    [
      'with half a word and no key for more than ten seconds',
      async (user) => {
        await user.keyboard('made-')
        later(TYPED_ON_MS + 1)
      },
    ],
    [
      'led to by a shortcut just now',
      async () => {
        const field = document.activeElement as HTMLElement
        act(() => composer().focus())
        await shortcut(() => field.focus())
      },
    ],
    [
      'reached by Tab from the answer before',
      async (user) => {
        const [first, next] = document.querySelectorAll('.attn__reply input')
        expect(first).toHaveFocus()
        await user.keyboard('made-')
        for (let i = 0; i < 9 && document.activeElement !== next; i++) await user.tab()
        expect(next).toHaveFocus()
      },
    ],
  ]
  it.each(BEFORE)('nor does a whole answer, the field of the inbox %s', async (_when, before) => {
    const user = await mount()
    await user.click(inbox('y', 'z')[0]!)
    await before(user)
    away()
    expect(document.body).toHaveFocus()
    await back()
    await user.keyboard('a whole answer{Enter}')
    expect(composer()).toHaveValue('')
    expect(sent()).toEqual([])
  })

  it('nothing behind set-up takes the focus, and the chat has it once it is finished', async () => {
    const user = await mount()
    drawSetup()
    act(() => (document.activeElement as HTMLElement).blur())
    away()
    await back()
    act(() => useUi.getState().offerComposerFocus())
    expect(document.body).toHaveFocus()
    await user.keyboard('{Meta>}n{/Meta}')
    expect(document.body).toHaveFocus()
    act(() => useBootstrap.getState().dismiss())
    expect(composer()).toHaveFocus()
  })

  const ENDS: [string, (user: ReturnType<typeof userEvent.setup>) => unknown][] = [
    ['Return', (user) => user.keyboard('{Enter}')],
    ['Escape', (user) => user.keyboard('{Escape}')],
    ['Tab', (user) => user.keyboard('{Tab}')],
    ['a click', (user) => user.click(document.body)],
    ['a shortcut of the app', (user) => user.keyboard('{Meta>}b{/Meta}')],
    [
      'a pause of ten seconds once the field has gone',
      () => {
        act(() => search().blur())
        later(TYPED_ON_MS + 1)
      },
    ],
  ]
  it.each(ENDS)('is finished with %s: the chat drawn anew has the focus', async (_how, ends) => {
    const user = await mount()
    await user.click(search())
    await user.keyboard('chat')
    await ends(user)
    act(() => search().blur())
    drawnAnew()
    expect(composer()).toHaveFocus()
  })

  it('nor is the box kept out by what a shortcut closes while the key is on its way', async () => {
    const user = await mount()
    await user.click(search())
    await user.keyboard('chat')
    act(() => search().blur())
    await shortcut(() => useUi.getState().offerComposerFocus())
    expect(composer()).toHaveFocus()
    // And the word is over.
    away()
    await back()
    expect(composer()).toHaveFocus()
  })

  it('a shortcut ends the word before it, not the one after it', async () => {
    const user = await mount()
    await user.click(search())
    await shortcut(() => {})
    // Put in by the menu of the mouse.
    fireEvent.input(search(), { target: { value: 'pasted' } })
    act(() => search().blur())
    drawnAnew()
    expect(document.body).toHaveFocus()
  })

  it('and not by ten seconds of typing on while the field is gone', async () => {
    const user = await mount()
    await user.click(search())
    await user.keyboard('ch')
    act(() => search().blur())
    for (const letter of 'at') {
      later(6_000)
      await user.keyboard(letter)
    }
    drawnAnew()
    expect(document.body).toHaveFocus()
  })

  it('a field that takes the focus by itself, and hands it on, ends no word', async () => {
    const user = await mount()
    await user.click(search())
    await user.keyboard('made-')
    act(() => search().blur())
    act(() => useUi.getState().openSettings())
    act(() => screen.getByRole('link', { name: /New session/ }).focus())
    act(() => useUi.getState().closeSettings())
    drawnAnew()
    expect(composer()).not.toHaveFocus()
  })

  it('a tick box is no word', async () => {
    await mount()
    act(() => composer().blur())
    fireEvent(document.body, new Event('input', { bubbles: true }))
    drawnAnew()
    expect(composer()).toHaveFocus()
  })

  it('and who was typing in the chat itself gets the box back', async () => {
    const user = await mount()
    await user.keyboard('hel')
    away()
    await back()
    expect(composer()).toHaveFocus()
  })
})

describe('the owner asks for the chat while there is none', () => {
  it('on another page, the caret in the session search', async () => {
    const user = await mount()
    act(() => void go('/flows'))
    await user.click(search())
    await user.keyboard('{Meta>}n{/Meta}')
    await waitFor(() => expect(composer()).toHaveFocus())
  })

  const THEN: [string, (user: ReturnType<typeof userEvent.setup>) => unknown, boolean][] = [
    ['has it as it comes', () => {}, true],
    ['not once he has typed on', (user) => user.keyboard('se'), false],
    [
      'not once he has gone to another field',
      async (user) => {
        act(() => useUi.getState().openSettings())
        await user.click(settingsSearch())
      },
      false,
    ],
    ['not much later', () => later(TYPED_ON_MS + 1), false],
  ]
  it.each(THEN)('while the gateway is away: %s', async (_what, then, takes) => {
    const user = await mount()
    away()
    await user.click(search())
    await user.keyboard('{Meta>}n{/Meta}')
    await then(user)
    const at = document.activeElement
    await back()
    if (takes) expect(composer()).toHaveFocus()
    else expect(at).toHaveFocus()
  })

  it.each([
    ['nothing', ''],
    ['a word', 'mod'],
  ])('from the menu of the app, and Settings goes with %s typed in it', async (_what, typed) => {
    const user = await mount()
    act(() => void go('/flows'))
    act(() => screen.getByRole('link', { name: /New session/ }).focus())
    act(() => useUi.getState().openSettings())
    const field = settingsSearch()
    expect(field).toHaveFocus()
    if (typed) await user.keyboard(typed)
    act(() => {
      useUi.getState().closeSettings()
      void go('/sessions')
      useUi.getState().requestComposerFocus()
      // jsdom tells nobody of a field that goes.
      fireEvent.focusOut(field)
    })
    await waitFor(() => expect(composer()).toHaveFocus())
  })

  it('and it is answered once', async () => {
    const user = await mount()
    await user.keyboard('{Meta>}n{/Meta}')
    await user.click(search())
    drawnAnew()
    expect(search()).toHaveFocus()
  })
})

it('a dialog opened while nobody had the focus leaves it to the chat', async () => {
  const user = await mount()
  away()
  act(() => useUi.getState().openSettings())
  await back()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(composer()).toHaveFocus())
})

// What is typed on for a wallet sheet that has gone is dropped meanwhile: lib/typed-on.ts.
describe('while typed keys are dropped', () => {
  it('a click ends that and the unfinished word: the chat drawn anew has the focus', async () => {
    const user = await mount()
    await user.click(search())
    await user.keyboard('made-')
    dropTypedOn()
    act(() => search().blur())
    await user.keyboard('up')
    drawnAnew()
    expect(document.body).toHaveFocus()
    await user.click(document.body)
    drawnAnew()
    expect(composer()).toHaveFocus()
    expect(composer()).toHaveValue('')
  })

  it('Tab leads into Settings that was opened from the menu of the app', async () => {
    const hand = pressClock()
    const user = await mount()
    act(() => composer().blur())
    dropTypedOn()
    act(() => useUi.getState().openSettings())
    await user.keyboard('up')
    expect(document.body).toHaveFocus()
    await user.tab()
    expect(settingsSearch()).toHaveFocus()
    hand.pass(MEANT_MS)
    await user.keyboard('mod')
    expect(settingsSearch()).toHaveValue('mod')
  })
})
