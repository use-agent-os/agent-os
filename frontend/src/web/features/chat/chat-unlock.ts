import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { create } from 'zustand'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import {
  canUnlock,
  CHAT_UNLOCK_CHANGED,
  CHAT_UNLOCK_STATUS,
  isMethodNotFound,
  isTermsChanged,
  minutesIn,
  readUnlockStatus,
  remainingMs,
  unlockTerms,
  type UnlockStatus,
} from '@/lib/chat-unlock'
import { useDeviceGate } from '@/lib/device-gate'
import { CHAT_UNLOCK } from '@/lib/sign-terms'
import type { WsRpcClient } from '@/lib/ws-rpc'

// Where each chat of this browser stands: locked (a turn's changes ask
// first) or unlocked for a while (`lib/chat-unlock.ts`). Only a paired
// browser's passkey session has an unlock: on any other connection (the
// desktop app, a console on the gateway's own machine) nothing here is
// asked or shown. A gateway older than this page has no such methods: it is
// not asked again, and the console offers what it offered before.
//
// The time an unlocked chat has left is the gateway's (its end minus its
// `now`), counted down on this page's monotonic clock from when the status
// arrived; at zero the chat is read again. A status without `now` says the
// chat is unlocked but not for how long: it shows as unlocked, with no
// minutes, until the next read.

const CHAT_LOCK = 'chat.lock'
/** How often an unlocked chat's minutes are counted down. */
const TICK_MS = 10_000

const monotonic = (): number => performance.now()

type RpcLike = Pick<WsRpcClient, 'call' | 'callSigned' | 'on' | 'methods' | 'waitForConnection'>

/** A status, and when it arrived on the monotonic clock. */
interface Held {
  status: UnlockStatus
  at: number
}

interface UnlockState {
  /** The last status the gateway gave for each chat, under the key it names the chat by. */
  statuses: Record<string, Held>
  /** A chat key as this page asked it, to the key the gateway answered with. */
  aliases: Record<string, string>
  /** The gateway has no unlock: it answered METHOD_NOT_FOUND, or does not list the method. */
  unsupported: boolean
}

const EMPTY: UnlockState = { statuses: {}, aliases: {}, unsupported: false }

export const useUnlockStore = create<UnlockState>(() => ({ ...EMPTY }))

/** The key the gateway names `sessionKey` by, as far as an answer has said. */
const gatewayKey = (state: UnlockState, sessionKey: string): string =>
  state.aliases[sessionKey] ?? sessionKey

/** Whether two chat keys name one chat, as far as the gateway's answers have said. */
export function useSameChat(a: string, b: string): boolean {
  return useUnlockStore((s) => Boolean(a) && gatewayKey(s, a) === gatewayKey(s, b))
}

/** Forget every chat's status: the connection went, or is no longer a browser's passkey session. */
export function clearUnlocks(): void {
  generation += 1
  reading.clear()
  writes.clear()
  wrote = 0
  useUnlockStore.setState({ ...EMPTY })
}

/**
 * Counts the statuses written by anything but a read (an event, a lock or an
 * unlock); `writes` holds the count at the last such write for each chat.
 */
let wrote = 0
const writes = new Map<string, number>()

/**
 * Keep `value` for its chat, over what an earlier answer said of it. `asked`
 * is the key this page asked by, when `value` answers a read of it.
 */
export function putStatus(value: unknown, asked?: string): UnlockStatus | null {
  const status = readUnlockStatus(value)
  if (!status) return null
  const key = status.sessionKey
  if (asked === undefined) writes.set(key, ++wrote)
  useUnlockStore.setState((s) => ({
    statuses: { ...s.statuses, [key]: { status, at: monotonic() } },
    aliases: asked && asked !== key ? { ...s.aliases, [asked]: key } : s.aliases,
    unsupported: false,
  }))
  return status
}

const reading = new Map<string, Promise<void>>()
/** Moves on each `clearUnlocks`: a read from before it is not kept. */
let generation = 0

/**
 * Ask the gateway where `sessionKey` stands. Shares a read already on its
 * way, unless `fresh`: then the answer is one asked for after this call.
 */
