import { storeToken, storeWsUrl } from '@/lib/credentials'
import { connectWithOperatorProof } from '@/lib/operator-connect'
import { useRuntimeSignals } from '@/lib/runtime-signals'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { useConnectAttempt } from './use-connect-gate'

export { useConnectAttempt, type ConnectReason } from './use-connect-gate'

/** How long an attempt may go without a handshake before the UI calls the gateway unreachable. */
export const CONNECT_TIMEOUT_MS = 10_000

let cancelPendingAttempt: (() => void) | null = null

/** Forget an attempt's bookkeeping (tests, and a newer attempt replacing it). */
export function cancelConnectAttempt(): void {
  cancelPendingAttempt?.()
  cancelPendingAttempt = null
  useConnectAttempt.setState({ active: false, url: null, unreachable: false })
}

/**
 * Connect this tab to `url` with `token` (connection spec "Connect screen").
 *
 * The token is stored for the tab at once: it is what the user just gave for
 * this gateway, and an empty one forgets the previous gateway's token. The URL
 * is only persisted once the gateway completes a handshake, so a mistyped or
 * unreachable address never outlives a reload. `holdScreen` keeps the Connect
 * screen up for the attempt instead of the workspace.
 */
export function connectGateway(
  rpc: Pick<WsRpcClient, 'connect' | 'on' | 'call' | 'currentUrl'>,
  opts: { url: string; token: string | null; defaultUrl: string; holdScreen: boolean },
): void {
  const { url, token, defaultUrl, holdScreen } = opts
  cancelPendingAttempt?.()
  storeToken(token)
  useRuntimeSignals.setState({ handshake: null })
  useConnectAttempt.setState({ active: holdScreen, url, unreachable: false })
  const off = rpc.on('_hello', () => {
    storeWsUrl(url === defaultUrl ? null : url)
    cancelConnectAttempt()
  })
  const timer = setTimeout(() => {
    useConnectAttempt.setState({ unreachable: true })
  }, CONNECT_TIMEOUT_MS)
  // A refusal is an answer: the gateway was reached, the screen says why.
  const offRefused = rpc.on('_handshakeError', () => clearTimeout(timer))
  // A socket that fails before it opens (connection refused) needs no wait.
  const offUnreachable = rpc.on('_unreachable', () => {
    clearTimeout(timer)
    useConnectAttempt.setState({ unreachable: true })
  })
  cancelPendingAttempt = () => {
    off()
    offRefused()
    offUnreachable()
    clearTimeout(timer)
  }
  connectWithOperatorProof(rpc, url, token)
}
