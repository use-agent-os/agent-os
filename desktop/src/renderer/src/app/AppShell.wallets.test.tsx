import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes, useNavigate } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DEFAULT_SETTINGS } from '@shared/settings'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { useApprovals } from '@/services/approval-monitor'
import { ApprovalDialog } from '~/components/approval/ApprovalDialog'
import { MEANT_MS, TYPED_ON_MS } from '~/lib/typed-on'
import { useGateway } from '~/stores/gateway'
import { useSettings } from '~/stores/settings'
import { useTradingUi, writeTradingSessionKey } from '~/stores/trading-ui'
import { useUi } from '~/stores/ui'
import { SessionRoute } from '~/views/trading/desk/SessionRoute'
import { renderDesk, WALLET } from '~/views/trading/test-utils'
import type { Wallet } from '~/views/trading/types'
import type { WalletSheetMode } from '~/views/trading/WalletSheet'
import { pressClock } from '~/test/press-clock'
import { AppShell } from './AppShell'

// The first wallets of a vault change what the desk draws, often before the answer
// that says what was made is here. Recovery phrases are handed out once, by the sheet
// that asked: nothing but closing it may take it away. The shell, the session route and
// the full desk are the app's own here; what else the shell carries is not.

const rpcCall = vi.fn()
const rpc = { call: rpcCall, waitForConnection: async () => {}, on: () => () => {} }
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('~/stores/gateway', async (original) => ({
  ...(await original<typeof import('~/stores/gateway')>()),
  bindGatewayEvents: () => () => {},
}))
vi.mock('~/stores/updates', () => ({ bindUpdateEvents: () => () => {} }))
vi.mock('~/stores/bootstrap', () => ({ bindBootstrapEvents: () => () => {} }))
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
vi.mock('~/components/Sidebar', () => ({ Sidebar: () => null }))
vi.mock('~/components/Toolbar', () => ({ Toolbar: () => null }))
vi.mock('~/components/UpdateNotices', () => ({ UpdateNotices: () => null }))
vi.mock('~/components/pet/PetOverlay', () => ({ PetOverlay: () => null }))
vi.mock('~/views/setup/SetupOverlay', () => ({ SetupOverlay: () => null }))
vi.mock('~/views/jobs/JobsPanel', () => ({ JobsPanel: () => null }))
vi.mock('~/views/settings/SettingsPanel', () => ({ SettingsPanel: () => null }))
vi.mock('~/views/skills/SkillsPanel', () => ({ SkillsPanel: () => null }))
vi.mock('@/views/chat/RoutePicker', () => ({ RoutePicker: () => null }))
/** The app's own chat, where a test is about what is typed. */
const chat = { real: false }
vi.mock('~/views/chat/ChatView', async (original) => {
  const { ChatView } = await original<typeof import('~/views/chat/ChatView')>()
  return {
    ChatView: (props: Parameters<typeof ChatView>[0]) =>
      chat.real ? <ChatView {...props} /> : <div data-testid="chat-view" />,
  }
})

const DESK = 'agent:trading:webchat:trading-t1'
const MADE: Wallet[] = ['a', 'b'].map((c, i) => ({
  ...WALLET,
  address: `0x${c.repeat(40)}`,
  label: `Bot ${i + 1}`,
  primary: i === 0,
}))
const SECRETS = MADE.map((w, i) => ({
  address: w.address,
  privateKey: `made-up-key-${i + 1}`,
  mnemonic: `made up phrase ${i + 1}`,
}))
const ANSWERS: Record<string, unknown> = {
  'wallet.createBatch': { batchId: 'batch-1', expiresInS: 900, wallets: MADE },
  'wallet.importBatch': {
    imported: 1,
    results: [
      { index: 0, status: 'imported' },
      { index: 1, status: 'invalid', error: 'too short' },
    ],
  },
}

// The query library tells what it read one timer later.
const drawn = () => new Promise((done) => setTimeout(done))

let wallets: Wallet[]
let unlocked: boolean
/** Gives the answer the bulk write waits for. */
let answer: () => void
let saved: Blob[]
let go: ReturnType<typeof useNavigate>

function Nav() {
  const navigate = useNavigate()
  // eslint-disable-next-line react-hooks/globals
  go = navigate
  return null
}

function gateway(state: string, url: string | null = 'http://x') {
  act(() =>
    useGateway.setState({ status: { state, pid: 1, url, error: null } } as Parameters<
      typeof useGateway.setState
    >[0]),
  )
}

