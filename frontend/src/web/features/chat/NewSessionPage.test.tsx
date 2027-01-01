import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode } from 'react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { RpcError } from '@/lib/ws-rpc'
import { renderWeb } from '@/test/render-web'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { SESSIONS_QUERY_KEY, type SessionsListData } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { CREATED } from '@/web/shell/use-destination'
import { clearUnlocks } from './chat-unlock'
import { NewSessionPage } from './NewSessionPage'

beforeEach(resetShellState)

function newRpc(create: (p: Record<string, unknown>) => unknown) {
  return shellRpc()
    .handle('sessions.create', create)
    .handle('chat.send', { ok: true })
    .handle('chat.history', { messages: [] })
    .handle('sessions.messages.subscribe', { subscribed: true })
    .handle('sessions.messages.unsubscribe', null)
}

/** Click the session's row in the list, as a user opening it does. */
async function openRow(user: ReturnType<typeof userEvent.setup>, key: string) {
  const row = await waitFor(() => {
    const link = document.querySelector<HTMLAnchorElement>(`a[href$="${sessionKeyToPath(key)}"]`)
    expect(link).not.toBeNull()
    return link!
  })
  await user.click(row)
}

describe('New session page', () => {
  it('creates a session, sends the prompt and opens it', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'agent:main:webchat:n1' }))
    const { router } = renderShell('/new?project=legacy', rpc)
    const agent = await within(await screen.findByRole('main')).findByRole('button', {
      name: /^Agent:/,
    })
    await waitFor(() => expect(agent).toBeEnabled())
    expect(screen.queryByRole('button', { name: /^Project:/ })).toBeNull()
    expect(rpc.callsTo('projects.list')).toEqual([])
    await user.click(agent)
    await user.click(await screen.findByRole('option', { name: /^main/ }))
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Plan a BTC DCA')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    // The chat goes on from here instead of coming in as another page.
    expect(router.state.location.state).toEqual(CREATED)
    expect(rpc.callsTo('sessions.create')).toEqual([{ agentId: 'main' }])
    expect(rpc.callsTo('chat.send')[0]).toMatchObject({
      sessionKey: 'agent:main:webchat:n1',
      message: 'Plan a BTC DCA',
    })
  })

  it('shows the bare AgentOS mark, not the avatar tile, on the agent chip', async () => {
    renderShell(
      '/new',
      newRpc(() => ({ key: 'k' })),
    )
    const agent = await within(await screen.findByRole('main')).findByRole('button', {
      name: /^Agent:/,
    })
    await waitFor(() => expect(agent).toBeEnabled())
    expect(agent.querySelector('[data-slot="agent-mark"]')).not.toBeNull()
    expect(agent.querySelector('[data-slot="agent-avatar"]')).toBeNull()
  })

  it('keeps Start disabled with its reason while defaults load', async () => {
    const rpc = newRpc(() => ({ key: 'k' })).handle('agents.list', () => new Promise(() => {}))
    renderShell('/new', rpc)
    expect(await screen.findByText('Loading agents…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled()
  })

  it('stays on /new with the prompt and attachments restored when creation fails', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => {
      throw new Error('quota exceeded')
    })
    const { router } = renderShell('/new', rpc)
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() =>
      expect(
        within(screen.getByRole('main')).getByRole('button', { name: /^Agent:/ }),
      ).not.toBeDisabled(),
    )
    await user.type(prompt, 'Hello there')
    const file = new File([new Uint8Array([137, 80, 78, 71])], 'pic.png', { type: 'image/png' })
    fireEvent.paste(prompt, { clipboardData: { files: [file], types: ['Files'] } })
    await screen.findByRole('button', { name: 'Remove pic.png' })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Start' })).not.toBeDisabled())
    await user.click(screen.getByRole('button', { name: 'Start' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't start the session: quota exceeded",
    )
    expect(router.state.location.pathname).toBe('/new')
    expect(screen.getByRole('textbox', { name: 'First message' })).toHaveValue('Hello there')
    expect(screen.getByRole('button', { name: 'Remove pic.png' })).toBeInTheDocument()
  })

  it('sends a retry into the session the failed Start already created', async () => {
    const user = userEvent.setup()
    let attempts = 0
    const rpc = newRpc(() => ({ key: 'agent:main:webchat:n1' })).handle('chat.send', () => {
      if (++attempts === 1) throw new Error('provider down')
      return { ok: true }
    })
    const { router } = renderShell('/new', rpc)
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() =>
      expect(
        within(screen.getByRole('main')).getByRole('button', { name: /^Agent:/ }),
      ).toBeEnabled(),
    )
    await user.type(prompt, 'Hello')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('provider down')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(rpc.callsTo('sessions.create')).toHaveLength(1)
    expect(rpc.callsTo('chat.send').map((p) => p.sessionKey)).toEqual([
      'agent:main:webchat:n1',
      'agent:main:webchat:n1',
    ])
  })

  it('shows a failed agent list with Retry and keeps Start disabled with a reason', async () => {
    const user = userEvent.setup()
    let fail = true
    const rpc = newRpc(() => ({ key: 'k' })).handle('agents.list', () => {
      if (fail) throw new Error('agents unavailable')
      return { agents: [{ id: 'main', name: 'main' }] }
    })
    renderShell('/new', rpc)
    expect(await screen.findByText("Couldn't load the agents")).toBeInTheDocument()
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled()
    expect(screen.getByText('No agent to start the session with')).toBeInTheDocument()
    fail = false
    await user.click(screen.getByRole('button', { name: /Retry/ }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled())
  })

  it('drops a preselected agent that no longer exists', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'agent:main:webchat:n2' }))
    renderShell('/new?agent=ghost', rpc)
    await screen.findByRole('textbox', { name: 'First message' })
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(rpc.callsTo('sessions.create')).toHaveLength(1))
    expect(rpc.callsTo('sessions.create')[0]).toEqual({ agentId: 'main' })
  })

  it('prefills the first message from ?prompt= and drops it from the address', async () => {
    const rpc = newRpc(() => ({ key: 'k' }))
    const { router } = renderShell('/new?prompt=use%20skill%20pdf', rpc)
    expect(await screen.findByRole('textbox', { name: 'First message' })).toHaveValue(
      'use skill pdf',
    )
    await waitFor(() => expect(router.state.location.search).toBe(''))
  })

  it('fills the composer from a starter suggestion without sending', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'k' }))
    renderShell('/new', rpc)
    const suggestions = await screen.findByRole('group', { name: 'Suggestions' })
    await user.click(within(suggestions).getByRole('button', { name: 'Search the web' }))
    const prompt = screen.getByRole('textbox', { name: 'First message' })
    expect(prompt).toHaveValue('Search the web for ')
    await waitFor(() => expect(prompt).toHaveFocus())
    expect(rpc.callsTo('chat.send')).toEqual([])
    expect(rpc.callsTo('sessions.create')).toEqual([])
  })

  it('starts on Enter and explains a disabled Start in its description', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'agent:main:webchat:n4' }))
    const { router } = renderShell('/new', rpc)
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() =>
      expect(
        within(screen.getByRole('main')).getByRole('button', { name: /^Agent:/ }),
      ).toBeEnabled(),
    )
    const start = screen.getByRole('button', { name: 'Start' })
    expect(start).toBeDisabled()
    expect(start).toHaveAccessibleDescription('Type a message first')
    await user.type(prompt, 'Hello{Enter}')
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n4'))
    expect(rpc.callsTo('chat.send')[0]).toMatchObject({ message: 'Hello' })
  })
})

