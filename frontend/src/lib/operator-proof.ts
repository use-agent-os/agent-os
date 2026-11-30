/**
 * The web console's proof that its user is the operator.
 *
 * Deciding a setup proposal, and editing agents, routes and session access,
 * needs a connection the gateway knows is the operator's. The loopback console
 * presents nothing, so it is "unbound" and read-only for those. The operator
 * proves themselves in one of two ways:
 *
 * - the gateway's operator secret (`<state>/wallets/operator.secret`), pasted
 *   into "Unlock approvals"; or
 * - a link from `agentos console --unlock`, which carries a **single-use nonce**
 *   (`#unlock=<nonce>`, never the secret). The console redeems it over its own
 *   WebSocket (`operator-fragment.ts`) and the gateway answers with a per-tab
 *   **session proof** that the tab presents when it reconnects.
 *
 * Both ride in the WebSocket handshake only (`auth.operatorSecret` /
 * `auth.operatorProof`), and only to the console's own gateway: a loopback or
 * `wss` URL on the console's own origin (`operatorAuthFor`). Never a
 * user-configured remote or cleartext address.
 *
 * Where they live: `sessionStorage` of this tab, nowhere else. Never
 * `localStorage`, never an HTTP request, never a log line, never a query
 * string. The secret rotates and the proof ends at every gateway boot; a stale
 * one is simply refused and the console says so. The desktop app proves itself
 * differently (its own in-memory spawn secret) and does not use this module.
 */
import { readStoredToken } from '@/lib/credentials'
import type { WsRpcClient } from '@/lib/ws-rpc'

const SECRET_KEY = 'agentos.operatorSecret'
const PROOF_KEY = 'agentos.operatorProof'

function read(key: string): string | null {
  try {
    return sessionStorage.getItem(key) || null
  } catch {
    return null
  }
}

function write(key: string, value: string | null): void {
  try {
    if (value) sessionStorage.setItem(key, value)
    else sessionStorage.removeItem(key)
  } catch {
    /* storage refused: it then lives until the next reload only if re-entered */
  }
}

export const readOperatorSecret = (): string | null => read(SECRET_KEY)
export const storeOperatorSecret = (secret: string | null): void => write(SECRET_KEY, secret)
export const readOperatorProof = (): string | null => read(PROOF_KEY)
export const storeOperatorProof = (proof: string | null): void => write(PROOF_KEY, proof)

const LOOPBACK = /^(localhost|127(\.\d{1,3}){3}|\[::1\]|::1)$/i

/**
 * Whether the operator's proof may be sent to `wsUrl`: it is this console's own
 * gateway (same host and port as the page) and the connection is loopback or
 * TLS. A remote or cleartext gateway the user configured gets nothing.
 */
export function proofAllowedFor(wsUrl: string, page: { protocol: string; host: string }): boolean {
  let u: URL
  try {
    u = new URL(wsUrl)
  } catch {
    return false
  }
  if (u.host.toLowerCase() !== page.host.toLowerCase()) return false
  if (u.protocol === 'wss:') return true
  return u.protocol === 'ws:' && LOOPBACK.test(u.hostname)
}

/** The extra handshake credentials for `wsUrl`: what this tab holds, if the URL may have it. */
export function operatorAuthFor(
  wsUrl: string,
  page: { protocol: string; host: string } = location,
): Record<string, string> | null {
  if (!proofAllowedFor(wsUrl, page)) return null
  const operatorSecret = readOperatorSecret()
  const operatorProof = readOperatorProof()
  if (!operatorSecret && !operatorProof) return null
  return {
    ...(operatorSecret ? { operatorSecret } : {}),
    ...(operatorProof ? { operatorProof } : {}),
  }
}

/**
 * Reconnect this console's socket with the credentials it holds now (after
 * "Unlock approvals" stored a secret, or "Lock again" dropped it): the gateway
 * binds a connection once, at its handshake.
 */
export function reauthenticate(
  rpc: Pick<WsRpcClient, 'connect' | 'currentUrl'>,
  auth: Record<string, string> | null,
): void {
  rpc.connect(rpc.currentUrl, readStoredToken() || undefined, auth)
}
