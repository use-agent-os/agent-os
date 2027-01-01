/**
 * The web console's proof that its user is the operator.
 *
 * Deciding a setup proposal, and editing agents, routes and session access,
 * needs a connection the gateway knows is the operator's. The loopback console
 * presents nothing, so it is "unbound" and read-only for those. The operator
 * proves themselves in one of two ways:
 *
 * - the gateway's operator secret (`<state>/wallets/operator.secret`), pasted
 *   into "Unlock this browser"; or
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
 * and by `agentos console --lock-all`. After a refusal the console asks again,
 * and what is stored stays until a new one replaces it. The trade-off is plain: **any process running as the same
 * OS user can read this browser's storage**, so while the proof is valid it is
 * the operator's standing on this gateway. The desktop app proves itself
 * differently (its own in-memory spawn secret) and does not use this module.
 */
import { readStoredToken } from '@/lib/credentials'
import type { WsRpcClient } from '@/lib/ws-rpc'

const SECRET_KEY = 'agentos.operatorSecret'
const PROOF_KEY = 'agentos.operatorProof'

function read(key: string, local = false): string | null {
  try {
    return (local ? localStorage : sessionStorage).getItem(key) || null
  } catch {
    return null
  }
}

function write(key: string, value: string | null, local = false): void {
  try {
    const store = local ? localStorage : sessionStorage
    if (value) store.setItem(key, value)
    else store.removeItem(key)
  } catch {
    /* storage refused: the browser is then not remembered and asks again next time */
  }
}

export const readOperatorSecret = (): string | null => read(SECRET_KEY)
export const storeOperatorSecret = (secret: string | null): void => write(SECRET_KEY, secret)
export const readOperatorProof = (): string | null => read(PROOF_KEY, true)
export const storeOperatorProof = (proof: string | null): void => write(PROOF_KEY, proof, true)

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

// While the gateway has not answered to a secret that was just pasted, that is presented
// alone: else a remembered proof could be what was accepted.
let secretAlone = false
export const presentSecretAlone = (alone: boolean): void => void (secretAlone = alone)

/**
 * The extra handshake credentials for `wsUrl`. The rule: a handshake presents what this
 * browser holds NOW, and only to the console's own gateway. So `connect()` is given this
 * function, not what it returns, and asks it at each handshake, the ones it makes by
 * itself after a restart of the gateway too.
 */
export function operatorAuthFor(
  wsUrl: string,
  page: { protocol: string; host: string } = location,
): Record<string, string> | null {
  if (!proofAllowedFor(wsUrl, page)) return null
  const operatorSecret = readOperatorSecret()
  const operatorProof = operatorSecret && secretAlone ? null : readOperatorProof()
  if (!operatorSecret && !operatorProof) return null
  return {
    ...(operatorSecret ? { operatorSecret } : {}),
    ...(operatorProof ? { operatorProof } : {}),
  }
}

/**
 * Reconnect this console's socket at once with the credentials it holds now (after
 * "Unlock this browser" stored a secret, or this browser was forgotten): the gateway
 * binds a connection once, at its handshake.
 */
export function reauthenticate(rpc: Pick<WsRpcClient, 'connect' | 'currentUrl'>): void {
  rpc.connect(rpc.currentUrl, readStoredToken() || undefined, operatorAuthFor)
}