describe('New session page: the session a failed Start created', () => {
  const N1 = 'agent:main:webchat:n1'
  const N2 = 'agent:research:webchat:n2'

  /** A gateway that lists what it created, and refuses the first `refused` sends. */
  function leavingRpc(refused = 1, refusal: () => Error = () => new RpcError('provider down')) {
    const stored: { key: string }[] = []
    const keys = [N1, N2]
    let sends = 0
    return shellRpc()
      .handle('sessions.list', () => ({ sessions: structuredClone(stored), total: stored.length }))
      .handle('sessions.create', () => {
        const key = keys.shift()!
        stored.push({ key })
        return { key }
      })
      .handle('sessions.delete', (p: { key: string }) => {
        stored.splice(
          stored.findIndex((s) => s.key === p.key),
          1,
        )
        return { deleted: [p.key], errors: [] }
      })
      .handle('chat.send', () => {
        if (++sends <= refused) throw refusal()
        return { ok: true }
      })
      .handle('chat.history', { messages: [] })
      .handle('sessions.messages.subscribe', { subscribed: true })
      .handle('sessions.messages.unsubscribe', null)
  }

  const agentChip = () => within(screen.getByRole('main')).getByRole('button', { name: /^Agent:/ })
  const cached = (queryClient: { getQueryData(key: unknown): unknown }) =>
    (queryClient.getQueryData(SESSIONS_QUERY_KEY) as SessionsListData).rows.map((r) => r.key)

  async function leaveChat(router: ReturnType<typeof renderShell>['router']) {
    const row = await waitFor(() => {
      const link = document.querySelector(`a[href$="${sessionKeyToPath(N1)}"]`)
      expect(link).toHaveAttribute('aria-current', 'page')
      return link!
    })
    await router.navigate('/home')
    await waitFor(() => expect(row).not.toHaveAttribute('aria-current', 'page'))
  }

  /** Type a message and press Start; resolves once the first send was refused. */
  async function failStart(user: ReturnType<typeof userEvent.setup>) {
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() => expect(agentChip()).toBeEnabled())
    await user.type(prompt, 'Hello')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('provider down')
  }

  it('deletes it when another agent is chosen', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { router, queryClient } = renderShell('/new?agent=main', rpc)
    await failStart(user)
    expect(cached(queryClient)).toEqual([N1])
    expect(rpc.callsTo('sessions.delete')).toEqual([])

    await user.click(agentChip())
    await user.click(await screen.findByRole('option', { name: /^research/ }))
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
    await waitFor(() => expect(cached(queryClient)).toEqual([]))

    // The next Start makes the other agent's session, which is kept.
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/research/webchat/n2'))
    expect(rpc.callsTo('sessions.create')).toEqual([{ agentId: 'main' }, { agentId: 'research' }])
    expect(rpc.callsTo('sessions.delete')).toHaveLength(1)
    expect(cached(queryClient)).toEqual([N2])
  })

  it('takes it out of the cached list without waiting for a refetch', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    // The list a refetch would bring is one that never answers.
    rpc.handle('sessions.list', () => new Promise(() => {}))
    await router.navigate('/home')
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
    await waitFor(() =>
      expect(queryClient.getQueryData(SESSIONS_QUERY_KEY)).toEqual({ rows: [], total: 0 }),
    )
  })

  it('deletes it when the user leaves the page', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    await router.navigate('/home')
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
    await waitFor(() => expect(cached(queryClient)).toEqual([]))
  })

  it('keeps it when the retry goes through', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    await router.navigate('/home')
    await screen.findByRole('heading', { level: 1 })
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it('deletes nothing after a Start that worked', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc(0)
    const { router, queryClient } = renderShell('/new', rpc)
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() => expect(agentChip()).toBeEnabled())
    await user.type(prompt, 'Hello')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    await router.navigate('/new')
    await screen.findByRole('textbox', { name: 'First message' })
    await router.navigate('/home')
    await screen.findByRole('heading', { level: 1 })
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it('keeps it when the send was lost with the connection, not refused', async () => {
    const user = userEvent.setup()
    // No answer from the gateway: the message may have arrived.
    const rpc = leavingRpc(1, () => new Error('Connection closed: provider down'))
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    await router.navigate('/home')
    await screen.findByRole('heading', { level: 1 })
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it('deletes it once a Start that was still sending when the user left is refused', async () => {
    const user = userEvent.setup()
    let refuse!: (e: Error) => void
    const rpc = leavingRpc().handle(
      'chat.send',
      () => new Promise((_, reject) => (refuse = reject)),
    )
    const { router } = renderShell('/new', rpc)
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() => expect(agentChip()).toBeEnabled())
    await user.type(prompt, 'Hello')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1))
    await router.navigate('/home')
    await screen.findByRole('heading', { level: 1 })
    // Still sending: the message may yet be accepted.
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    refuse(new RpcError('provider down'))
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
  })

  it('keeps the session of a Start that was accepted after the user left', async () => {
    const user = userEvent.setup()
    let accept!: (v: unknown) => void
    const rpc = leavingRpc().handle('chat.send', () => new Promise((resolve) => (accept = resolve)))
    const { router } = renderShell('/new', rpc)
    const prompt = await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() => expect(agentChip()).toBeEnabled())
    await user.type(prompt, 'Hello')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1))
    await router.navigate('/home')
    accept({ ok: true })
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(rpc.callsTo('sessions.delete')).toEqual([])
  })

  it('deletes it once, and only on a real leave, under StrictMode', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { unmount } = renderWeb(
      <StrictMode>
        <main>
          <NewSessionPage />
        </main>
      </StrictMode>,
      { rpc },
    )
    await failStart(user)
    expect(rpc.callsTo('sessions.create')).toHaveLength(1)
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    unmount()
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
  })

  it('keeps a session whose history holds a message after all', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc().handle('chat.history', { messages: [{ role: 'user', text: 'Hello' }] })
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    await router.navigate('/home')
    await waitFor(() =>
      expect(rpc.callsTo('chat.history')).toContainEqual(
        expect.objectContaining({ sessionKey: N1, limit: 1 }),
      ),
    )
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it.each([
    ['a turn is running', { in_flight_run: { run_id: 'r1', status: 'running' } }],
    ['a message is queued', { pending_inputs: [{ task_id: 't1', text: 'Hello', attachments: 0 }] }],
  ])('keeps a session with no message yet in which %s', async (_, extra) => {
    const user = userEvent.setup()
    const rpc = leavingRpc().handle('chat.history', { messages: [], ...extra })
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    await router.navigate('/home')
    await waitFor(() =>
      expect(rpc.callsTo('chat.history')).toContainEqual(
        expect.objectContaining({ sessionKey: N1, limit: 1 }),
      ),
    )
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it.each([
    ['pinned', { pinned: true }],
    ['renamed', { display_name: 'Keep this chat' }],
  ])('keeps the empty session the user %s', async (_, change) => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    rpc.handle('sessions.list', { sessions: [{ key: N1, ...change }], total: 1 })
    await queryClient.invalidateQueries({ queryKey: SESSIONS_QUERY_KEY })
    await router.navigate('/home')
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'First message' })).toBeNull())
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it.each(['stay', 'leave'])(
    'keeps a chat opened during its history check (%s)',
    async (action) => {
      const user = userEvent.setup()
      const rpc = leavingRpc()
      const { router, queryClient } = renderShell('/new', rpc)
      await failStart(user)
      let finish!: () => void
      rpc.handle('chat.history', ({ limit }: { limit?: number }) =>
        limit === 1
          ? new Promise((resolve) => {
              finish = () => resolve({ messages: [] })
            })
          : { messages: [] },
      )
      await router.navigate('/home')
      await waitFor(() => expect(finish).toBeDefined())
      await openRow(user, N1)
      await waitFor(() => expect(router.state.location.pathname).toBe(sessionKeyToPath(N1)))
      if (action === 'leave') await leaveChat(router)
      await act(async () => finish())
      expect(rpc.callsTo('sessions.delete')).toEqual([])
      expect(cached(queryClient)).toEqual([N1])
    },
  )

  it('keeps it when the user opens its row after the refused Start', async () => {
    const user = userEvent.setup()
    const rpc = leavingRpc()
    const { router, queryClient } = renderShell('/new', rpc)
    await failStart(user)
    await openRow(user, N1)
    await waitFor(() => expect(router.state.location.pathname).toBe(sessionKeyToPath(N1)))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'First message' })).toBeNull())
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
    // Opened, it is the user's: leaving it later deletes nothing either.
    await router.navigate('/home')
    await screen.findByRole('heading', { level: 1 })
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(cached(queryClient)).toEqual([N1])
  })

  it.each(['stay', 'leave', 'via home'])(
    'keeps an opened chat when Start is refused later (%s)',
    async (action) => {
      const user = userEvent.setup()
      let refuse!: (e: Error) => void
      const rpc = leavingRpc().handle(
        'chat.send',
        () => new Promise((_, reject) => (refuse = reject)),
      )
      const { router, queryClient } = renderShell('/new', rpc)
      const prompt = await screen.findByRole('textbox', { name: 'First message' })
      await waitFor(() => expect(agentChip()).toBeEnabled())
      await user.type(prompt, 'Hello')
      await user.click(screen.getByRole('button', { name: 'Start' }))
      await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1))
      if (action === 'via home') {
        await router.navigate('/home')
        await waitFor(() =>
          expect(screen.queryByRole('textbox', { name: 'First message' })).toBeNull(),
        )
        await router.navigate(sessionKeyToPath(N1))
      } else {
        await openRow(user, N1)
      }
      await waitFor(() => expect(router.state.location.pathname).toBe(sessionKeyToPath(N1)))
      await waitFor(() =>
        expect(screen.queryByRole('textbox', { name: 'First message' })).toBeNull(),
      )
      if (action !== 'stay') await leaveChat(router)
      await act(async () => refuse(new RpcError('provider down')))
      expect(router.state.location.pathname).toBe(
        action === 'stay' ? sessionKeyToPath(N1) : '/home',
      )
      expect(rpc.callsTo('sessions.delete')).toEqual([])
      expect(cached(queryClient)).toEqual([N1])
    },
  )

  it.each([
    ['fails', () => Promise.reject(new Error('gateway busy'))],
    ['is refused', () => ({ deleted: [], errors: [`${N1}: locked`] })],
  ])('says nothing and keeps the row when the delete %s', async (_, answer) => {
    const user = userEvent.setup()
    const rejections: unknown[] = []
    const onRejection = (reason: unknown) => rejections.push(reason)
    process.on('unhandledRejection', onRejection)
    try {
      const rpc = leavingRpc().handle('sessions.delete', answer)
      const { router, queryClient } = renderShell('/new', rpc)
      await failStart(user)
      await router.navigate('/home')
      await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
      await screen.findByRole('heading', { level: 1 })
      await new Promise((resolve) => setTimeout(resolve, 0))
      expect(rejections).toEqual([])
      expect(screen.queryByRole('alert')).toBeNull()
      expect(screen.queryByText(/gateway busy|locked/)).toBeNull()
      expect(cached(queryClient)).toEqual([N1])
    } finally {
      process.off('unhandledRejection', onRejection)
    }
  })
})

