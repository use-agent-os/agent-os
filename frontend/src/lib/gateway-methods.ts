import { useEffect, useState, useSyncExternalStore } from 'react'
import { useRpc } from '@/app/providers'

// What the connected gateway offers, and whether the console is in front:
// the two facts a workspace tool (Files, Browser) needs before it calls the
// gateway at all. No UI and no copy, so any console can build on it.

/** The methods the Files view calls first. */
export const FILES_TOOL_METHODS: readonly string[] = [
  'workspace.files.list',
  'workspace.files.read',
]

/** The methods the Browser view calls first. */
export const BROWSER_TOOL_METHODS: readonly string[] = ['browser.status', 'browser.snapshot']

/**
 * The RPC methods the connected gateway advertised in its handshake, or null
 * when it did not list them (an older gateway, a test double). Re-read on
 * every handshake and connection change.
 */
export function useGatewayMethods(): readonly string[] | null {
  const rpc = useRpc()
  return useSyncExternalStore(
    (onChange) => {
      const offHello = rpc.on('_hello', onChange)
      const offState = rpc.on('_state', onChange)
      return () => {
        offHello()
        offState()
      }
    },
    () => (rpc as { methods?: readonly string[] | null }).methods ?? null,
    () => null,
  )
}

/** How long the connection may be down before a view says it is offline. */
export const CONNECTION_GRACE_MS = 3_000

/**
 * Whether the console is connected to the gateway, from the RPC client's own
 * connection state (the honest signal: whoever started the gateway, a closed
 * socket says it is gone). A drop shorter than `graceMs` (a reconnect, a
 * gateway restarting in place) still reads as connected, so a view does not
 * flash its offline state. A client that reports no state (a test double)
 * reads as connected.
 */
export function useGatewayConnected(graceMs: number = CONNECTION_GRACE_MS): boolean {
  const rpc = useRpc()
  const state = useSyncExternalStore(
    (onChange) => rpc.on('_state', onChange),
    () => (rpc as { state?: unknown }).state,
    () => undefined,
  )
  const up = state === undefined || state === 'connected'
  // Set only by the timer; a connection that is back clears it while rendering.
  const [lapsed, setLapsed] = useState(false)
  if (up && lapsed) setLapsed(false)
  useEffect(() => {
    if (up) return
    const id = window.setTimeout(() => setLapsed(true), graceMs)
    return () => window.clearTimeout(id)
  }, [up, graceMs])
  return up || !lapsed
}

/** Whether the page is in front: a hidden page stops polling. */
export function usePageVisible(): boolean {
  return useSyncExternalStore(
    (onChange) => {
      document.addEventListener('visibilitychange', onChange)
      return () => document.removeEventListener('visibilitychange', onChange)
    },
    () => document.visibilityState !== 'hidden',
    () => true,
  )
}

/**
 * Whether a gateway offers a tool. `methods` is the handshake's list; null
 * means the gateway did not say, and the tool is offered and degrades on a
 * METHOD_NOT_FOUND instead.
 */
export function toolAvailable(
  tool: { readonly methods: readonly string[] },
  methods: readonly string[] | null,
): boolean {
  if (!methods) return true
  return tool.methods.every((method) => methods.includes(method))
}
