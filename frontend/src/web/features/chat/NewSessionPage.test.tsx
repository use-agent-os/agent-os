import '@/test/web'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { clearUnlocks } from './chat-unlock'

beforeEach(resetShellState)

function newRpc(create: (p: Record<string, unknown>) => unknown) {
  return shellRpc()
    .handle('projects.list', { projects: [{ project_id: 'p-trading', name: 'Trading' }] })
    .handle('sessions.create', create)
    .handle('chat.send', { ok: true })
    .handle('chat.history', { messages: [] })
    .handle('sessions.messages.subscribe', { subscribed: true })
    .handle('sessions.messages.unsubscribe', null)
}

describe('New session page', () => {
  it('creates a session in the chosen project, sends the prompt and opens it', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'agent:main:webchat:n1' }))
    const { router } = renderShell('/new', rpc)
    const agent = await within(await screen.findByRole('main')).findByRole('button', {
      name: /^Agent:/,
    })
    await waitFor(() => expect(agent).toBeEnabled())
    await user.click(agent)
    await user.click(await screen.findByRole('menuitemradio', { name: 'main' }))
    const project = within(screen.getByRole('main')).getByRole('button', { name: /^Project:/ })
    await user.click(project)
    const menu = await screen.findByRole('menu')
    // The current choice carries the check; the others are offered unchecked.
    expect(within(menu).getByRole('menuitemradio', { name: 'No project' })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    await user.click(within(menu).getByRole('menuitemradio', { name: 'Trading' }))
    expect(project).toHaveAccessibleName('Project: Trading')
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Plan a BTC DCA')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n1'))
    expect(rpc.callsTo('sessions.create')).toEqual([{ agentId: 'main', projectId: 'p-trading' }])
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
    expect(await screen.findByText('Loading agents and projects…')).toBeInTheDocument()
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

  it('drops a preselected agent or project that no longer exists', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'agent:main:webchat:n2' }))
    renderShell('/new?agent=ghost&project=deleted', rpc)
    const project = await within(await screen.findByRole('main')).findByRole('button', {
      name: /^Project:/,
    })
    await waitFor(() => expect(project).not.toBeDisabled())
    expect(project).toHaveAccessibleName('Project: No project')
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(rpc.callsTo('sessions.create')).toHaveLength(1))
    expect(rpc.callsTo('sessions.create')[0]).toEqual({ agentId: 'main' })
  })

  it('starts a chat in a project under the agent that owns it', async () => {
    const user = userEvent.setup()
    const rpc = newRpc(() => ({ key: 'agent:research:webchat:n3' })).handle('projects.list', {
      projects: [{ project_id: 'p-trading', name: 'Trading', agent_id: 'research' }],
    })
    renderShell('/new?project=p-trading', rpc)
    const agent = await within(await screen.findByRole('main')).findByRole('button', {
      name: /^Agent:/,
    })
    await waitFor(() => expect(agent).toHaveAccessibleName('Agent: research'))
    await user.click(agent)
    expect(await screen.findByRole('menuitemradio', { name: 'research' })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    await user.keyboard('{Escape}')
    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Hi')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() =>
      expect(rpc.callsTo('sessions.create')[0]).toEqual({
        agentId: 'research',
        projectId: 'p-trading',
      }),
    )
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

  it('locks the chat it made ahead when the project changes, and Start makes another', async () => {
    const user = userEvent.setup()
    const rpc = lockingRpc()
    const { router } = renderShell('/new', rpc)
    await user.click(await chip())
    await waitFor(async () => expect(await chip()).toHaveTextContent(/Unlocked/))

    await user.click(within(screen.getByRole('main')).getByRole('button', { name: /^Project:/ }))
    await user.click(await screen.findByRole('menuitemradio', { name: 'Trading' }))
    await waitFor(() => expect(rpc.callsTo('chat.lock')).toEqual([{ sessionKey: N1 }]))
    await waitFor(async () => expect(await chip()).toHaveTextContent('LockedUnlock'))

    await user.type(screen.getByRole('textbox', { name: 'First message' }), 'Plan a BTC DCA')
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/main/webchat/n2'))
    expect(rpc.callsTo('sessions.create')).toEqual([
      { agentId: 'main' },
      { agentId: 'main', projectId: 'p-trading' },
    ])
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