describe('New session page model route', () => {
  const N1 = 'agent:main:webchat:n1'

  function routingRpc() {
    return newRpc(() => ({ key: N1 }))
      .handle('router.hold.get', {
        enabled: true,
        provider: 'openrouter',
        hold: null,
        tiers: [{ tier: 'c3', model: 'big/model' }],
      })
      .handle('models.list', [{ id: 'acme/fast', name: 'Acme Fast' }])
      .handle('router.hold.set', {})
      .handle('router.hold.clear', { cleared: true })
  }
  const routeChip = () =>
    within(screen.getByRole('main')).findByRole('button', { name: /^Model route:/ })
  const pick = async (user: ReturnType<typeof userEvent.setup>, name: string) => {
    const chip = await routeChip()
    await waitFor(() => expect(chip).toBeEnabled())
    await user.click(chip)
    await user.click(await screen.findByRole('option', { name }))
  }
  const methods = (rpc: ReturnType<typeof routingRpc>) =>
    rpc.calls.map((c) => c.method).filter((m) => /^(router\.hold\.(set|clear)|chat\.send)$/.test(m))

  it('pins the chosen model on the new session before the first message', async () => {
    const user = userEvent.setup()
    const rpc = routingRpc()
    const { router } = renderShell('/new', rpc)
    await pick(user, 'Acme Fast')
    expect(await routeChip()).toHaveAccessibleName('Model route: Pinned: acme/fast')
    // There is no session to pin yet.
    expect(methods(rpc)).toEqual([])
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(methods(rpc)).toEqual(['router.hold.set', 'chat.send'])
    expect(rpc.callsTo('router.hold.set')).toEqual([{ key: N1, model: 'acme/fast' }])
  })

  it('leaves the route alone when none was chosen', async () => {
    const user = userEvent.setup()
    const rpc = routingRpc()
    const { router } = renderShell('/new', rpc)
    await waitFor(async () => expect(await routeChip()).toBeEnabled())
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(methods(rpc)).toEqual(['chat.send'])
  })

  it('sends nothing when the gateway refuses the route, and keeps the message', async () => {
    const user = userEvent.setup()
    const rpc = routingRpc().handle('router.hold.set', () => {
      throw new Error('unknown tier')
    })
    renderShell('/new', rpc)
    await pick(user, 'c3 · big/model')
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('unknown tier')
    expect(rpc.callsTo('router.hold.set')).toEqual([{ key: N1, tier: 'c3' }])
    expect(rpc.callsTo('chat.send')).toEqual([])
    expect(screen.getByRole('textbox', { name: 'First message' })).toHaveValue('Hi')
  })

  it('takes the pin off again when a retry goes back to the automatic route', async () => {
    const user = userEvent.setup()
    let attempts = 0
    const rpc = routingRpc().handle('chat.send', () => {
      if (++attempts === 1) throw new Error('provider down')
      return { ok: true }
    })
    const { router } = renderShell('/new', rpc)
    await pick(user, 'c3 · big/model')
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('provider down')
    await pick(user, 'Default model')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(methods(rpc)).toEqual(['router.hold.set', 'chat.send', 'router.hold.clear', 'chat.send'])
    expect(rpc.callsTo('router.hold.clear')).toEqual([{ key: N1 }])
  })
})