class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', NoResize)
  wallets = []
  unlocked = true
  chat.real = false
  saved = []
  rpcCall.mockReset()
  rpcCall.mockImplementation(async (method: string) => {
    if (method in ANSWERS)
      return new Promise((resolve) => {
        answer = () => resolve(ANSWERS[method])
      })
    switch (method) {
      case 'trading.status':
        return {
          enabled: true,
          chains: [],
          limits: { approvalThresholdUsd: 100, dailyCapUsd: 1000, approvalTtlSeconds: 900 },
        }
      case 'wallet.status':
        return { initialized: true, unlocked, unlockMode: 'auto', walletCount: wallets.length }
      case 'wallet.list':
        return { wallets, primary: wallets[0]?.address ?? null }
      case 'wallet.exportBatch':
        return { wallets: SECRETS }
      case 'wallet.export':
        return { keystoreJson: 'made-up-keystore' }
      default:
        return {}
    }
  })
  URL.createObjectURL = vi.fn((blob: Blob) => {
    saved.push(blob)
    return 'blob:csv'
  })
  URL.revokeObjectURL = vi.fn()
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  localStorage.clear()
  writeTradingSessionKey(DESK)
  useTradingUi.setState({ deskMode: true, walletSheet: null })
  useSettings.setState({ loaded: true, settings: structuredClone(DEFAULT_SETTINGS) })
  gateway('running')
})