export function refreshUnlock(rpc: RpcLike, sessionKey: string, fresh = false): Promise<void> {
  if (!sessionKey) return Promise.resolve()
  if (rpc.methods && !rpc.methods.includes(CHAT_UNLOCK_STATUS)) {
    useUnlockStore.setState({ unsupported: true })
    return Promise.resolve()
  }
  const running = reading.get(sessionKey)
  if (running) return fresh ? running.then(() => refreshUnlock(rpc, sessionKey)) : running
  const read = (async () => {
    // A lock, an unlock or an event that lands while this read is on its way
    // is newer than its answer, and so is a connection that went meanwhile:
    // the answer is dropped then. The chat is looked up by the key the
    // gateway answers with, which the asked key may not be.
    const since = wrote
    const era = generation
    try {
      await rpc.waitForConnection()
      const answer = readUnlockStatus(await rpc.call(CHAT_UNLOCK_STATUS, { sessionKey }))
      if (era !== generation) return
      if (answer && (writes.get(answer.sessionKey) ?? 0) <= since) putStatus(answer, sessionKey)
    } catch (err) {
      if (era === generation && isMethodNotFound(err))
        useUnlockStore.setState({ unsupported: true })
      // Anything else: the chat keeps what was known of it, and the next
      // turn, event or reconnect reads it again.
    } finally {
      if (era === generation) reading.delete(sessionKey)
    }
  })()
  reading.set(sessionKey, read)
  return read
}

/** Whether this connection is a paired browser's passkey session, the only one with an unlock. */
export function useBrowserSession(): boolean {
  return useDeviceGate((s) => s.via === 'device_session')
}

/** Where one chat stands now, as the chip and an approval card show it. */
export interface UnlockView {
  /** The gateway's last answer for the chat. */
  status: UnlockStatus
  /** Unlocked now: the last answer said so, and its time is not up on the gateway's clock. */
  unlocked: boolean
  /** Whole minutes left while unlocked; null when the gateway did not say for how long. */
  minutes: number | null
  /** A new unlock can be asked for (and worded) from here. */
  canUnlock: boolean
}

/**
 * Where a chat stands, kept current: read when the chat opens, again after
 * each turn (`running` changes), on every reconnect, when the tab is shown
 * again and when an unlock's time is up, and from `chat.unlock.changed` as
 * the gateway pushes it. Null on any connection that is not a browser's
 * passkey session, on a gateway that has no unlock, and for a chat that is
 * neither unlocked nor can be.
 */
