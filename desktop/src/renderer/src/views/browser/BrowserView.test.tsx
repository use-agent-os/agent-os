import { CONNECTION_GRACE_MS } from '@/lib/gateway-methods'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { BrowserView, type BrowserViewProps } from './BrowserView'

type Params = Record<string, unknown>
type Reply = (params: Params) => unknown

const replies = new Map<string, Reply>()
const rpc = {
  call: vi.fn(async (method: string, params: Params) => {
    const reply = replies.get(method)
    if (!reply) throw Object.assign(new Error('unknown method'), { code: 'METHOD_NOT_FOUND' })
    return reply(params)
  }),
  waitForConnection: vi.fn(async () => {}),
  // The connection's state, as the shared client reports it (`_state`).
  state: 'connected' as string,
  listeners: new Set<(state: string) => void>(),
  on(event: string, handler: (state: string) => void) {
    if (event !== '_state') return () => {}
    rpc.listeners.add(handler)
    return () => rpc.listeners.delete(handler)
  },
  setState(state: string) {
    rpc.state = state
    for (const handler of [...rpc.listeners]) handler(state)
  },
  methods: null as readonly string[] | null,
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

const openExternal = vi.hoisted(() => vi.fn(async (url: string) => void url))
vi.mock('~/lib/desktop-api', () => ({ desktopApi: () => ({ app: { openExternal } }) }))

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

const STATUS = {
  enabled: true,
  installed: true,
  mode: 'managed',
  running: true,
  attachConfirmed: true,
  canStart: true,
}
const PAGE = 'https://example.com/a'
const tab = (id: string, title: string, url: string, active = false) => ({
  tabId: id,
  title,
  url,
  active,
})
const SNAPSHOT = {
  running: true,
  tabs: [tab('t1', 'Example', PAGE, true)],
  truncated: false,
  activeTabId: 't1',
  url: PAGE,
  title: 'Example',
  image: { mime: 'image/png', data: 'AAAA' },
}

function refusal(code: string, message = code) {
  return Object.assign(new Error(message), { code: 'INVALID_REQUEST', details: { code } })
}

/** A reply that waits until the test lets it go. */
function held<T>() {
  let release!: (value: T) => void
  let fail!: (error: unknown) => void
  const promise = new Promise<T>((resolve, reject) => {
    release = resolve
    fail = reject
  })
  return { promise, release, fail }
}

function mount(props: Partial<BrowserViewProps> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const all: BrowserViewProps = { sessionKey: 'agent:main:s1', active: true, ...props }
  const view = render(
    <QueryClientProvider client={client}>
      <BrowserView {...all} />
    </QueryClientProvider>,
  )
  return {
    ...view,
    rerender: (next: Partial<BrowserViewProps>) =>
      view.rerender(
        <QueryClientProvider client={client}>
          <BrowserView {...all} {...next} />
        </QueryClientProvider>,
      ),
  }
}

const calls = (method: string) => rpc.call.mock.calls.filter(([m]) => m === method)
const browserCalls = () => rpc.call.mock.calls.filter(([m]) => m.startsWith('browser.'))
const footer = () => document.querySelector('.bv-foot') as HTMLElement
const settle = () => act(async () => new Promise((resolve) => setTimeout(resolve, 20)))
const picture = () => screen.findByRole('img', { name: 'The agent’s browser showing Example' })

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: state })
  document.dispatchEvent(new Event('visibilitychange'))
}

beforeEach(() => {
  rpc.call.mockClear()
  rpc.methods = null
  rpc.state = 'connected'
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' } })
  replies.clear()
  replies.set('browser.status', () => STATUS)
  replies.set('browser.snapshot', () => SNAPSHOT)
  replies.set('browser.navigate', () => ({ ok: true }))
  replies.set('browser.history', () => ({ ok: true }))
  replies.set('browser.tabs.select', () => ({ ok: true }))
  openExternal.mockClear()
  toast.success.mockReset()
  toast.error.mockReset()
  useUi.setState({ settingsOpen: false, settingsSection: 'overview' })
})
afterEach(() => {
  setVisibility('visible')
  useUi.setState({ settingsOpen: false })
})

