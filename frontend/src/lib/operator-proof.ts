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
 *   WebSocket (`operator-fragment.ts`) and the gateway answers with a
 *   **session proof** this browser presents every time it connects.
 *
 * The first unlock is the only one: the proof is remembered. Pasting the secret
 * is exchanged for a proof too (`operator-remember.ts`), and the secret is then
 * dropped, since it rotates at every gateway boot and the proof does not.
 *
 * Both ride in the WebSocket handshake only (`auth.operatorSecret` /
 * `auth.operatorProof`), and only to the console's own gateway: a loopback or
 * `wss` URL on the console's own origin (`operatorAuthFor`). Never a
 * user-configured remote or cleartext address.
 *
 * Where they live: the secret in this tab's `sessionStorage`; the proof in
 * `localStorage`, so a closed tab or a restarted gateway does not lock the
 * browser again. Never an HTTP request, a log line or a query string. The
 * gateway keeps only a digest of the proof, for 30 days after its last use
 * (`[setup] console_remember_days`); it is revoked from the console ("Forget")
 * and by `agentos console --lock-all`, and a refused one is dropped and the
 * console asks again. The trade-off is plain: **any process running as the same
 * OS user can read this browser's storage**, so while the proof is valid it is
 * the operator's standing on this gateway. The desktop app proves itself
 * differently (its own in-memory spawn secret) and does not use this module.
 */
import { readStoredToken } from '@/lib/credentials'
import type { WsRpcClient } from '@/lib/ws-rpc'

const SECRET_KEY = 'agentos.operatorSecret'
const PROOF_KEY = 'agentos.operatorProof'

function read(area: 'session' | 'local', key: string): string | null {
  try {
    return (area === 'session' ? sessionStorage : localStorage).getItem(key) || null
  } catch {
    return null
  }
}

function write(area: 'session' | 'local', key: string, value: string | null): void {
  try {
    const store = area === 'session' ? sessionStorage : localStorage
    if (value) store.setItem(key, value)
    else store.removeItem(key)
  } catch {
    /* storage refused: the browser is then not remembered and asks again next time */
  }
}

export const readOperatorSecret = (): string | null => read('session', SECRET_KEY)
export const storeOperatorSecret = (secret: string | null): void =>
  write('session', SECRET_KEY, secret)
export const readOperatorProof = (): string | null => read('local', PROOF_KEY)
export const storeOperatorProof = (proof: string | null): void => write('local', PROOF_KEY, proof)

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