describe('New session page on a paired browser', () => {
  const N1 = 'agent:main:webchat:n1'
  const N2 = 'agent:main:webchat:n2'

  /** A gateway that unlocks what it is asked to, and says so when read. */
  function lockingRpc() {
    const open = new Set<string>()
    const keys = [N1, N2]
    const statusOf = (sessionKey: string) => ({
      sessionKey,
      applies: true,
      unlocked: open.has(sessionKey),
      mode: 'auto',
      idleExpiresAt: open.has(sessionKey) ? Date.now() + 15 * 60_000 : null,
      expiresAt: open.has(sessionKey) ? Date.now() + 8 * 60 * 60_000 : null,
      idleMinutes: 15,
      maxHours: 8,
      available: true,
      now: Date.now(),
    })
    return newRpc(() => ({ key: keys.shift() }))
      .handle('chat.unlock.status', (p: { sessionKey: string }) => statusOf(p.sessionKey))
      .handle('chat.unlock', (p: { sessionKey: string }) => {
        open.add(p.sessionKey)
        return statusOf(p.sessionKey)
      })
      .handle('chat.lock', (p: { sessionKey: string }) => {
        open.delete(p.sessionKey)
        return statusOf(p.sessionKey)
      })
  }

  const chip = () =>
    within(screen.getByRole('main')).findByRole('button', { name: /^This chat is (un)?locked/ })

  beforeEach(() => {
    clearUnlocks()
    useDeviceGate.setState({ required: true, via: 'device_session' })
  })
  afterEach(() => useDeviceGate.setState({ ...NO_DEVICE_GATE }))

  it('unlocks the chat before its first message, and Start sends into that chat', async () => {
    const user = userEvent.setup()
    const rpc = lockingRpc()
    const { router } = renderShell('/new', rpc)
    const locked = await chip()
    expect(locked).toHaveTextContent('LockedUnlock')
    // Offering Unlock creates nothing yet.
    expect(rpc.callsTo('sessions.create')).toEqual([])

    await user.click(locked)
    await waitFor(async () => expect(await chip()).toHaveTextContent(/Unlocked/))
    expect(rpc.callsTo('sessions.create')).toEqual([{ agentId: 'main' }])
    expect(rpc.signedCalls).toEqual(['chat.unlock'])
    expect(rpc.callsTo('chat.unlock')).toEqual([
      { sessionKey: N1, mode: 'auto', idleMinutes: 15, maxHours: 8 },
    ])

    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Refactor the repo')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(rpc.callsTo('sessions.create')).toHaveLength(1)
    expect(rpc.callsTo('chat.send')[0]).toMatchObject({ sessionKey: N1 })
  })

  it('deletes the chat unlocked ahead when the user leaves without a message', async () => {
    const user = userEvent.setup()
    const rpc = lockingRpc().handle('sessions.delete', (p: { key: string }) => ({
      deleted: [p.key],
      errors: [],
    }))
    const { router } = renderShell('/new', rpc)
    await user.click(await chip())
    await waitFor(async () => expect(await chip()).toHaveTextContent(/Unlocked/))
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    await router.navigate('/home')
    await waitFor(() => expect(rpc.callsTo('sessions.delete')).toEqual([{ key: N1 }]))
  })

  it('keeps the chat unlocked ahead, still unlocked, when the user opens its row', async () => {
    const user = userEvent.setup()
    const listed: { key: string }[] = []
    const rpc = lockingRpc()
      .handle('sessions.list', () => ({ sessions: structuredClone(listed), total: listed.length }))
      .handle('sessions.create', () => {
        listed.push({ key: N1 })
        return { key: N1 }
      })
      .handle('sessions.delete', (p: { key: string }) => ({ deleted: [p.key], errors: [] }))
    const { router } = renderShell('/new', rpc)
    await user.click(await chip())
    await waitFor(async () => expect(await chip()).toHaveTextContent(/Unlocked/))
    await openRow(user, N1)
    await waitFor(() => expect(router.state.location.pathname).toBe(sessionKeyToPath(N1)))
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'First message' })).toBeNull())
    expect(rpc.callsTo('sessions.delete')).toEqual([])
    expect(rpc.callsTo('chat.lock')).toEqual([])
  })

  it('offers no unlock off a browser passkey session', async () => {
    useDeviceGate.setState({ ...NO_DEVICE_GATE })
    const rpc = lockingRpc()
    renderShell('/new', rpc)
    await screen.findByRole('textbox', { name: 'First message' })
    await waitFor(() =>
      expect(
        within(screen.getByRole('main')).getByRole('button', { name: /^Agent:/ }),
      ).toBeEnabled(),
    )
    expect(screen.queryByRole('button', { name: /^This chat is/ })).toBeNull()
    expect(rpc.callsTo('chat.unlock.status')).toEqual([])
  })
})
