import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { NO_DEVICE_GATE, useDeviceGate } from '@/lib/device-gate'
import { approvalMonitor, type Approval } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { FakeRpc } from '@/test/fake-rpc'
import { renderWeb } from '@/test/render-web'
import { ApprovalCard } from '@/web/shell/ApprovalTray'
import { useUnlockStore } from './chat-unlock'
import { UnlockChip } from './composer/UnlockChip'

const KEY = 'agent:main:web:chat-1'
const NOW = Date.UTC(2026, 11, 6, 12, 0, 0)
const MIN = 60_000

function status(over: Record<string, unknown> = {}) {
  return {
    sessionKey: KEY,
    applies: true,
    unlocked: false,
    mode: 'auto',
    idleExpiresAt: null,
    expiresAt: null,
    idleMinutes: 15,
    maxHours: 8,
    available: true,
    ...over,
  }
}

function unlocked(idleIn: number, over: Record<string, unknown> = {}) {
  return status({
    unlocked: true,
    idleExpiresAt: NOW + idleIn * MIN,
    expiresAt: NOW + 8 * 60 * MIN,
    ...over,
  })
}

function gatewayWith(answer: unknown = status()) {
  const rpc = new FakeRpc()
  rpc.handle('chat.unlock.status', answer)
  return rpc
}

function notFound() {
  return () => {
    throw Object.assign(new Error('unknown method: chat.unlock.status'), {
      code: 'METHOD_NOT_FOUND',
    })
  }
}

/** Settles what the reads started: `waitFor` cannot poll while intervals are faked. */
async function settle() {
  for (let i = 0; i < 5; i++) await act(async () => {})
}

/** The chip under a composer whose turn can be started and ended. */
function Turns() {
  const [running, setRunning] = useState(false)
  return (
    <>
      <button type="button" onClick={() => setRunning(!running)}>
        turn
      </button>
      <UnlockChip sessionKey={KEY} running={running} />
    </>
  )
}

const browser = () => useDeviceGate.setState({ required: true, via: 'device_session' })

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
  vi.setSystemTime(NOW)
  useUnlockStore.setState({ statuses: {}, unsupported: false })
  useConnection.getState().setState('connected')
})

afterEach(() => {
  approvalMonitor.stop()
  useDeviceGate.setState({ ...NO_DEVICE_GATE })
  vi.useRealTimers()
})