describe('BrowserView before a browser runs', () => {
  it('asks for a conversation and makes no request when no session is bound', async () => {
    const { container } = mount({ sessionKey: null })
    expect(screen.getByText('Open a conversation to see its browser')).toBeInTheDocument()
    expect(container.firstElementChild).toHaveClass('bv')
    expect(container.children).toHaveLength(1)
    await settle()
    expect(rpc.call).not.toHaveBeenCalled()
  })

  it('says the engine is too old and makes no request when the advertised list lacks the browser', async () => {
    rpc.methods = ['workspace.files.list', 'workspace.files.read', 'browser.status']
    mount()
    expect(screen.getByText('Update the engine to watch the browser')).toBeInTheDocument()
    await settle()
    expect(rpc.call).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Open Settings' }))
    expect(useUi.getState()).toMatchObject({ settingsOpen: true, settingsSection: 'about' })
  })

  it('says the engine is too old when an unlisted gateway does not know the method', async () => {
    replies.delete('browser.status')
    mount()
    expect(await screen.findByText('Update the engine to watch the browser')).toBeInTheDocument()
    expect(calls('browser.snapshot')).toHaveLength(0)
  })

  it('says it is checking while the first status read is in flight', async () => {
    replies.set('browser.status', () => held().promise)
    mount()
    expect(await screen.findByRole('status')).toHaveTextContent('Checking the browser')
  })

  it('shows a failed status read with its message, and Try again reads it again', async () => {
    let fail = true
    replies.set('browser.status', () => {
      if (fail) throw new Error('browser.status timed out after 15000 ms')
      return { ...STATUS, running: false }
    })
    mount()
    expect(await screen.findByText('Could not reach the browser')).toBeInTheDocument()
    expect(screen.getByText('browser.status timed out after 15000 ms')).toHaveClass(
      'wsp-state__detail',
    )
    expect(document.querySelector('.wsp-state')).toHaveAttribute('role', 'alert')
    fail = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No browser running')).toBeInTheDocument()
    expect(calls('browser.status')).toHaveLength(2)
  })

  it('says the browser is turned off, with the key as code and Advanced settings', async () => {
    replies.set('browser.status', () => ({ ...STATUS, enabled: false }))
    mount()
    expect(await screen.findByText('The browser is turned off')).toBeInTheDocument()
    const code = screen.getByText('browser.enabled = true')
    expect(code.tagName).toBe('CODE')
    expect(code.closest('.wsp-state__body')?.innerHTML).not.toContain('&lt;code')
    await userEvent.click(screen.getByRole('button', { name: 'Open Settings' }))
    expect(useUi.getState()).toMatchObject({ settingsOpen: true, settingsSection: 'advanced' })
  })

  it('shows the install command, and the copy action copies exactly that command', async () => {
    const user = userEvent.setup()
    replies.set('browser.status', () => ({
      ...STATUS,
      installed: false,
      running: false,
      installHint: 'Install with: npm install -g agent-browser && agent-browser install',
    }))
    mount()
    expect(await screen.findByText('The browser engine is not installed')).toBeInTheDocument()
    expect(document.querySelector('.wsp-state')).toHaveAttribute('data-tone', 'warn')
    await user.click(screen.getByRole('button', { name: 'Copy command' }))
    expect(await navigator.clipboard.readText()).toBe(
      'npm install -g agent-browser && agent-browser install',
    )
    expect(toast.success).toHaveBeenCalledWith('Command copied')
  })

  it('asks for consent in attach mode, with Advanced settings', async () => {
    replies.set('browser.status', () => ({ ...STATUS, mode: 'attach', attachConfirmed: false }))
    mount()
    expect(await screen.findByText('Attach mode needs your consent')).toBeInTheDocument()
    expect(screen.getByText('browser.attach_confirmed = true').tagName).toBe('CODE')
    // It names what the engine attaches to.
    expect(
      screen.getByText(
        /Attach mode lets the agent drive your own Chrome, signed-in sites included/,
      ),
    ).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Open Settings' }))
    expect(useUi.getState().settingsSection).toBe('advanced')
  })

  it('offers no Start when the gateway cannot start one', async () => {
    replies.set('browser.status', () => ({ ...STATUS, running: false, canStart: false }))
    mount()
    expect(await screen.findByText('No browser running')).toBeInTheDocument()
    expect(
      screen.getByText('The agent starts this conversation’s browser when it opens a page.'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('starts the browser and shows the blank page once it runs', async () => {
    replies.set('browser.status', () => ({ ...STATUS, running: false }))
    const start = held<unknown>()
    replies.set('browser.start', () => start.promise)
    replies.set('browser.snapshot', () => ({ ...SNAPSHOT, url: 'about:blank', image: null }))
    mount()
    await userEvent.click(await screen.findByRole('button', { name: 'Start browser' }))
    expect(calls('browser.start')).toEqual([['browser.start', { sessionKey: 'agent:main:s1' }]])
    const starting = screen.getByRole('button', { name: 'Starting…' })
    expect(starting).toHaveAttribute('aria-disabled', 'true')
    await userEvent.click(starting)
    expect(calls('browser.start')).toHaveLength(1)
    start.release(STATUS)
    expect(await screen.findByText('Blank page')).toBeInTheDocument()
  })

  it('keeps focus in the tab when Start, pressed with Enter, is replaced by the page', async () => {
    replies.set('browser.status', () => ({ ...STATUS, running: false }))
    const start = held<unknown>()
    replies.set('browser.start', () => start.promise)
    replies.set('browser.snapshot', () => ({ ...SNAPSHOT, url: 'about:blank', image: null }))
    mount()
    const button = await screen.findByRole('button', { name: 'Start browser' })
    act(() => button.focus())
    await userEvent.keyboard('{Enter}')
    // Busy, still holding focus.
    expect(screen.getByRole('button', { name: 'Starting…' })).toHaveFocus()
    start.release(STATUS)
    expect(await screen.findByText('Blank page')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Address' })).toHaveFocus()
  })

  it('shows a failed Start in place and lets it be tried again', async () => {
    replies.set('browser.status', () => ({ ...STATUS, running: false }))
    replies.set('browser.start', () => {
      throw new Error('Chrome exited before it was ready (code 1)')
    })
    mount()
    await userEvent.click(await screen.findByRole('button', { name: 'Start browser' }))
    const error = await screen.findByText(
      'Could not start the browser: Chrome exited before it was ready (code 1)',
    )
    expect(error).toHaveAttribute('role', 'alert')
    expect(screen.getByRole('button', { name: 'Start browser' })).toBeEnabled()
  })
})

describe('BrowserView with a running browser', () => {
  it('shows the picture, its caption, the time it arrived and the page size control', async () => {
    const { container } = mount()
    const img = await picture()
    expect(img).toHaveAttribute('src', 'data:image/png;base64,AAAA')
    expect(img).toHaveAttribute('draggable', 'false')
    expect(container.querySelector('.bv-caption__title')).toHaveTextContent('Example')
    const live = within(footer()).getByRole('status')
    expect(live).toHaveTextContent('Live')
    expect(footer().querySelector('.bv-live')).toHaveAttribute('data-state', 'live')
    expect(footer().querySelector('.bv-live__time')?.textContent).toMatch(/^\d\d:\d\d:\d\d$/)
    expect(screen.getByText('View only')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Address' })).toHaveValue(PAGE)
    // One tab: no strip.
    expect(screen.queryByRole('tablist')).toBeNull()

    const stage = container.querySelector('.bv-stage') as HTMLElement
    expect(stage).toHaveAttribute('data-zoom', 'fit')
    expect(stage).not.toHaveAttribute('tabindex')
    await userEvent.click(screen.getByRole('radio', { name: '100%' }))
    expect(stage).toHaveAttribute('data-zoom', 'actual')
    expect(stage).toHaveAttribute('tabindex', '0')
    expect(stage).toHaveAccessibleName('Picture of the page')
  })

  it('times the picture by the latest read, also when the page has not changed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.setSystemTime(new Date(2026, 10, 29, 10, 0, 0))
    mount()
    await picture()
    const time = () => footer().querySelector('.bv-live__time')?.textContent
    expect(time()).toBe('10:00:00')
    // A static page: the next reads return the same bytes.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4_000)
    })
    await waitFor(() => expect(time()).not.toBe('10:00:00'))
    expect(time()).toMatch(/^10:00:0[4-5]$/)
    vi.useRealTimers()
  })

  it('captions the picture with its own size', async () => {
    const width = vi.spyOn(HTMLImageElement.prototype, 'naturalWidth', 'get').mockReturnValue(1280)
    const height = vi.spyOn(HTMLImageElement.prototype, 'naturalHeight', 'get').mockReturnValue(800)
    try {
      mount()
      await picture()
      expect(screen.getByText('1280 × 800')).toHaveClass('bv-caption__size')
    } finally {
      width.mockRestore()
      height.mockRestore()
    }
  })

  it('shows the blank page with no picture controls and nothing to open outside', async () => {
    replies.set('browser.snapshot', () => ({ ...SNAPSHOT, url: 'about:blank', image: null }))
    mount()
    expect(await screen.findByText('Blank page')).toBeInTheDocument()
    expect(within(footer()).getByRole('status')).toHaveTextContent('Live')
    expect(footer().querySelector('.bv-live__time')).toBeNull()
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(screen.getByRole('button', { name: 'Open in your browser' })).toBeDisabled()
  })

  it('says a withheld page is not shown and keeps its address in the field', async () => {
    replies.set('browser.snapshot', () => ({
      ...SNAPSHOT,
      url: 'http://192.168.1.20:8123/',
      image: null,
      withheld: 'private',
    }))
    mount()
    expect(await screen.findByText('Page not shown')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Address' })).toHaveValue(
      'http://192.168.1.20:8123/',
    )
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('shows a failed first picture with its message, and Try again asks again', async () => {
    let fail = true
    replies.set('browser.snapshot', () => {
      if (fail) throw new Error('screenshot failed (target closed)')
      return SNAPSHOT
    })
    mount()
    expect(await screen.findByText('Could not load the picture')).toBeInTheDocument()
    expect(screen.getByText('screenshot failed (target closed)')).toBeInTheDocument()
    expect(within(footer()).getByRole('status')).toHaveTextContent('Not updating')
    fail = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await picture()
  })

  it('holds a placeholder while the first picture is on its way', async () => {
    replies.set('browser.snapshot', () => held().promise)
    const { container } = mount()
    expect(await screen.findByText('Waiting for the first picture')).toBeInTheDocument()
    expect(container.querySelector('.bv-shot')).toHaveAttribute('data-pending', 'true')
    expect(container.querySelector('.bv-stage')).toHaveAttribute('aria-busy', 'true')
    expect(within(footer()).getByRole('status')).toHaveTextContent('Live')
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })

  it('keeps the picture and says so when a refresh fails, until a read lands', async () => {
    mount()
    await picture()
    let fail = true
    replies.set('browser.snapshot', () => {
      if (fail) throw new Error('timed out')
      return SNAPSHOT
    })
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    const banner = await screen.findByText('Could not refresh the page.')
    const time = footer().querySelector('.bv-live__time')?.textContent
    expect(banner.closest('.wsp-banner')).toHaveTextContent(`Showing the picture from ${time}.`)
    expect(banner.closest('.wsp-banner')).toHaveAttribute('data-tone', 'warn')
    expect(within(footer()).getByRole('status')).toHaveTextContent('Not updating')
    expect(screen.getByRole('img')).toBeInTheDocument()
    // No dismiss on this one: it goes when a read lands.
    expect(screen.queryByRole('button', { name: 'Dismiss' })).toBeNull()
    fail = false
    await userEvent.click(within(banner.closest('.wsp-banner')!).getByText('Try again'))
    await waitFor(() => expect(screen.queryByText('Could not refresh the page.')).toBeNull())
    expect(within(footer()).getByRole('status')).toHaveTextContent('Live')
  })

  it('returns to "no browser running" when a snapshot says the browser closed', async () => {
    let closed = false
    replies.set('browser.status', () => ({ ...STATUS, running: !closed }))
    replies.set('browser.snapshot', () => (closed ? { running: false } : SNAPSHOT))
    mount()
    await picture()
    closed = true
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(await screen.findByText('No browser running')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('never shows one session’s page under another', async () => {
    replies.set('browser.status', ({ sessionKey }) =>
      sessionKey === 'agent:main:a' ? STATUS : { ...STATUS, running: false },
    )
    const { rerender } = mount({ sessionKey: 'agent:main:a' })
    await picture()
    rerender({ sessionKey: 'agent:main:b' })
    expect(screen.queryByRole('img')).toBeNull()
    expect(await screen.findByText('No browser running')).toBeInTheDocument()
  })
})

describe('BrowserView connection', () => {
  it('shows the offline state instead of a picture marked live once the connection is gone', async () => {
    mount()
    await picture()
    expect(within(footer()).getByText('Live')).toBeInTheDocument()
    vi.useFakeTimers()
    act(() => rpc.setState('disconnected'))
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS - 500)
    })
    expect(screen.getByRole('img')).toBeInTheDocument()
    act(() => {
      vi.advanceTimersByTime(500)
    })
    expect(screen.getByText('Not connected to the gateway')).toBeInTheDocument()
    expect(screen.queryByText('Live')).toBeNull()
    expect(screen.queryByRole('img')).toBeNull()
    vi.useRealTimers()
    act(() => rpc.setState('connected'))
    await picture()
    expect(within(footer()).getByText('Live')).toBeInTheDocument()
  })

  it('shows the offline state while the gateway the app runs is off', async () => {
    useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'stopped' } })
    mount()
    expect(screen.getByText('Gateway off')).toBeInTheDocument()
    await settle()
    expect(rpc.call).not.toHaveBeenCalled()
  })
})

describe('BrowserView when the browser goes away under a page', () => {
  it('leaves the page for the state the status reports once a picture fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    mount()
    await picture()
    replies.set('browser.status', () => ({ ...STATUS, enabled: false, running: false }))
    replies.set('browser.snapshot', () => {
      throw Object.assign(new Error('browser unavailable'), { code: 'UNAVAILABLE' })
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000)
    })
    expect(await screen.findByText('The browser is turned off')).toBeInTheDocument()
    expect(screen.queryByRole('img')).toBeNull()
    vi.useRealTimers()
  })
})

