import { answersFree } from '@/test/render-web'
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
import { sessionKeyToPath } from '@/web/shell/session-url'
import { clearUnlocks, putStatus, useUnlockStore } from './chat-unlock'
import { UnlockChip } from './composer/UnlockChip'

const KEY = 'agent:main:web:chat-1'
/** The browser's wall clock. */
const NOW = Date.UTC(2026, 11, 6, 12, 0, 0)
/** The gateway's clock: three hours behind the browser's, unless a test says otherwise. */
const GATEWAY = NOW - 3 * 60 * 60_000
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
    now: GATEWAY,
    ...over,
  }
}

/** Unlocked for `idleIn` more minutes on the gateway's clock (`at`). */
function unlocked(idleIn: number, over: Record<string, unknown> = {}, at = GATEWAY) {
  return status({
    unlocked: true,
    idleExpiresAt: at + idleIn * MIN,
    expiresAt: at + 8 * 60 * MIN,
    now: at,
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

const chipOf = (container: HTMLElement) => container.querySelector('[data-chat-unlock]')

/** The chip under a composer whose turn can be started and ended, on a chat that can be switched. */
function Turns() {
  const [running, setRunning] = useState(false)
  const [key, setKey] = useState(KEY)
  return (
    <>
      <button type="button" onClick={() => setRunning(!running)}>
        turn
      </button>
      <button type="button" onClick={() => setKey('agent:main:web:other')}>
        switch
      </button>
      <UnlockChip sessionKey={key} running={running} />
    </>
  )
}

const browser = () => useDeviceGate.setState({ required: true, via: 'device_session' })

let visibility: DocumentVisibilityState = 'visible'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval', 'performance'] })
  vi.setSystemTime(NOW)
  clearUnlocks()
  useConnection.getState().setState('connected')
  visibility = 'visible'
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => visibility,
  })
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
      await settle()
      expect(chipOf(view.container)).toBeNull()
      expect(rpc.callsTo('chat.unlock.status')).toEqual([])
      view.unmount()
    }
  })

  it('reads a locked chat when it opens, and signs the terms it shows to unlock it', async () => {
    browser()
    const rpc = gatewayWith()
    rpc.handle('chat.unlock', () => unlocked(15))
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', {
      name: 'This chat is locked: the agent asks before it changes anything. Unlock',
    })
    expect(chip).toHaveTextContent('LockedUnlock')
    expect(rpc.callsTo('chat.unlock.status')).toEqual([{ sessionKey: KEY }])

    await userEvent.click(chip)
    expect(rpc.signedCalls).toEqual(['chat.unlock'])
    expect(rpc.callsTo('chat.unlock')).toEqual([
      { sessionKey: KEY, mode: 'auto', idleMinutes: 15, maxHours: 8 },
    ])
    await waitFor(() => expect(chip).toHaveTextContent('Unlocked · 15 min'))
    expect(chip).toHaveAccessibleName(
      'This chat is unlocked for 15 more min: the agent works at this gateway’s permission mode (Auto). Lock now',
    )
    expect(screen.getByRole('status')).toHaveTextContent('Chat unlocked.')
  })

  it('shows the new terms again when the gateway says they changed, and never signs them unseen', async () => {
    browser()
    const rpc = gatewayWith()
    let refusals = 0
    rpc.handle('chat.unlock', (params: Record<string, unknown>) => {
      if (params.mode === 'auto') {
        refusals += 1
        rpc.handle('chat.unlock.status', status({ mode: 'bypass', idleMinutes: 5 }))
        throw Object.assign(new Error('terms changed'), { code: 'chat.unlock_terms_changed' })
      }
      return unlocked(5, { mode: 'bypass', idleMinutes: 5 })
    })
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /locked/ })
    await userEvent.click(chip)
    await waitFor(() => expect(chip).toHaveTextContent('Unlocked · 5 min'))
    expect(refusals).toBe(1)
    // Each try went through the signing sheet, the second with the new terms.
    expect(rpc.signedCalls).toEqual(['chat.unlock', 'chat.unlock'])
    expect(rpc.callsTo('chat.unlock')).toEqual([
      { sessionKey: KEY, mode: 'auto', idleMinutes: 15, maxHours: 8 },
      { sessionKey: KEY, mode: 'bypass', idleMinutes: 5, maxHours: 8 },
    ])
  })

  it('tries again only once when the terms changed, and a second refusal is reported', async () => {
    browser()
    let mode = 'auto'
    let refusals = 0
    const rpc = gatewayWith(() => status({ mode }))
    rpc.handle('chat.unlock', () => {
      if (refusals === 2) return unlocked(15)
      refusals += 1
      mode = mode === 'auto' ? 'bypass' : 'auto'
      throw Object.assign(new Error('terms changed'), { code: 'chat.unlock_terms_changed' })
    })
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /locked/ })
    await userEvent.click(chip)
    await settle()
    expect(rpc.signedCalls).toEqual(['chat.unlock', 'chat.unlock'])
    expect(chip).toHaveTextContent('LockedUnlock')
  })

  it('shows the new terms after a refusal even when a read was already on its way', async () => {
    browser()
    const rpc = gatewayWith()
    // A read from before the terms changed is still on its way.
    let answerOld = () => {}
    rpc.handle(
      'chat.unlock.status',
      () => new Promise((resolve) => (answerOld = () => resolve(status()))),
    )
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    await settle()
    answerOld()
    const chip = await screen.findByRole('button', { name: /locked/ })
    rpc.handle(
      'chat.unlock.status',
      () => new Promise((resolve) => (answerOld = () => resolve(status()))),
    )
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    await settle()
    rpc.handle('chat.unlock.status', status({ mode: 'bypass' }))
    rpc.handle('chat.unlock', (params: Record<string, unknown>) => {
      if (params.mode === 'bypass') return unlocked(15, { mode: 'bypass' })
      throw Object.assign(new Error('terms changed'), { code: 'chat.unlock_terms_changed' })
    })
    await userEvent.click(chip)
    await settle()
    answerOld()
    await settle()
    expect(rpc.callsTo('chat.unlock').map((p) => p.mode)).toEqual(['auto', 'bypass'])
    expect(chip).toHaveTextContent('Unlocked · 15 min')
  })

  it('counts the gateway’s time down on the page’s own clock, whatever the browser’s clock says', async () => {
    browser()
    // The gateway's clock is three hours behind the browser's: the unlock's
    // end is long past on the browser's clock, and 12 minutes away on the
    // gateway's.
    const rpc = gatewayWith(unlocked(12))
    rpc.handle('chat.lock', status())
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /unlocked for 12 more min/ })
    expect(chip).toHaveTextContent('Unlocked · 12 min')
    expect(chip).toHaveTextContent('Lock now')
    act(() => vi.advanceTimersByTime(2 * MIN + 1_000))
    expect(chip).toHaveTextContent('Unlocked · 10 min')
    // A wall clock set forward a day changes nothing.
    act(() => vi.setSystemTime(NOW + 24 * 60 * MIN))
    act(() => vi.advanceTimersByTime(10_000))
    expect(chip).toHaveTextContent('Unlocked · 10 min')

    await userEvent.click(chip)
    expect(rpc.callsTo('chat.lock')).toEqual([{ sessionKey: KEY }])
    expect(rpc.signedCalls).toEqual([])
    await waitFor(() => expect(chip).toHaveTextContent('LockedUnlock'))
    expect(screen.getByRole('status')).toHaveTextContent('Chat locked')
  })

  it('reads again when the gateway’s time is up, and shows what that read says', async () => {
    browser()
    // The gateway's clock is ahead of the browser's this time.
    const ahead = NOW + 3 * 60 * MIN
    const rpc = gatewayWith(unlocked(1, {}, ahead))
    const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /unlocked for 1 more min/ })
    // A turn moved the end on: the fresh read says unlocked, so it is.
    rpc.handle('chat.unlock.status', unlocked(15, {}, ahead + MIN))
    act(() => vi.advanceTimersByTime(MIN + 10_000))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(2)
    expect(chip).toHaveTextContent('Unlocked · 15 min')
    expect(chip).toHaveTextContent('Lock now')
    // No turn this time: the fresh read says locked, so it is.
    rpc.handle('chat.unlock.status', status({ now: ahead + 16 * MIN }))
    act(() => vi.advanceTimersByTime(15 * MIN + 10_000))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(3)
    expect(chip).toHaveTextContent('LockedUnlock')
    // Nothing more is asked while nothing changes.
    act(() => vi.advanceTimersByTime(5 * MIN))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(3)
    view.unmount()
  })

  it('shows an unlock without the gateway’s clock as unlocked, with no minutes, until the next read', async () => {
    browser()
    const rpc = gatewayWith(unlocked(1, { now: undefined }))
    rpc.handle('chat.lock', status({ now: undefined }))
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', {
      name: 'This chat is unlocked: the agent works at this gateway’s permission mode (Auto). Lock now',
    })
    expect(chip).toHaveTextContent('UnlockedLock now')
    // Its end, held against the browser's clock, is long past: not counted.
    act(() => vi.advanceTimersByTime(30 * MIN))
    await settle()
    expect(chip).toHaveTextContent('UnlockedLock now')
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(1)
    await userEvent.click(chip)
    await waitFor(() => expect(chip).toHaveTextContent('LockedUnlock'))
  })

  it('never shows as locked a chat a fresh read says is unlocked, even at its very end', async () => {
    browser()
    const rpc = gatewayWith(unlocked(0))
    renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /^This chat is unlocked: .*Lock now$/ })
    act(() => vi.advanceTimersByTime(MIN))
    await settle()
    expect(chip).toHaveTextContent('UnlockedLock now')
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(1)
  })

  it('keeps Lock now for an unlocked chat where the gateway allows no new unlock', async () => {
    browser()
    const rpc = gatewayWith(unlocked(10, { available: false, idleMinutes: 0 }))
    rpc.handle('chat.lock', status({ available: false, idleMinutes: 0 }))
    const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /unlocked for 10 more min.*Lock now$/ })
    expect(chip).toBeEnabled()
    await userEvent.click(chip)
    expect(rpc.callsTo('chat.lock')).toEqual([{ sessionKey: KEY }])
    // Locked, and no unlock to offer: the chip goes.
    await waitFor(() => expect(chipOf(view.container)).toBeNull())
    expect(rpc.signedCalls).toEqual([])
  })

  it('follows the gateway pushes, and reads again after a turn, on reconnect, on return and on a chat switch', async () => {
    browser()
    const rpc = gatewayWith()
    const view = renderWeb(<Turns />, { rpc })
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
    // The tab is hidden, then shown again.
    visibility = 'hidden'
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(4)
    visibility = 'visible'
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(5)
    await userEvent.click(screen.getByRole('button', { name: 'switch' }))
    await settle()
    expect(rpc.callsTo('chat.unlock.status').at(-1)).toEqual({ sessionKey: 'agent:main:web:other' })
    view.unmount()
  })

  it('forgets what it knew when the connection goes, and on sign-out', async () => {
    browser()
    const rpc = gatewayWith(unlocked(15))
    const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    await screen.findByRole('button', { name: /unlocked for 15/ })
    act(() => rpc.setState('disconnected'))
    expect(chipOf(view.container)).toBeNull()
    act(() => rpc.setState('connected'))
    await settle()
    expect(chipOf(view.container)).toHaveTextContent('Unlocked · 15 min')
    act(() => useDeviceGate.setState({ ...NO_DEVICE_GATE }))
    expect(chipOf(view.container)).toBeNull()
    expect(useUnlockStore.getState().statuses).toEqual({})
  })

  it('follows a chat the gateway names in its own form of the key', async () => {
    browser()
    const asked = 'agent:Main:web:chat-1'
    const rpc = gatewayWith(status())
    const view = renderWeb(<UnlockChip sessionKey={asked} running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /locked/ })
    expect(rpc.callsTo('chat.unlock.status')).toEqual([{ sessionKey: asked }])
    act(() => rpc.emit('chat.unlock.changed', unlocked(15)))
    expect(chip).toHaveTextContent('Unlocked · 15 min')
    view.unmount()
  })

  it('shows a chat opened by another form of its key when a push for it came first', async () => {
    browser()
    // A push for the chat, under the gateway's form of its key, landed first.
    putStatus(unlocked(15))
    const rpc = gatewayWith(unlocked(15))
    renderWeb(<UnlockChip sessionKey="agent:Main:web:chat-1" running={false} />, { rpc })
    const chip = await screen.findByRole('button', { name: /unlocked for 15/ })
    expect(chip).toHaveTextContent('Lock now')
  })

  it('drops a read answered before a push that landed while it was on its way', async () => {
    browser()
    const rpc = gatewayWith()
    let answer = () => {}
    rpc.handle(
      'chat.unlock.status',
      () => new Promise((resolve) => (answer = () => resolve(status()))),
    )
    const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
    await settle()
    act(() => rpc.emit('chat.unlock.changed', unlocked(15)))
    expect(chipOf(view.container)).toHaveTextContent('Unlocked · 15 min')
    // The read's older "locked" lands now: it is not kept.
    answer()
    await settle()
    expect(chipOf(view.container)).toHaveTextContent('Unlocked · 15 min')
  })

  describe('is not shown', () => {
    /** Renders the chip on `rpc`, waits for its read to be answered and taken in, and says whether it shows. */
    async function shownWith(rpc: FakeRpc): Promise<boolean> {
      clearUnlocks()
      const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
      await settle()
      expect(rpc.callsTo('chat.unlock.status')).toHaveLength(1)
      const store = useUnlockStore.getState()
      // The answer was taken in: kept for the chat, or the gateway marked as having no unlock.
      expect(store.unsupported || Object.hasOwn(store.statuses, KEY)).toBe(true)
      const shown = chipOf(view.container) !== null
      view.unmount()
      return shown
    }

    it('on an older gateway, off a browser session, or where no unlock can be had', async () => {
      browser()
      // The same steps show it for a chat that can be unlocked.
      expect(await shownWith(gatewayWith(status()))).toBe(true)
      expect(await shownWith(gatewayWith(notFound()))).toBe(false)
      expect(await shownWith(gatewayWith(status({ applies: false })))).toBe(false)
      expect(await shownWith(gatewayWith(unlocked(10, { applies: false })))).toBe(false)
      expect(await shownWith(gatewayWith(status({ available: false, idleMinutes: 0 })))).toBe(false)
      // A mode the sheet has no words for is never offered.
      expect(await shownWith(gatewayWith(status({ mode: 'full' })))).toBe(false)
    })

    it('for a status out of the gateway’s own bounds', async () => {
      browser()
      for (const over of [{ idleMinutes: 1e9 }, { maxHours: 169 }, { idleMinutes: 2.5 }]) {
        clearUnlocks()
        const rpc = gatewayWith(status(over))
        const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc })
        await settle()
        expect(rpc.callsTo('chat.unlock.status')).toHaveLength(1)
        expect(chipOf(view.container)).toBeNull()
        view.unmount()
      }
    })

    it('where the gateway’s method list leaves it out, which is not asked at all', async () => {
      browser()
      const listed = gatewayWith()
      listed.methods = ['chat.history', 'sessions.send']
      const view = renderWeb(<UnlockChip sessionKey={KEY} running={false} />, { rpc: listed })
      await settle()
      expect(useUnlockStore.getState().unsupported).toBe(true)
      expect(chipOf(view.container)).toBeNull()
      expect(listed.callsTo('chat.unlock.status')).toEqual([])
    })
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
  const ON_SCREEN = [sessionKeyToPath(KEY)]

  function cardRpc(answer: unknown, resolved: unknown = { unlock: unlocked(15) }) {
    const rpc = gatewayWith(answer)
    rpc.handle('approval.list', { pending: [ITEM], mode: 'prompt' })
    rpc.handle('exec.approval.resolve', resolved)
    approvalMonitor.start(rpc.asClient())
    return rpc
  }

  it('offers Allow and unlock for the chat on screen; it goes out signed with the unlock terms', async () => {
    browser()
    const rpc = cardRpc(status())
    const view = renderWeb(
      <>
        <UnlockChip sessionKey={KEY} running={false} />
        <ApprovalCard item={ITEM} />
      </>,
      { rpc, initialEntries: ON_SCREEN },
    )
    const both = await screen.findByRole('button', { name: 'Allow and unlock this chat' })
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument()

    await answersFree()
    await userEvent.click(both)
    // Signing can finish after several event loop turns on a busy runner.
    await vi.waitFor(() => expect(chipOf(view.container)).toHaveTextContent('Unlocked · 15 min'), {
      timeout: 5000,
    })
    expect(rpc.signedCalls).toEqual(['exec.approval.resolve'])
    expect(rpc.callsTo('exec.approval.resolve')).toEqual([
      {
        id: 'ap_1',
        approved: true,
        allowAlways: false,
        rememberIntent: false,
        unlock: true,
        unlockMode: 'auto',
        unlockIdleMinutes: 15,
        unlockMaxHours: 8,
      },
    ])
  })

  it('offers only Allow once on an older gateway, off a browser session, or once unlocked', async () => {
    const cases: [() => void, unknown][] = [
      [browser, notFound()],
      [browser, unlocked(10)],
      [browser, status({ available: false, idleMinutes: 0 })],
      [() => useDeviceGate.setState({ required: true, via: 'device' }), status()],
    ]
    for (const [connect, answer] of cases) {
      connect()
      clearUnlocks()
      const rpc = cardRpc(answer)
      const view = renderWeb(<ApprovalCard item={ITEM} />, { rpc, initialEntries: ON_SCREEN })
      await settle()
      expect(rpc.callsTo('chat.unlock.status')).toHaveLength(
        useDeviceGate.getState().via === 'device_session' ? 1 : 0,
      )
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Allow and unlock this chat' })).toBeNull()
      view.unmount()
      approvalMonitor.stop()
    }
  })

  it('offers no unlock for a prompt whose chat is not the one on screen', async () => {
    browser()
    const child: Approval = {
      ...ITEM,
      sessionKey: `subagent:${KEY}:task-1`,
      audienceSessionKeys: [KEY],
    }
    for (const [item, where] of [
      // A subagent's prompt, shown in its parent's chat.
      [child, ON_SCREEN],
      // The chat's own prompt, in the inbox.
      [ITEM, ['/inbox']],
    ] as const) {
      clearUnlocks()
      const rpc = cardRpc(status())
      // The parent chat's chip on screen reads the parent chat: unlockable.
      const view = renderWeb(
        <>
          <UnlockChip sessionKey={KEY} running={false} />
          <ApprovalCard item={item} />
        </>,
        { rpc, initialEntries: [...where] },
      )
      await settle()
      expect(chipOf(view.container)).toHaveTextContent('LockedUnlock')
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Allow and unlock this chat' })).toBeNull()
      view.unmount()
      approvalMonitor.stop()
    }
  })

  it('offers the unlock for a command’s prompt only, which is all the gateway unlocks for', async () => {
    browser()
    for (const namespace of ['plugin', 'acp']) {
      clearUnlocks()
      const rpc = cardRpc(status())
      const view = renderWeb(<ApprovalCard item={{ ...ITEM, namespace }} />, {
        rpc,
        initialEntries: ON_SCREEN,
      })
      await settle()
      expect(rpc.callsTo('chat.unlock.status')).toHaveLength(1)
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Allow and unlock this chat' })).toBeNull()
      view.unmount()
      approvalMonitor.stop()
    }
  })

  it('offers no unlock on a once-only prompt, which the gateway answers only once', async () => {
    browser()
    // A repository's setup command, or a prompt a program raised in this chat.
    for (const item of [
      { ...ITEM, onceOnly: true },
      { ...ITEM, onceOnly: true, requestedVia: 'rpc' },
    ]) {
      clearUnlocks()
      const rpc = cardRpc(status())
      const view = renderWeb(<ApprovalCard item={item} />, { rpc, initialEntries: ON_SCREEN })
      await settle()
      expect(rpc.callsTo('chat.unlock.status')).toHaveLength(1)
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Allow and unlock this chat' })).toBeNull()
      view.unmount()
      approvalMonitor.stop()
    }
  })

  it('offers the unlock again once the chat’s time is up on the countdown', async () => {
    browser()
    const rpc = cardRpc(unlocked(1))
    renderWeb(<ApprovalCard item={ITEM} />, { rpc, initialEntries: ON_SCREEN })
    await settle()
    expect(screen.queryByRole('button', { name: 'Allow and unlock this chat' })).toBeNull()
    // The read at its end fails: the card goes by the countdown alone.
    rpc.handle('chat.unlock.status', () => {
      throw new Error('offline')
    })
    act(() => vi.advanceTimersByTime(MIN + 10_000))
    await settle()
    expect(rpc.callsTo('chat.unlock.status')).toHaveLength(2)
    expect(screen.getByRole('button', { name: 'Allow and unlock this chat' })).toBeInTheDocument()
  })
})