export function useUnlockView(sessionKey: string, running = false): UnlockView | null {
  const rpc = useRpc()
  const browser = useBrowserSession()
  const held = useUnlockStore((s) => s.statuses[gatewayKey(s, sessionKey)])
  const unsupported = useUnlockStore((s) => s.unsupported)

  useEffect(() => {
    if (!browser) clearUnlocks()
  }, [browser])

  useEffect(() => {
    if (!browser || !sessionKey) return
    void refreshUnlock(rpc, sessionKey)
  }, [browser, rpc, sessionKey, running])

  useEffect(() => {
    if (!browser || !sessionKey) return
    const offChanged = rpc.on(CHAT_UNLOCK_CHANGED, (payload) => void putStatus(payload))
    // The gateway keeps unlocks in memory: after a restart they are gone.
    // While the connection is down nothing is known.
    const offState = rpc.on('_state', (state) => {
      if (state === 'connected') void refreshUnlock(rpc, sessionKey)
      else if (state === 'disconnected') clearUnlocks()
    })
    // A hidden tab's countdown is slowed down by the browser: read again on return.
    const onVisible = () => {
      if (document.visibilityState === 'visible') void refreshUnlock(rpc, sessionKey)
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      offChanged()
      offState()
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [browser, rpc, sessionKey])

  const status = held?.status
  const left = remainingMs(status)
  // An answer with no time left on it when the gateway wrote it still says
  // unlocked: it shows so, with no minutes, until the next read.
  const leftNow = left === null || left <= 0 || !held ? null : left - (monotonic() - held.at)
  const lapsed = leftNow !== null && leftNow <= 0

  // Its time is up on the gateway's clock: read again, once for each answer
  // that still had time on it (an answer already past its end is not asked
  // about again and again).
  const asked = useRef<Held | null>(null)
  useEffect(() => {
    if (!browser || !held || !lapsed || left === null || left <= 0) return
    if (asked.current === held) return
    asked.current = held
    void refreshUnlock(rpc, sessionKey)
  }, [browser, held, lapsed, left, rpc, sessionKey])
  // Counted down every tick while there is time left to count.
  const [, wake] = useState(0)
  const counting = leftNow !== null && leftNow > 0
  useEffect(() => {
    if (!counting) return
    const id = setInterval(() => wake((n) => n + 1), TICK_MS)
    return () => clearInterval(id)
  }, [counting])

  if (!browser || unsupported || !status || !status.applies) return null
  const unlocked = status.unlocked && !lapsed
  const can = canUnlock(status)
  if (!unlocked && !can) return null
  return {
    status,
    unlocked,
    minutes: unlocked && leftNow !== null ? minutesIn(leftNow) : null,
    canUnlock: can,
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/** The passkey sheet was closed: nothing was signed, and nothing is reported. */
export const isSignCancelled = (err: unknown): boolean =>
  (err as { name?: unknown } | null)?.name === 'SignCancelled'

/**
 * Sign `chat.unlock` for `sessionKey` with the passkey; the gateway's answer.
 *
 * The terms the sheet shows are the ones signed, from what the gateway last
 * said of the chat (read first when nothing is known of it yet, as for a chat
 * just created). When they changed on the gateway since, it refuses: they are
 * read again and the sheet shows the new ones (once: a second refusal is
 * reported).
 */
export async function unlockChat(rpc: RpcLike, sessionKey: string): Promise<unknown> {
  await rpc.waitForConnection()
  const held = () => {
    const state = useUnlockStore.getState()
    return state.statuses[gatewayKey(state, sessionKey)]?.status ?? null
  }
  if (!held()) await refreshUnlock(rpc, sessionKey, true)
  const sign = () => {
    const terms = unlockTerms(held())
    if (!terms) throw new Error(t('webChat.unlockUnavailable'))
    return rpc.callSigned(CHAT_UNLOCK, { ...terms, sessionKey })
  }
  try {
    return await sign()
  } catch (err) {
    if (!isTermsChanged(err)) throw err
    await refreshUnlock(rpc, sessionKey, true)
    return sign()
  }
}

/** `chat.lock`: unsigned, the safe direction; the gateway's answer. */
export async function lockChat(rpc: RpcLike, sessionKey: string): Promise<unknown> {
  await rpc.waitForConnection()
  return rpc.call(CHAT_LOCK, { sessionKey })
}

export interface ChatUnlock {
  /** Show the chip: this chat, on this connection, is unlocked or can be. */
  shown: boolean
  unlocked: boolean
  /** Whole minutes before it locks by itself, while unlocked; null when not said. */
  minutes: number | null
  /** The gateway's permission mode, which an unlocked chat runs at. */
  mode: string
  /** Unlock is offered: the chat is locked and can be unlocked from here. */
  canUnlock: boolean
  busy: boolean
  /** Sign `chat.unlock` with the passkey (the sheet says what it grants). */
  unlock(): Promise<void>
  /** `chat.lock`: unsigned, the safe direction. */
  lock(): Promise<void>
}

/** The chip's state and actions for one chat. */
export function useChatUnlock(sessionKey: string, running = false): ChatUnlock {
  const rpc = useRpc()
  const view = useUnlockView(sessionKey, running)
  const [busy, setBusy] = useState(false)

  const run = useCallback(
    async (send: () => Promise<unknown>) => {
      setBusy(true)
      try {
        if (!putStatus(await send())) void refreshUnlock(rpc, sessionKey)
      } catch (err) {
        if (!isSignCancelled(err))
          toast.error(t('webChat.unlockFailed', { message: errorMessage(err) }))
        void refreshUnlock(rpc, sessionKey)
      } finally {
        setBusy(false)
      }
    },
    [rpc, sessionKey],
  )
  const unlock = useCallback(() => run(() => unlockChat(rpc, sessionKey)), [rpc, run, sessionKey])
  const lock = useCallback(() => run(() => lockChat(rpc, sessionKey)), [rpc, run, sessionKey])
  return {
    shown: view !== null,
    unlocked: view?.unlocked ?? false,
    minutes: view?.minutes ?? null,
    mode: view?.status.mode ?? '',
    canUnlock: Boolean(view && !view.unlocked && view.canUnlock),
    busy,
    unlock,
    lock,
  }
}