describe('BrowserView when the engine stops answering under a page', () => {
  it('keeps the picture, not updating, when the status re-read fails too', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    mount()
    await picture()
    let hung = true
    replies.set('browser.status', () => {
      if (hung) throw new Error('timed out after 45 s')
      return STATUS
    })
    replies.set('browser.snapshot', () => {
      if (hung) throw new Error('timed out after 45 s')
      return SNAPSHOT
    })
    const statusReads = calls('browser.status').length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(calls('browser.status').length).toBeGreaterThan(statusReads)
    expect(screen.queryByText('Could not reach the browser')).toBeNull()
    expect(screen.getByRole('img')).toBeInTheDocument()
    expect(within(footer()).getByRole('status')).toHaveTextContent('Not updating')
    hung = false
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    await waitFor(() => expect(within(footer()).getByRole('status')).toHaveTextContent('Live'))
    vi.useRealTimers()
  })
})

describe('BrowserView watch rule', () => {
  it('makes no request while the tab is not active, and starts when it is', async () => {
    const { rerender } = mount({ active: false })
    await settle()
    expect(browserCalls()).toHaveLength(0)
    rerender({ active: true })
    await picture()
    expect(calls('browser.status')).toHaveLength(1)
    expect(calls('browser.snapshot').length).toBeGreaterThan(0)
  })

  it('says it is paused once not watched, and asks for nothing meanwhile', async () => {
    const { rerender } = mount()
    await picture()
    rerender({ active: false })
    const live = within(footer()).getByRole('status')
    expect(live).toHaveTextContent('Paused')
    expect(footer().querySelector('.bv-live')).toHaveAttribute(
      'title',
      'Paused while this tab or the window is hidden',
    )
    const before = browserCalls().length
    await settle()
    expect(browserCalls()).toHaveLength(before)
  })

  it('pauses while the window is hidden', async () => {
    mount()
    await picture()
    act(() => setVisibility('hidden'))
    expect(within(footer()).getByRole('status')).toHaveTextContent('Paused')
    const before = browserCalls().length
    await settle()
    expect(browserCalls()).toHaveLength(before)
  })
})

