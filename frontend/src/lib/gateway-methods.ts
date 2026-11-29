import { useSyncExternalStore } from 'react'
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