afterEach(() => {
  cleanup() // While the gateway still answers: a chat says goodbye to it.
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function mount() {
  const desk = renderDesk(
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
  act(() => void go(`/sessions/${encodeURIComponent(DESK)}`))
  /** The list as the gateway has it now, read again and drawn. */
  const readList = (now: Wallet[] = MADE) =>
    act(async () => {
      wallets = now
      await desk.client.refetchQueries({ queryKey: ['trading', 'wallets'] })
      await drawn()
    })
  return { ...desk, readList }
}

async function createTwo() {
  fireEvent.click(await screen.findByTestId('wallet-create'))
  fireEvent.click(screen.getByTestId('create-tab-bulk'))
  fireEvent.change(screen.getByLabelText('Number of wallets'), { target: { value: '2' } })
  fireEvent.click(screen.getByTestId('create-bulk-submit'))
  await waitFor(() => expect(rpcCall).toHaveBeenCalledWith('wallet.createBatch', expect.anything()))
}

async function importTwo() {
  fireEvent.click(await screen.findByRole('button', { name: 'Import wallet' }))
  fireEvent.click(screen.getByTestId('import-tab-bulk'))
  fireEvent.change(screen.getByRole('textbox'), { target: { value: `${'ab'.repeat(32)}\n0x2` } })
  fireEvent.click(screen.getByTestId('import-bulk-submit'))
  await waitFor(() => expect(rpcCall).toHaveBeenCalledWith('wallet.importBatch', expect.anything()))
}

const giveAnswer = () => act(async () => answer())
const sent = (method: string) => rpcCall.mock.calls.filter((c) => c[0] === method)

describe('the first wallets, made or imported in bulk at the full desk', () => {
  it.each(['before', 'after'])('hands out the phrases when the list is there %s', async (when) => {
    const { readList } = mount()
    await createTwo()
    if (when === 'before') {
      await readList()
      // The desk of a vault with wallets is drawn, and the sheet still works on it.
      expect(screen.getByTestId('trading-desk')).toBeInTheDocument()
      expect(screen.getByTestId('create-bulk-submit')).toBeDisabled()
    }
    await giveAnswer()
    if (when === 'after') await readList()
    expect(screen.getByTestId('trading-desk')).toBeInTheDocument()
    expect(screen.getByTestId('batch-wallets')).toHaveTextContent('Bot 2')

    fireEvent.change(screen.getByLabelText('Vault password'), { target: { value: 'hunter22' } })
    fireEvent.click(screen.getByTestId('batch-download'))
    await waitFor(() => expect(saved).toHaveLength(1))
    expect(await saved[0]!.text()).toContain('made up phrase 2')
    expect(sent('wallet.exportBatch').map((c) => c[1])).toEqual([
      { batchId: 'batch-1', password: 'hunter22' },
    ])
    expect(sent('wallet.createBatch')).toHaveLength(1)
  })

  it.each(['before', 'after'])('says which keys failed when the list is %s', async (when) => {
    const { readList } = mount()
    await importTwo()
    if (when === 'before') await readList()
    await giveAnswer()
    if (when === 'after') await readList()
    expect(screen.getByTestId('trading-desk')).toBeInTheDocument()
    expect(screen.getByTestId('import-bulk-failures')).toHaveTextContent('too short')
  })
})

describe('what else changed around the page with the phrases', () => {
  async function phrases() {
    const desk = mount()
    await createTwo()
    await giveAnswer()
    await desk.readList()
    return desk
  }
  const stands = () => expect(screen.getByTestId('batch-wallets')).toBeInTheDocument()

  it('stands while the gateway is away for a moment', async () => {
    await phrases()
    gateway('starting')
    stands()
    gateway('running')
    stands()
  })

  it('stands when the chat desk and the full desk change places', async () => {
    await phrases()
    act(() => useTradingUi.setState({ deskMode: false }))
    expect(screen.getByTestId('chat-view')).toBeInTheDocument()
    stands()
  })

  it('stands over another page', async () => {
    await phrases()
    act(() => void go('/flows'))
    expect(screen.getByText('elsewhere')).toBeInTheDocument()
    stands()
  })

  it('comes up although the desk was left while the wallets were made', async () => {
    mount()
    await createTwo()
    act(() => void go('/flows'))
    await giveAnswer()
    stands()
  })

  it('the words of an import stand over another page too', async () => {
    mount()
    await importTwo()
    await giveAnswer()
    act(() => void go('/flows'))
    expect(screen.getByText('elsewhere')).toBeInTheDocument()
    expect(screen.getByTestId('import-bulk-failures')).toHaveTextContent('too short')
  })

  it('goes with its gateway: another one has no such batch and gets no password', async () => {
    await phrases()
    gateway('stopped', null)
    stands()
    gateway('running', 'http://other')
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(useTradingUi.getState().walletSheet).toBeNull()
  })
})

it('a sheet opened from the BOOK outlives a BOOK that had to fold', async () => {
  wallets = MADE
  useTradingUi.setState({ deskMode: false, bookOpen: true })
  mount()
  const book = await screen.findByTestId('book')
  fireEvent.click(within(book).getByRole('button', { name: 'Switch wallet' }))
  fireEvent.click(await screen.findByText('Manage wallets'))
  fireEvent.click(await screen.findByTestId('manage-create'))
  fireEvent.click(screen.getByTestId('create-tab-bulk'))
  fireEvent.click(screen.getByTestId('create-bulk-submit'))
  await waitFor(() => expect(sent('wallet.createBatch')).toHaveLength(1))
  act(() => useTradingUi.setState({ bookOpen: false }))
  expect(screen.queryByTestId('book')).toBeNull()
  await giveAnswer()
  expect(screen.getByTestId('batch-wallets')).toBeInTheDocument()
})

describe('a sheet that owes nothing', () => {
  async function revealed() {
    wallets = [MADE[0]!]
    const desk = mount()
    await screen.findByTestId('trading-desk')
    act(() => useTradingUi.getState().openWalletSheet({ kind: 'export', wallet: MADE[0]! }))
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: 'hunter22' } })
    fireEvent.click(screen.getByTestId('export-reveal'))
    expect(await screen.findByTestId('export-secret')).toHaveTextContent('made-up-keystore')
    return desk
  }

  it('goes when the desk is left, and a key shown in it', async () => {
    await revealed()
    act(() => void go('/sessions/agent%3Amain%3Awebchat%3Ax'))
    expect(screen.getByTestId('chat-view')).toBeInTheDocument()
    expect(screen.queryByRole('alertdialog')).toBeNull()
    act(() => void go(`/sessions/${encodeURIComponent(DESK)}`))
    await screen.findByTestId('trading-desk')
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it('goes when the gateway does', async () => {
    await revealed()
    gateway('starting')
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it('goes once its gateway is known, when it was opened at an unknown one', async () => {
    wallets = MADE
    gateway('running', null)
    mount()
    await screen.findByTestId('trading-desk')
    act(() => useTradingUi.getState().openWalletSheet({ kind: 'export', wallet: MADE[0]! }))
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    gateway('running')
    expect(screen.queryByRole('alertdialog')).toBeNull()
  })

  it('leaves no key on screen over a vault that was locked', async () => {
    const { client } = await revealed()
    unlocked = false
    await act(async () => {
      await client.refetchQueries({ queryKey: ['trading', 'wallet-status'] })
      await drawn()
    })
    expect(screen.queryByTestId('export-secret')).toBeNull()
    expect(document.body.innerHTML).not.toContain('made-up-keystore')
  })
})

describe('a press that began before the page with the phrases stood', () => {
  let now = 0
  beforeEach(() => {
    now = 10_000
    vi.spyOn(performance, 'now').mockImplementation(() => now)
  })
  /** An event of the hand, at the time it is by the clock of events. */
  const at = (el: Element, event: Event) => {
    Object.defineProperty(event, 'timeStamp', { value: now })
    fireEvent(el, event)
  }
  const mouse = (el: Element, type: string) =>
    at(el, new MouseEvent(type, { bubbles: true, cancelable: true, button: 0, detail: 1 }))
  const key = (el: Element, name: string, repeat = false) =>
    at(el, new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true, repeat }))
  const close = () => screen.getByTestId('batch-done')
  const ways: Record<string, [() => void, () => void]> = {
    'the mouse, on Close': [() => mouse(close(), 'pointerdown'), () => mouse(close(), 'click')],
    'the mouse, on what is around the sheet': [
      () => mouse(document.querySelector('.trd-modal__overlay')!, 'pointerdown'),
      () => mouse(document.querySelector('.trd-modal__overlay')!, 'mousedown'),
    ],
    Enter: [
      () => key(close(), 'Enter'),
      () => {
        key(close(), 'Enter', true)
        at(close(), new MouseEvent('click', { bubbles: true, cancelable: true, detail: 0 }))
      },
    ],
    Space: [
      () => key(close(), ' '),
      () => at(close(), new MouseEvent('click', { bubbles: true, cancelable: true, detail: 0 })),
    ],
    Escape: [() => key(close(), 'Escape'), () => key(close(), 'Escape', true)],
  }

  it.each(Object.keys(ways))('%s: does not close it, and the next one does', async (way) => {
    const [begin, end] = ways[way]!
    mount()
    await createTwo()
    await giveAnswer()
    now += 300
    begin()
    expect(screen.getByTestId('batch-wallets')).toBeInTheDocument()
    now += 600
    end()
    expect(screen.getByTestId('batch-wallets')).toBeInTheDocument()
    at(close(), new KeyboardEvent('keyup', { key: way, bubbles: true }))
    await act(drawn)
    begin()
    if (screen.queryByTestId('batch-wallets')) end()
    expect(screen.queryByTestId('batch-wallets')).toBeNull()
  })
  it.each(['Enter', 'Space', 'Escape'])('%s held, and Shift touched: no new press', async (way) => {
    const [begin, end] = ways[way]!
    mount()
    await createTwo()
    await giveAnswer()
    now += 200
    begin()
    now += 500
    key(close(), 'Shift')
    at(close(), new KeyboardEvent('keyup', { key: 'Shift', bubbles: true }))
    now += 300
    if (way === 'Space') key(close(), ' ', true)
    end()
    expect(screen.getByTestId('batch-wallets')).toBeInTheDocument()
  })
})

describe('a vault that is locked while a sheet stands', () => {
  const KEY = 'ab'.repeat(32)
  const KEYSTORE = '{"made":"up"}'
  const lock = (client: ReturnType<typeof mount>['client'], now: boolean | Error = false) =>
    act(async () => {
      if (typeof now === 'boolean') unlocked = now
      else rpcCall.mockImplementation(async () => Promise.reject(now))
      await client.refetchQueries({ queryKey: ['trading', 'wallet-status'] })
      await drawn()
    })
  const type = (label: string | RegExp, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } })
  async function at(mode: WalletSheetMode) {
    wallets = MADE
    const desk = mount()
    await screen.findByTestId('trading-desk')
    act(() => useTradingUi.getState().openWalletSheet(mode))
    return desk
  }
  const held = () =>
    [...document.querySelectorAll<HTMLInputElement>('.trd-modal input, .trd-modal textarea')]
      .filter((field) => !/radio|checkbox/.test(field.type))
      .map((field) => field.value)
      .join('')

  const SHEETS: [string, WalletSheetMode, () => void][] = [
    ['a key for an import', { kind: 'import' }, () => type('Private key', KEY)],
    [
      'a keystore and its password',
      { kind: 'import' },
      () => {
        fireEvent.click(screen.getByRole('radio', { name: 'Keystore file' }))
        type('Keystore JSON', KEYSTORE)
        type('Keystore password', 'hunter22')
      },
    ],
    [
      'keys in bulk',
      { kind: 'import' },
      () => {
        fireEvent.click(screen.getByTestId('import-tab-bulk'))
        type('Private keys', `${KEY}\n${KEY}`)
      },
    ],
    ['for an export', { kind: 'export', wallet: MADE[0]! }, () => type(/password/i, 'hunter22')],
    ['for a removal', { kind: 'remove', wallet: MADE[0]! }, () => type(/password/i, 'hunter22')],
    ['to remove two', { kind: 'removeMany', wallets: MADE }, () => type(/password/i, 'hunter22')],
  ]

  it.each(SHEETS)('holds nothing that was typed: %s', async (_what, mode, fill) => {
    const { client } = await at(mode)
    fill()
    const typed = held()
    expect(typed).not.toBe('')
    // A read that fails says nothing about the vault.
    const answers = rpcCall.getMockImplementation()!
    await lock(client, new Error('busy'))
    expect(held()).toBe(typed)
    rpcCall.mockImplementation(answers)
    await lock(client)
    expect(held()).toBe('')
    expect(document.body.innerHTML).not.toContain(KEY)
    // Nor in the kinds of an import that are not on screen, once it is open again.
    await lock(client, true)
    for (const kind of screen.queryAllByRole('radio')) {
      fireEvent.click(kind)
      expect(held()).toBe('')
    }
  })

  it('an import on its way still says which rows failed, and names no key', async () => {
    const { client } = await at({ kind: 'import' })
    fireEvent.click(screen.getByTestId('import-tab-bulk'))
    type('Private keys', `${KEY}\n0x2`)
    fireEvent.click(screen.getByTestId('import-bulk-submit'))
    await waitFor(() => expect(sent('wallet.importBatch')).toHaveLength(1))
    await lock(client)
    expect(held()).toBe('')
    await giveAnswer()
    expect(screen.getByTestId('import-bulk-failures')).toHaveTextContent('Row 1: too short')
    expect(held()).toBe('')
  })

  it('the page with the phrases loses the password, and can still be asked', async () => {
    const { client } = await at({ kind: 'create' })
    fireEvent.click(screen.getByTestId('create-tab-bulk'))
    fireEvent.click(screen.getByTestId('create-bulk-submit'))
    await waitFor(() => expect(sent('wallet.createBatch')).toHaveLength(1))
    await giveAnswer()
    type('Vault password', 'hunter22')
    await lock(client)
    expect(screen.getByLabelText('Vault password')).toHaveValue('')
    rpcCall.mockImplementation(async () =>
      Promise.reject(Object.assign(new Error('gone'), { code: 'wallet.batch_expired' })),
    )
    type('Vault password', 'hunter22')
    fireEvent.click(screen.getByTestId('batch-download'))
    expect(await screen.findByTestId('batch-expired')).toBeInTheDocument()
  })
})