describe('BrowserView navigation', () => {
  it('sends a bare host as https, then asks for a new picture, keeping focus in the field', async () => {
    mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    const snapshots = calls('browser.snapshot').length
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    expect(calls('browser.navigate')).toEqual([
      ['browser.navigate', { sessionKey: 'agent:main:s1', url: 'https://example.org/' }],
    ])
    await waitFor(() => expect(calls('browser.snapshot').length).toBeGreaterThan(snapshots))
    expect(field).toHaveFocus()
    expect(field).toHaveValue(PAGE)
  })

  it('refuses another scheme inline and makes no call, until the user types again', async () => {
    mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'file:///etc/hosts{Enter}')
    const error = screen.getByRole('alert')
    expect(error).toHaveTextContent('That is not a web address. Try example.com.')
    expect(field).toHaveAttribute('aria-invalid', 'true')
    expect(field).toHaveAttribute('data-invalid', 'true')
    expect(field).toHaveAttribute('aria-describedby', error.id)
    expect(calls('browser.navigate')).toHaveLength(0)
    await userEvent.type(field, 'x')
    expect(screen.queryByText('That is not a web address. Try example.com.')).toBeNull()
  })

  it('reverts the draft on Escape', async () => {
    mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'somewhere.else')
    await userEvent.keyboard('{Escape}')
    expect(field).toHaveValue(PAGE)
  })

  it.each(['back', 'forward', 'reload'] as const)(
    '%s calls browser.history and asks for a new picture',
    async (action) => {
      mount()
      await picture()
      const snapshots = calls('browser.snapshot').length
      const label = action === 'back' ? 'Back' : action === 'forward' ? 'Forward' : 'Reload'
      await userEvent.click(screen.getByRole('button', { name: label }))
      expect(calls('browser.history')).toEqual([
        ['browser.history', { sessionKey: 'agent:main:s1', action }],
      ])
      await waitFor(() => expect(calls('browser.snapshot').length).toBeGreaterThan(snapshots))
    },
  )

  it('turns the controls off while an action is in flight, keeping them focusable', async () => {
    const navigation = held<unknown>()
    replies.set('browser.history', () => navigation.promise)
    const { container } = mount()
    await picture()
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    for (const name of ['Back', 'Forward', 'Reload']) {
      const button = screen.getByRole('button', { name })
      expect(button).toHaveAttribute('aria-disabled', 'true')
      expect(button).not.toBeDisabled()
    }
    const field = screen.getByRole('textbox', { name: 'Address' })
    expect(field).toHaveAttribute('aria-disabled', 'true')
    expect(field).toHaveAttribute('readonly')
    expect(container.querySelector('.bv-address')).toHaveAttribute('data-pending', 'true')
    // A second press while the first is in flight asks for nothing.
    await userEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(calls('browser.history')).toHaveLength(1)
    navigation.release({ ok: true })
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Reload' })).not.toHaveAttribute('aria-disabled'),
    )
  })

  it.each(['Back', 'Forward', 'Reload'])(
    'Enter on %s keeps focus on it while the action is in flight and after',
    async (name) => {
      const navigation = held<unknown>()
      replies.set('browser.history', () => navigation.promise)
      mount()
      await picture()
      const button = screen.getByRole('button', { name })
      act(() => button.focus())
      await userEvent.keyboard('{Enter}')
      expect(calls('browser.history')).toHaveLength(1)
      expect(button).toHaveFocus()
      navigation.release({ ok: true })
      await waitFor(() => expect(button).not.toHaveAttribute('aria-disabled'))
      expect(button).toHaveFocus()
    },
  )

  it('Enter in the address field keeps focus there while the page loads', async () => {
    const navigation = held<unknown>()
    replies.set('browser.navigate', () => navigation.promise)
    mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    expect(field).toHaveFocus()
    expect(field).toHaveAttribute('aria-disabled', 'true')
    // Enter again while it loads sends nothing more.
    await userEvent.keyboard('{Enter}')
    expect(calls('browser.navigate')).toHaveLength(1)
    navigation.release({ ok: true })
    await waitFor(() => expect(field).not.toHaveAttribute('aria-disabled'))
    expect(field).toHaveFocus()
  })

  it('opens an http(s) page in the user’s own browser', async () => {
    mount()
    await picture()
    await userEvent.click(screen.getByRole('button', { name: 'Open in your browser' }))
    expect(openExternal).toHaveBeenCalledWith(PAGE)
  })
})