describe('the lock chip', () => {
  it('is not shown, and nothing is asked, off a browser passkey session', async () => {
    for (const via of [null, 'device'] as const) {
      useDeviceGate.setState({ required: via !== null, via })
      const rpc = gatewayWith()
      const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
      await act(async () => {})
      expect(view.container.querySelector('[data-chat-unlock]')).toBeNull()
      expect(rpc.callsTo('chat.unlock.status')).toEqual([])
      view.unmount()
    }
  })

  it('reads a locked chat when it opens, and unlocks it with a signed request', async () => {
    browser()
    const rpc = gatewayWith()
    rpc.handle('chat.unlock', () => ({
      sessionKey: KEY,
      applies: true,
      unlocked: true,
      mode: 'auto',
      idleExpiresAt: NOW + 15 * MIN,
      expiresAt: NOW + 8 * 60 * MIN,
    }))
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', {
      name: 'This chat is locked: the agent asks before it changes anything. Unlock',
    })
    expect(chip).toHaveTextContent('LockedUnlock')
    expect(rpc.callsTo('chat.unlock.status')).toEqual([{ sessionKey: KEY }])

    rpc.handle('chat.unlock.status', unlocked(15))
    await userEvent.click(chip)
    expect(rpc.signedCalls).toEqual(['chat.unlock'])
    expect(rpc.callsTo('chat.unlock')).toEqual([{ sessionKey: KEY }])
    await waitFor(() => expect(chip).toHaveTextContent('Unlocked · 15 min'))
    expect(chip).toHaveAccessibleName(
      'This chat is unlocked for 15 more min: the agent works at this gateway’s permission mode (Auto). Lock now',
    )
    expect(screen.getByRole('status')).toHaveTextContent('Chat unlocked.')
  })

  it('counts down, and locks now with an unsigned request', async () => {
    browser()
    const rpc = gatewayWith(unlocked(12))
    rpc.handle('chat.lock', { sessionKey: KEY, applies: true, unlocked: false })
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /unlocked for 12 more min/ })
    expect(chip).toHaveTextContent('Unlocked · 12 min')
    expect(chip).toHaveTextContent('Lock now')
    act(() => vi.advanceTimersByTime(2 * MIN + 1_000))
    expect(chip).toHaveTextContent('Unlocked · 10 min')

    rpc.handle('chat.unlock.status', status())
    await userEvent.click(chip)
    expect(rpc.callsTo('chat.lock')).toEqual([{ sessionKey: KEY }])
    expect(rpc.signedCalls).toEqual([])
    await waitFor(() => expect(chip).toHaveTextContent('LockedUnlock'))
    expect(screen.getByRole('status')).toHaveTextContent('Chat locked')
  })

  it('follows the gateway pushes, and reads again after a turn and on reconnect', async () => {
    browser()
    const rpc = gatewayWith()
    renderWeb(<Turns />, { rpc })
    const chip = await screen.findByRole('button', { name: /locked/ })
    act(() => rpc.emit('chat.unlock.changed', unlocked(15)))
    expect(chip).toHaveTextContent('Unlocked · 15 min')
    // Another chat's change is kept for that chat only.
    act(() => rpc.emit('chat.unlock.changed', status({ sessionKey: 'agent:main:web:other' })))
    expect(chip).toHaveTextContent('Unlocked · 15 min')

    // A turn starts and ends: the gateway moved the idle end each time.
    await userEvent.click(screen.getByRole('button', { name: 'turn' }))
    await settle()
    await userEvent.click(screen.getByRole('button', { name: 'turn' }))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(3)
    act(() => rpc.setState('connected'))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(4)
  })

  it('reads as locked once its time is up, and asks the gateway again', async () => {
    browser()
    const rpc = gatewayWith(unlocked(1))
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /unlocked for 1 more min/ })
    rpc.handle('chat.unlock.status', status())
    act(() => vi.advanceTimersByTime(MIN + 10_000))
    expect(chip).toHaveTextContent('LockedUnlock')
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(2)
  })

  it('is not shown on an older gateway, nor where the gateway allows no unlock', async () => {
    browser()
    const cases: FakeRpc[] = [
      gatewayWith(notFound()),
      gatewayWith(status({ applies: false })),
      gatewayWith(status({ available: false, idleMinutes: 0 })),
    ]
    const listed = gatewayWith()
    listed.methods = ['chat.history', 'sessions.send']
    cases.push(listed)
    for (const rpc of cases) {
      useUnlockStore.setState({ statuses: {}, unsupported: false })
      const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
      await act(async () => {})
      expect(view.container.querySelector('[data-chat-unlock]')).toBeNull()
      view.unmount()
    }
    // A gateway whose method list leaves it out is not asked at all.
    expect(listed.callsTo('chat.unlock.status')).toEqual([])
  })
})

describe('the approval card', () => {
  const ITEM: Approval = {
    id: 'ap_1',
    namespace: 'exec',
    toolName: 'exec_command',
    command: 'npm test',
    sessionKey: KEY,
  }

  function cardRpc(answer: unknown) {
    const rpc = gatewayWith(answer)
    rpc.handle('approval.list', { pending: [ITEM], mode: 'prompt' })
    rpc.handle('exec.approval.resolve', {})
    approvalMonitor.start(rpc.asClient())
    return rpc
  }

  it('offers Allow once and Allow and unlock; the second goes out signed with `unlock`', async () => {
    browser()
    const rpc = cardRpc(status())
    renderWeb(<ApprovalCard item={ITEM} />, { rpc })
    const both = await screen.findByRole('button', { name: 'Allow and unlock this chat' })
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument()

    await userEvent.click(both)
    await settle()
    expect(rpc.signedCalls).toEqual(['exec.approval.resolve'])
    expect(rpc.callsTo('exec.approval.resolve')).toEqual([
      { id: 'ap_1', approved: true, allowAlways: false, rememberIntent: false, unlock: true },
    ])
  })

  it('offers only Allow once on an older gateway, off a browser session, or once unlocked', async () => {
    const cases: [() => void, unknown][] = [
      [browser, notFound()],
      [browser, unlocked(10)],
      [() => useDeviceGate.setState({ required: true, via: 'device' }), status()],
    ]
    for (const [connect, answer] of cases) {
      connect()
      useUnlockStore.setState({ statuses: {}, unsupported: false })
      const rpc = cardRpc(answer)
      const view = renderWeb(<ApprovalCard item={ITEM} />, { rpc })
      await act(async () => {})
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Allow and unlock this chat' })).toBeNull()
      view.unmount()
      approvalMonitor.stop()
    }
  })
})
