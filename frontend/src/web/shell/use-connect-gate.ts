import { useEffect } from 'react'
import { create } from 'zustand'
import { useBootstrap } from '@/app/providers'
import { resolveWsUrl } from '@/lib/bootstrap'
import { readStoredWsUrl, readStoredToken } from '@/lib/credentials'
import { useDeviceGate } from '@/lib/device-gate'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import { useConnection } from '@/stores/connection'

export type ConnectReason = 'token_required' | 'auth_failed' | 'auth_rate_limited' | 'connecting'

/** What replaces the workspace: the Connect screen for a reason, or the paired-device screen. */
export type ShellGate = ConnectReason | 'device_required'

interface ConnectAttemptState {
  /** Set while a Connect-screen attempt is in flight, so the workspace never flashes. */
  active: boolean
  /** The WebSocket URL the console is trying to reach (null when not switching). */
  url: string | null
  /** No handshake within CONNECT_TIMEOUT_MS: the gateway could not be reached. */
  unreachable: boolean
  set(active: boolean): void
}

export const useConnectAttempt = create<ConnectAttemptState>((set) => ({
  active: false,
  url: null,
  unreachable: false,
  set: (active) => set({ active }),
}))

/**
 * Whether the Connect screen replaces the workspace (connection spec "Connect
 * screen"): the handshake was refused for credentials, or the gateway wants a
 * token and this tab has none. A token the user just submitted keeps the
 * screen up until the handshake succeeds or is refused. A connection the
 * gateway let in only to pair a device gets the paired-device screen.
 */
export function useConnectGate(): ShellGate | null {
  const bootstrap = useBootstrap()
  const handshake = useRuntimeSignals((s) => s.handshake)
  const state = useConnection((s) => s.state)
  const attempt = useConnectAttempt((s) => s.active)
  const attemptUrl = useConnectAttempt((s) => s.url)
  const clearAttempt = useConnectAttempt((s) => s.set)
  const deviceEnroll = useDeviceGate((s) => s.enroll)

  useEffect(() => {
    if (state === 'connected') clearAttempt(false)
  }, [state, clearAttempt])

  // Let in to pair and nothing else: every other call would be refused.
  if (state === 'connected') return deviceEnroll ? 'device_required' : null
  if (handshake?.kind === 'auth_rate_limited') return 'auth_rate_limited'
  const target = attemptUrl || readStoredWsUrl()
  if (
    (!target || target === resolveWsUrl(bootstrap.ws_url)) &&
    bootstrap.auth_mode === 'token' &&
    !readStoredToken()
  )
    return 'token_required'
  if (handshake?.kind === 'auth_failed') return 'auth_failed'
  if (attempt) return 'connecting'
  return null
}