describe('BrowserView tab strip', () => {
  const three = {
    ...SNAPSHOT,
    tabs: [
      tab('t1', 'Example', PAGE, true),
      tab('t2', 'Fee history', 'https://example.com/b'),
      tab('t3', '', 'https://example.com/c'),
    ],
  }

  it('selects a tab by its id and asks for its picture', async () => {
    replies.set('browser.snapshot', () => three)
    mount()
    await picture()
    const tabs = screen.getAllByRole('tab')
    expect(tabs.map((el) => el.textContent)).toEqual(['Example', 'Fee history', 'Untitled'])
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true')
    const snapshots = calls('browser.snapshot').length
    await userEvent.click(tabs[1]!)
    expect(calls('browser.tabs.select')).toEqual([
      ['browser.tabs.select', { sessionKey: 'agent:main:s1', tabId: 't2' }],
    ])
    await waitFor(() => expect(calls('browser.snapshot').length).toBeGreaterThan(snapshots))
  })

  it('has one tab stop; arrows move focus and Enter selects', async () => {
    replies.set('browser.snapshot', () => three)
    mount()
    await picture()
    const tabs = screen.getAllByRole('tab')
    expect(tabs.map((el) => el.tabIndex)).toEqual([0, -1, -1])
    act(() => tabs[0]!.focus())
    await userEvent.keyboard('{ArrowRight}')
    expect(tabs[1]).toHaveFocus()
    await userEvent.keyboard('{End}')
    expect(tabs[2]).toHaveFocus()
    await userEvent.keyboard('{ArrowRight}')
    expect(tabs[0]).toHaveFocus()
    await userEvent.keyboard('{ArrowLeft}')
    expect(tabs[2]).toHaveFocus()
    expect(calls('browser.tabs.select')).toHaveLength(0)
    await userEvent.keyboard('{Enter}')
    expect(calls('browser.tabs.select')).toEqual([
      ['browser.tabs.select', { sessionKey: 'agent:main:s1', tabId: 't3' }],
    ])
  })

  it('keeps focus on a tab chosen with Enter or Space while its picture is on the way', async () => {
    replies.set('browser.snapshot', () => three)
    const selection = held<unknown>()
    replies.set('browser.tabs.select', () => selection.promise)
    mount()
    await picture()
    const tabs = screen.getAllByRole('tab')
    act(() => tabs[0]!.focus())
    await userEvent.keyboard('{ArrowRight}')
    await userEvent.keyboard(' ')
    expect(calls('browser.tabs.select')).toHaveLength(1)
    expect(tabs[1]).toHaveFocus()
    expect(tabs[1]).toHaveAttribute('aria-disabled', 'true')
    // Busy: another tab is not selected meanwhile.
    await userEvent.keyboard('{ArrowRight}{Enter}')
    expect(calls('browser.tabs.select')).toHaveLength(1)
    expect(tabs[2]).toHaveFocus()
    selection.release({ ok: true })
    await waitFor(() => expect(tabs[2]).not.toHaveAttribute('aria-disabled'))
    expect(tabs[2]).toHaveFocus()
  })

  it('scrolls the strip to the selected tab when the selection or the list changes', async () => {
    const many = (active: number, count = 20) => ({
      ...SNAPSHOT,
      // Tab ids start at t1; index 0 is t1.
      tabs: Array.from({ length: count }, (_, i) =>
        tab(`t${i + 1}`, `Tab ${i}`, `https://example.com/${i}`, i === active),
      ),
      activeTabId: `t${active + 1}`,
    })
    let shown = many(0)
    replies.set('browser.snapshot', () => shown)
    // A 300 px strip of 100 px tabs, placed by how far the strip is scrolled.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const list = this.closest('.bv-tabs__list') as HTMLElement | null
      if (this.classList.contains('bv-tabs__list')) return { left: 0, right: 300 } as DOMRect
      if (!list || !this.classList.contains('bv-tab')) return { left: 0, right: 0 } as DOMRect
      const index = [...list.children].indexOf(this)
      const left = index * 100 - list.scrollLeft
      return { left, right: left + 100 } as DOMRect
    })
    const view = mount()
    await picture()
    const list = document.querySelector('.bv-tabs__list') as HTMLElement
    expect(list.scrollLeft).toBe(0)
    shown = many(12)
    view.rerender({ active: false })
    view.rerender({ active: true })
    await waitFor(() => expect(list.scrollLeft).toBe(1300 - 300 + 18))
    vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockRestore()
  })

  it('keeps the selected tab in view when the strip itself narrows', async () => {
    const resized = new Set<ResizeObserverCallback>()
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(private cb: ResizeObserverCallback) {}
        observe() {
          resized.add(this.cb)
        }
        disconnect() {
          resized.delete(this.cb)
        }
        unobserve() {}
      },
    )
    replies.set('browser.snapshot', () => ({
      ...SNAPSHOT,
      tabs: Array.from({ length: 20 }, (_, i) =>
        tab(`t${i + 1}`, `Tab ${i}`, `https://example.com/${i}`, i === 12),
      ),
      activeTabId: 't13',
    }))
    // 100 px tabs in a strip as wide as a sheet, then as the side panel.
    let width = 1500
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const list = this.closest('.bv-tabs__list') as HTMLElement | null
      if (this.classList.contains('bv-tabs__list')) return { left: 0, right: width } as DOMRect
      if (!list || !this.classList.contains('bv-tab')) return { left: 0, right: 0 } as DOMRect
      const index = [...list.children].indexOf(this)
      const left = index * 100 - list.scrollLeft
      return { left, right: left + 100 } as DOMRect
    })
    mount()
    await picture()
    const list = document.querySelector('.bv-tabs__list') as HTMLElement
    expect(list.scrollLeft).toBe(0)
    // Docked: the same snapshot, a narrower strip.
    width = 300
    act(() => {
      for (const cb of resized) cb([], {} as ResizeObserver)
    })
    expect(list.scrollLeft).toBe(1300 - 300 + 18)
    vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockRestore()
    vi.unstubAllGlobals()
  })

  it('puts the stop and handed focus on the selected tab after the agent changes it', async () => {
    const many = (active: number, count = 6) => ({
      ...SNAPSHOT,
      tabs: Array.from({ length: count }, (_, i) =>
        tab(`t${i + 1}`, `Tab ${i + 1}`, `https://example.com/${i}`, i === active),
      ),
      activeTabId: `t${active + 1}`,
    })
    let shown = many(0)
    replies.set('browser.snapshot', () => shown)
    replies.set('browser.navigate', () => {
      throw refusal('browser.blocked')
    })
    const view = mount()
    await picture()
    const stops = () =>
      screen
        .getAllByRole('tab')
        .filter((el) => el.tabIndex === 0)
        .map((el) => el.textContent)
    // The user picks a middle tab with the arrows and Space.
    act(() => screen.getByRole('tab', { name: 'Tab 1' }).focus())
    await userEvent.keyboard('{ArrowRight}{ArrowRight}')
    shown = many(2)
    await userEvent.keyboard(' ')
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Tab 3' })).toHaveAttribute('aria-selected', 'true'),
    )
    // Focus still in the strip when the agent opens a tab: the focused tab
    // keeps the one stop, nothing moves under the user.
    shown = many(6, 7)
    view.rerender({ active: false })
    view.rerender({ active: true })
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Tab 7' })).toHaveAttribute('aria-selected', 'true'),
    )
    expect(screen.getByRole('tab', { name: 'Tab 3' })).toHaveFocus()
    expect(stops()).toEqual(['Tab 3'])
    // Once focus leaves the strip, its stop is the selected tab.
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.click(field)
    expect(stops()).toEqual(['Tab 7'])
    // A banner dismissed with Enter hands focus to the selected tab.
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    const banner = (await screen.findByRole('alert')).closest('.wsp-banner') as HTMLElement
    act(() => within(banner).getByRole('button', { name: 'Dismiss' }).focus())
    await userEvent.keyboard('{Enter}')
    expect(document.querySelector('.wsp-banner')).toBeNull()
    expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Tab 7' }))
    expect(document.activeElement).toHaveAttribute('aria-selected', 'true')
    expect(stops()).toEqual(['Tab 7'])
  })

  it('scrolls the strip to the selected tab when a dismissed banner hands it focus', async () => {
    replies.set('browser.snapshot', () => ({
      ...SNAPSHOT,
      tabs: Array.from({ length: 20 }, (_, i) =>
        tab(`t${i + 1}`, `Tab ${i}`, `https://example.com/${i}`, i === 12),
      ),
      activeTabId: 't13',
    }))
    replies.set('browser.navigate', () => {
      throw refusal('browser.blocked')
    })
    // 100 px tabs in a 300 px strip.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const list = this.closest('.bv-tabs__list') as HTMLElement | null
      if (this.classList.contains('bv-tabs__list')) return { left: 0, right: 300 } as DOMRect
      if (!list || !this.classList.contains('bv-tab')) return { left: 0, right: 0 } as DOMRect
      const index = [...list.children].indexOf(this)
      const left = index * 100 - list.scrollLeft
      return { left, right: left + 100 } as DOMRect
    })
    mount()
    await picture()
    const list = document.querySelector('.bv-tabs__list') as HTMLElement
    await waitFor(() => expect(list.scrollLeft).toBe(1300 - 300 + 18))
    // The user scrolls the strip back to its start, then an action is refused.
    list.scrollLeft = 0
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    const banner = (await screen.findByRole('alert')).closest('.wsp-banner') as HTMLElement
    act(() => within(banner).getByRole('button', { name: 'Dismiss' }).focus())
    await userEvent.keyboard('{Enter}')
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Tab 12' })),
    )
    // The tab that took focus is in view again.
    expect(list.scrollLeft).toBe(1300 - 300 + 18)
    vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockRestore()
  })

  it('says more tabs are open when the list is cut short', async () => {
    replies.set('browser.snapshot', () => ({ ...three, truncated: true }))
    mount()
    await picture()
    expect(screen.getByText('More tabs open')).toHaveAttribute(
      'title',
      'More tabs are open than are listed here.',
    )
  })
})

