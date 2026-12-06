import { useCallback, useEffect, useState } from 'react'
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
  locksAt,
  minutesLeft,
  readUnlockStatus,
  type UnlockStatus,
} from '@/lib/chat-unlock'
import { useDeviceGate } from '@/lib/device-gate'
import { useClock } from '@/lib/useRuntimeTruth'
import { CHAT_UNLOCK } from '@/lib/sign-terms'
import type { WsRpcClient } from '@/lib/ws-rpc'

// Where each chat of this browser stands: locked (a turn's changes ask
// first) or unlocked for a while (`lib/chat-unlock.ts`). Only a paired
// browser's passkey session has an unlock: on any other connection (the
// desktop app, a console on the gateway's own machine) nothing here is
// asked or shown. A gateway older than this page has no such methods: it is
// not asked again, and the console offers what it offered before.

const CHAT_LOCK = 'chat.lock'
/** How often an unlocked chat's minutes are counted down. */
const TICK_MS = 10_000

type RpcLike = Pick<WsRpcClient, 'call' | 'callSigned' | 'on' | 'methods' | 'waitForConnection'>

interface UnlockState {
  /** The last status the gateway gave for each chat. */
  statuses: Record<string, UnlockStatus>
  /** The gateway has no unlock: it answered METHOD_NOT_FOUND, or does not list the method. */
  unsupported: boolean
}

export const useUnlockStore = create<UnlockState>(() => ({ statuses: {}, unsupported: false }))

/** Keep `value` for its chat, over what an earlier answer said of it. */
export function putStatus(value: unknown): UnlockStatus | null {
  if (!value || typeof value !== 'object') return null
  const key = (value as { sessionKey?: unknown }).sessionKey
  const before = typeof key === 'string' ? useUnlockStore.getState().statuses[key] : undefined
  // A lock's or an unlock's own answer leaves out what the status says of
  // the gateway (its limits); those carry over.
  const status = readUnlockStatus({ ...before, ...value })
  if (!status) return null
  useUnlockStore.setState((s) => ({
    statuses: { ...s.statuses, [status.sessionKey]: status },
    unsupported: false,
  }))
  return status
}

const reading = new Map<string, Promise<void>>()

/** Ask the gateway where `sessionKey` stands. Shares a read already on its way. */
export function refreshUnlock(rpc: RpcLike, sessionKey: string): Promise<void> {
  if (!sessionKey) return Promise.resolve()
  if (rpc.methods && !rpc.methods.includes(CHAT_UNLOCK_STATUS)) {
    useUnlockStore.setState({ unsupported: true })
    return Promise.resolve()
  }
  const running = reading.get(sessionKey)
  if (running) return running
  const read = (async () => {
    try {
      await rpc.waitForConnection()
      const answer = await rpc.call(CHAT_UNLOCK_STATUS, { sessionKey })
      if ((answer as { sessionKey?: unknown } | null)?.sessionKey === sessionKey) putStatus(answer)
    } catch (err) {
      if (isMethodNotFound(err)) useUnlockStore.setState({ unsupported: true })
      // Anything else: the chat keeps what was known of it, and the next
      // turn, event or reconnect reads it again.
    } finally {
      reading.delete(sessionKey)
    }
  })()
  reading.set(sessionKey, read)
  return read
}

/** Whether this connection is a paired browser's passkey session, the only one with an unlock. */
export function useBrowserSession(): boolean {
  return useDeviceGate((s) => s.via === 'device_session')
}

/**
 * Where a chat stands, kept current: read when the chat opens, again after
 * each turn (`running` changes) and on every reconnect, and from
 * `chat.unlock.changed` as the gateway pushes it. Null on any connection
 * that is not a browser's passkey session, on a gateway that has no unlock,
 * and for a chat that cannot be unlocked from here.
 */
export function useUnlockStatus(sessionKey: string, running = false): UnlockStatus | null {
  const rpc = useRpc()
  const browser = useBrowserSession()
  const status = useUnlockStore((s) => s.statuses[sessionKey])
  const unsupported = useUnlockStore((s) => s.unsupported)

  useEffect(() => {
    if (!browser || !sessionKey) return
    void refreshUnlock(rpc, sessionKey)
  }, [browser, rpc, sessionKey, running])

  useEffect(() => {
    if (!browser || !sessionKey) return
    const offChanged = rpc.on(CHAT_UNLOCK_CHANGED, (payload) => void putStatus(payload))
    // The gateway keeps unlocks in memory: after a restart they are gone.
    const offState = rpc.on('_state', (state) => {
      if (state === 'connected') void refreshUnlock(rpc, sessionKey)
    })
    return () => {
      offChanged()
      offState()
    }
  }, [browser, rpc, sessionKey])

  if (!browser || unsupported || !canUnlock(status)) return null
  return status
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

const cancelled = (err: unknown): boolean =>
  (err as { name?: unknown } | null)?.name === 'SignCancelled'

export interface ChatUnlock {
  /** Show the chip: this chat, on this connection, can be unlocked. */
  shown: boolean
  unlocked: boolean
  /** Whole minutes before it locks by itself, while unlocked. */
  minutes: number
  /** The gateway's permission mode, which an unlocked chat runs at. */
  mode: string
  busy: boolean
  /** Sign `chat.unlock` with the passkey (the sheet says what it grants). */
  unlock(): Promise<void>
  /** `chat.lock`: unsigned, the safe direction. */
  lock(): Promise<void>
}

/** The chip's state and actions for one chat. */
export function useChatUnlock(sessionKey: string, running = false): ChatUnlock {
  const rpc = useRpc()
  const status = useUnlockStatus(sessionKey, running)
  const [busy, setBusy] = useState(false)
  const ends = locksAt(status)
  const now = useClock(TICK_MS)
  // Counted down here; past its end the chat reads as locked until the
  // gateway says otherwise (a turn may have moved the end).
  const lapsed = ends !== null && ends <= now
  const unlocked = Boolean(status?.unlocked) && !lapsed

  useEffect(() => {
    if (lapsed) void refreshUnlock(rpc, sessionKey)
  }, [lapsed, rpc, sessionKey])

  const run = useCallback(
    async (send: () => Promise<unknown>) => {
      setBusy(true)
      try {
        putStatus(await send())
      } catch (err) {
        if (!cancelled(err)) toast.error(t('webChat.unlockFailed', { message: errorMessage(err) }))
      } finally {
        setBusy(false)
        void refreshUnlock(rpc, sessionKey)
      }
    },
    [rpc, sessionKey],
  )
  const unlock = useCallback(
    () =>
      run(async () => {
        await rpc.waitForConnection()
        return rpc.callSigned(CHAT_UNLOCK, { sessionKey })
      }),
    [rpc, run, sessionKey],
  )
  const lock = useCallback(
    () =>
      run(async () => {
        await rpc.waitForConnection()
        return rpc.call(CHAT_LOCK, { sessionKey })
      }),
    [rpc, run, sessionKey],
  )
  return {
    shown: status !== null,
    unlocked,
    minutes: unlocked && ends !== null ? minutesLeft(ends, now) : 0,
    mode: status?.mode ?? '',
    busy,
    unlock,
    lock,
  }
}