/** jsdom knows `inert` as an attribute only. A browser gives no focus to what is in it. */
function focusAsInABrowser() {
  const focus = HTMLElement.prototype.focus
  vi.spyOn(HTMLElement.prototype, 'focus').mockImplementation(function (this: HTMLElement, ...how) {
    if (!this.closest('[inert]')) focus.apply(this, how)
  })
}

describe('what is typed while a wallet sheet stands, with the chat behind it', () => {
  const NEXT = `/sessions/${encodeURIComponent('agent:trading:webchat:trading-t2')}`
  const composer = () => document.querySelector('textarea')!
  const field = () => screen.getByLabelText<HTMLInputElement>('Vault password')

  beforeEach(() => {
    chat.real = true
    useTradingUi.setState({ deskMode: false })
    focusAsInABrowser()
  })
  afterEach(() => useApprovals.getState().clear())

  async function phrases() {
    const desk = mount()
    await createTwo()
    await giveAnswer()
    await desk.readList()
    return { ...desk, user: userEvent.setup() }
  }

  it.each<[string, () => void]>([
    [
      'the gateway is away for a moment',
      () => {
        gateway('starting')
        gateway('running')
      },
    ],
    [
      'chat desk and full desk change places',
      () => {
        act(() => useTradingUi.setState({ deskMode: true }))
        act(() => useTradingUi.setState({ deskMode: false }))
      },
    ],
    ['another desk session opens', () => act(() => void go(NEXT))],
    ['something asks for the chat', () => act(() => useUi.getState().requestComposerFocus())],
  ])('goes on into its field when %s, and never to the agent', async (_when, happens) => {
    const { user } = await phrases()
    await user.click(field())
    await user.keyboard('made-')
    happens()
    expect(composer()).toBeInTheDocument()
    await user.keyboard('up-password')
    expect(field()).toHaveValue('made-up-password')
    expect(composer()).toHaveValue('')
    await user.keyboard('{Enter}')
    await waitFor(() => expect(sent('wallet.exportBatch')).toHaveLength(1))
    expect(sent('wallet.exportBatch')[0]![1]).toMatchObject({ password: 'made-up-password' })
    expect(sent('chat.send')).toEqual([])
  })

  it('goes into the field of the page with the phrases without a click', async () => {
    const { user } = await phrases()
    expect(field()).toHaveFocus()
    await user.keyboard('made-up{Enter}')
    await waitFor(() => expect(sent('wallet.exportBatch')).toHaveLength(1))
    expect(composer()).toHaveValue('')
    expect(screen.getByTestId('batch-wallets')).toBeInTheDocument()
  })

  it('goes to a dialog above the sheet, and back into the field after it', async () => {
    const { user } = await phrases()
    await user.keyboard('made-')
    act(() =>
      useApprovals.getState().upsert({ id: 'p1', namespace: 'exec', toolName: 'exec' } as never),
    )
    expect(await screen.findByRole('button', { name: 'Deny' })).toHaveFocus()
    act(() => useApprovals.getState().clear())
    await waitFor(() => expect(field()).toHaveFocus())
    await user.keyboard('up')
    expect(field()).toHaveValue('made-up')
  })

  it('goes to the chat once the sheet is closed, and in a new session', async () => {
    const { user } = await phrases()
    vi.spyOn(performance, 'now').mockReturnValue(performance.now() + 1000)
    fireEvent.click(screen.getByTestId('batch-done'))
    expect(screen.queryByTestId('batch-wallets')).toBeNull()
    await waitFor(() => expect(composer()).toHaveFocus())
    await user.keyboard('hello')
    expect(composer()).toHaveValue('hello')
    act(() => composer().blur())
    act(() => useUi.getState().requestComposerFocus())
    expect(composer()).toHaveFocus()
  })
})