describe('BrowserView action banners', () => {
  it.each([
    [
      'blocked',
      refusal('browser.blocked'),
      'warn',
      'That address is blocked by the browser’s rules. The page did not change.',
    ],
    ['not_running', refusal('browser.not_running'), 'danger', 'The browser is no longer running.'],
    [
      'outdated',
      Object.assign(new Error('nope'), { code: 'METHOD_NOT_FOUND' }),
      'warn',
      'This engine is too old for that. Update it in Settings › About.',
    ],
    [
      'disabled',
      refusal('browser.disabled'),
      'warn',
      'The browser was turned off in the gateway configuration.',
    ],
    [
      'failed',
      new Error('navigation timed out after 45 s'),
      'danger',
      'Could not do that: navigation timed out after 45 s',
    ],
  ])('words a %s refusal and can be dismissed', async (_kind, error, tone, sentence) => {
    replies.set('browser.navigate', () => {
      throw error
    })
    mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    const banner = (await screen.findByRole('alert')).closest('.wsp-banner') as HTMLElement
    expect(banner).toHaveAttribute('data-tone', tone)
    expect(banner).toHaveTextContent(sentence)
    // The page stays.
    expect(screen.getByRole('img')).toBeInTheDocument()
    await userEvent.click(within(banner).getByRole('button', { name: 'Dismiss' }))
    expect(document.querySelector('.wsp-banner')).toBeNull()
  })

  it('moves focus to a neighbour inside the tab when a banner is dismissed with Enter', async () => {
    replies.set('browser.navigate', () => {
      throw refusal('browser.blocked')
    })
    const { container } = mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    const banner = (await screen.findByRole('alert')).closest('.wsp-banner') as HTMLElement
    const dismiss = within(banner).getByRole('button', { name: 'Dismiss' })
    act(() => dismiss.focus())
    await userEvent.keyboard('{Enter}')
    expect(document.querySelector('.wsp-banner')).toBeNull()
    expect(container.querySelector('.bv')!.contains(document.activeElement)).toBe(true)
    expect(field).toHaveFocus()
  })
})