describe('what is typed on for a wallet sheet that is gone', () => {
  const SHEETS: [string, WalletSheetMode, RegExp][] = [
    ['an export', { kind: 'export', wallet: MADE[0]! }, /password/i],
    ['a removal', { kind: 'remove', wallet: MADE[0]! }, /password/i],
    ['an import', { kind: 'import' }, /^Private key/],
  ]
  const WAYS: [string, () => void][] = [
    [
      'the gateway was away for a moment',
      () => {
        gateway('starting')
        gateway('running')
      },
    ],
    ['another chat was opened', () => act(() => void go('/sessions/agent%3Amain%3Awebchat%3Ax'))],
  ]
  const composer = () => document.querySelector('textarea')!
  const asked = () => act(() => useUi.getState().requestComposerFocus())

  beforeEach(() => {
    chat.real = true
    wallets = MADE
    useTradingUi.setState({ deskMode: false })
    focusAsInABrowser()
  })
  // The guard of one test, and its request, are not those of the next.
  afterEach(() => {
    fireEvent.pointerDown(document.body)
    useApprovals.getState().clear()
  })

  async function typing([, mode, field]: (typeof SHEETS)[number], user = userEvent.setup()) {
    mount()
    await screen.findByTestId('wallet-seat')
    act(() => useTradingUi.getState().openWalletSheet(mode))
    await user.click(screen.getByLabelText(field))
    await user.keyboard('made-')
    return user
  }
  const gone = () => expect(useTradingUi.getState().walletSheet).toBeNull()

  it.each(SHEETS.flatMap((sheet) => WAYS.map((way) => [sheet[0], way[0], sheet, way[1]] as const)))(
    'goes nowhere: %s, and %s',
    async (_sheet, _way, sheet, goes) => {
      const user = await typing(sheet)
      goes()
      gone()
      await user.keyboard('up-pass')
      // Whatever asks for the chat meanwhile, and however often it is drawn anew.
      asked()
      await user.keyboard('word?{Enter}')
      await act(drawn)
      expect(sent('chat.send')).toEqual([])
      expect(composer()).toHaveValue('')
      expect(document.body).toHaveFocus()
      expect(screen.queryByRole('dialog')).toBeNull()
    },
  )

  it.each<[string, (user: ReturnType<typeof userEvent.setup>) => Promise<unknown>]>([
    ['a click', (user) => user.click(composer())],
    ['Cmd+N', (user) => user.keyboard('{Meta>}n{/Meta}')],
  ])('%s gives the chat the focus again', async (_how, moves) => {
    const user = await typing(SHEETS[0]!)
    WAYS[1]![1]()
    await user.keyboard('up')
    await moves(user)
    await waitFor(() => expect(composer()).toHaveFocus())
    await user.keyboard('hello')
    expect(composer()).toHaveValue('hello')
  })

  /** Tab until *el* has the focus. */
  const tabTo = async (user: ReturnType<typeof userEvent.setup>, el: () => Element | null) => {
    for (let i = 0; i < 60 && document.activeElement !== el(); i++) await user.tab()
    expect(el()).toHaveFocus()
  }
  const approval = () =>
    act(() =>
      useApprovals.getState().upsert({ id: 'p1', namespace: 'exec', toolName: 'exec' } as never),
    )
  const deny = () => screen.findByRole('button', { name: 'Deny' })
  const nothingArrived = async () => {
    await act(drawn)
    expect(sent('chat.send')).toEqual([])
    expect(composer()).toHaveValue('')
  }

  it.each(WAYS)(
    'goes nowhere when a request came up over the sheet, and %s',
    async (_way, goes) => {
      const user = await typing(SHEETS[0]!)
      approval()
      expect(await deny()).toHaveFocus()
      goes()
      gone()
      await user.keyboard('up')
      act(() => useApprovals.getState().clear())
      asked()
      await user.keyboard('word{Enter}')
      await nothingArrived()
    },
  )

  it('goes nowhere after Tab, which is typed between two passwords', async () => {
    const user = await typing(['', { kind: 'import' }, /^Private key/])
    WAYS[1]![1]()
    await user.keyboard('up{Tab}made-')
    expect(document.body).not.toHaveFocus()
    asked()
    await user.keyboard('word{Enter}')
    await nothingArrived()
    // The move of Tab is one: what a program does in the same moment is none of it.
    const link = screen.getAllByRole('button')[0]!
    fireEvent.keyDown(link, { key: 'Tab' })
    act(() => link.focus())
    act(() => composer().focus())
    expect(document.body).toHaveFocus()
  })

  it('presses no button of a dialog, and is not over with one', async () => {
    const user = await typing(SHEETS[0]!)
    WAYS[0]![1]()
    approval()
    const button = await deny()
    const pressed = vi.fn()
    button.addEventListener('click', pressed)
    await user.keyboard('up pa{Enter}')
    expect(pressed).not.toHaveBeenCalled()
    // The click of a key that went down before the sheet had gone.
    fireEvent.click(button, { detail: 0 })
    act(() => useApprovals.getState().clear())
    asked()
    await user.keyboard('word{Enter}')
    await nothingArrived()
  })

  it('the keyboard alone is enough: a key after a short pause is meant where Tab led', async () => {
    const hand = pressClock()
    const user = await typing(SHEETS[0]!)
    WAYS[1]![1]()
    await user.keyboard('up')
    await tabTo(user, composer)
    await user.keyboard('pass')
    expect(composer()).toHaveValue('')
    hand.pass(MEANT_MS)
    await user.keyboard('hello')
    expect(composer()).toHaveValue('hello')
  })

  it('a pause before a key on a button that took the focus by itself ends nothing', async () => {
    const hand = pressClock()
    const user = await typing(SHEETS[0]!)
    approval()
    await deny()
    WAYS[1]![1]()
    await user.keyboard('up')
    const pressed = vi.fn()
    ;(await deny()).addEventListener('click', pressed)
    hand.pass(MEANT_MS)
    // Held for longer than that, too: its click comes as it is let go.
    await user.keyboard('{ >}')
    hand.pass(MEANT_MS)
    await user.keyboard('{/ }')
    expect(pressed).toHaveBeenCalledOnce()
    // Answered, and the dialog asks for the chat as it closes.
    act(() => useApprovals.getState().clear())
    asked()
    await user.keyboard('pass-word{Enter}')
    await nothingArrived()
  })

  it('nor does a key where Tab had led, once the focus came back there by itself', async () => {
    const hand = pressClock()
    const user = await typing(SHEETS[0]!)
    WAYS[1]![1]()
    approval()
    await deny()
    const reason = screen.getByRole('button', { name: 'Add Reason…' })
    await tabTo(user, () => reason)
    act(() => screen.getByRole('button', { name: 'Deny' }).focus())
    act(() => reason.focus())
    hand.pass(MEANT_MS)
    await user.keyboard('{Enter}')
    asked()
    expect(composer()).not.toHaveFocus()
    await user.keyboard('word{Enter}')
    await nothingArrived()
  })

  it('a button that Tab led to, pressed after a short pause, opens a field that takes letters', async () => {
    const hand = pressClock()
    const user = await typing(SHEETS[0]!)
    WAYS[1]![1]()
    approval()
    await deny()
    await tabTo(user, () => screen.getByRole('button', { name: 'Add Reason…' }))
    hand.pass(MEANT_MS)
    await user.keyboard('{Enter}')
    const reason = document.querySelector<HTMLInputElement>('.approval-dialog__reason')!
    act(() => reason.focus())
    await user.keyboard('hello')
    expect(reason).toHaveValue('hello')
  })

  it('a dialog keeps the focus on its button, and is given none in a field', async () => {
    pressClock()
    await typing(SHEETS[0]!)
    WAYS[1]![1]()
    approval()
    expect(await deny()).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Add Reason…' }), { detail: 0 })
    const reason = document.querySelector<HTMLInputElement>('.approval-dialog__reason')!
    act(() => reason.focus())
    expect(reason).not.toHaveFocus()
  })

  it('a key with Cmd that the app does not take ends nothing', async () => {
    const user = await typing(SHEETS[0]!)
    WAYS[1]![1]()
    await user.keyboard('{Meta>}v{/Meta}')
    await act(drawn)
    asked()
    expect(document.body).toHaveFocus()
  })

  it('who types in a field above the sheet goes on there', async () => {
    const user = await typing(SHEETS[0]!)
    approval()
    await user.click(await screen.findByRole('button', { name: 'Add Reason…' }))
    const reason = document.querySelector<HTMLInputElement>('.approval-dialog__reason')!
    await user.click(reason)
    await user.keyboard('not ')
    WAYS[1]![1]()
    gone()
    await user.keyboard('now')
    expect(reason).toHaveValue('not now')
  })

  it('assistive technology may click, without a pointer, when nobody was typing', async () => {
    const hand = pressClock()
    await typing(SHEETS[0]!)
    WAYS[1]![1]()
    hand.pass(MEANT_MS)
    fireEvent.click(composer(), { detail: 0 })
    asked()
    expect(composer()).toHaveFocus()
  })

  it('a frame that takes the focus, or Tab out of the page, is no other window', async () => {
    const user = await typing(SHEETS[0]!)
    WAYS[1]![1]()
    const has = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    fireEvent.blur(window)
    asked()
    expect(document.body).toHaveFocus()
    has.mockReturnValue(false)
    fireEvent.keyDown(document.body, { key: 'Tab' })
    fireEvent.blur(window)
    await act(drawn)
    asked()
    expect(document.body).toHaveFocus()
    await user.keyboard('word{Enter}')
    await nothingArrived()
    fireEvent.blur(window)
    asked()
    expect(composer()).toHaveFocus()
  })

  it('a paste does not go into the box that gave the focus up', async () => {
    await typing(SHEETS[0]!)
    WAYS[1]![1]()
    asked()
    const paste = new InputEvent('beforeinput', { bubbles: true, cancelable: true })
    fireEvent(composer(), paste)
    expect(paste.defaultPrevented).toBe(true)
  })

  it('a program may move the focus again after a pause, not while the hand types', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = await typing(
      SHEETS[0]!,
      userEvent.setup({ advanceTimers: (ms) => void vi.advanceTimersByTime(ms) }),
    )
    WAYS[0]![1]()
    for (let i = 0; i < 3; i++) {
      act(() => void vi.advanceTimersByTime(TYPED_ON_MS - 1000))
      await user.keyboard('u')
      asked()
      expect(document.body).toHaveFocus()
    }
    act(() => void vi.advanceTimersByTime(TYPED_ON_MS))
    asked()
    expect(composer()).toHaveFocus()
    vi.useRealTimers()
  })

  it.each([
    ['Escape', () => userEvent.keyboard('{Escape}')],
    ['Cancel', () => userEvent.click(screen.getAllByRole('button', { name: 'Cancel' }).at(-1)!)],
  ])('closed with %s by the owner, the chat takes letters', async (_how, closes) => {
    const user = await typing(SHEETS[0]!)
    await closes()
    gone()
    await waitFor(() => expect(composer()).toHaveFocus())
    await user.keyboard('hello')
    expect(composer()).toHaveValue('hello')
  })
})