describe('BrowserView across a session round trip', () => {
  const OTHER = 'agent:main:s2'

  it('shows an action that fails after the user left the session and came back', async () => {
    const pending = held<unknown>()
    replies.set('browser.navigate', () => pending.promise)
    const view = mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    const busy = () =>
      expect(screen.getByRole('textbox', { name: 'Address' })).toHaveAttribute(
        'aria-disabled',
        'true',
      )
    await waitFor(busy)

    view.rerender({ sessionKey: OTHER })
    await picture()
    view.rerender({ sessionKey: 'agent:main:s1' })
    // Still in flight, and shown as such.
    await waitFor(busy)

    await act(async () => {
      pending.fail(new Error('navigation timed out after 45 s'))
      await Promise.resolve()
    })
    const banner = (await screen.findByRole('alert')).closest('.wsp-banner') as HTMLElement
    expect(banner).toHaveTextContent('Could not do that: navigation timed out after 45 s')
    // Not another session's error.
    view.rerender({ sessionKey: OTHER })
    await picture()
    expect(document.querySelector('.wsp-banner')).toBeNull()
  })

  it('shows a failed Start that failed while the user was in another session', async () => {
    const pending = held<unknown>()
    replies.set('browser.status', () => ({ ...STATUS, running: false }))
    replies.set('browser.start', () => pending.promise)
    const view = mount()
    await userEvent.click(await screen.findByRole('button', { name: 'Start browser' }))
    view.rerender({ sessionKey: OTHER })
    await screen.findByRole('button', { name: 'Start browser' })
    await act(async () => {
      pending.fail(new Error('no display'))
      await Promise.resolve()
    })
    view.rerender({ sessionKey: 'agent:main:s1' })
    expect(await screen.findByText(/no display/)).toBeInTheDocument()
  })

  it('keeps a dismissed banner dismissed after a round trip', async () => {
    replies.set('browser.navigate', () => {
      throw new Error('navigation timed out after 45 s')
    })
    const view = mount()
    await picture()
    const field = screen.getByRole('textbox', { name: 'Address' })
    await userEvent.clear(field)
    await userEvent.type(field, 'example.org{Enter}')
    const banner = (await screen.findByRole('alert')).closest('.wsp-banner') as HTMLElement
    await userEvent.click(within(banner).getByRole('button', { name: 'Dismiss' }))
    expect(document.querySelector('.wsp-banner')).toBeNull()

    view.rerender({ sessionKey: OTHER })
    await picture()
    view.rerender({ sessionKey: 'agent:main:s1' })
    await picture()
    await settle()
    expect(document.querySelector('.wsp-banner')).toBeNull()
  })
})
