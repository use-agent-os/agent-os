/**
 * The web console's proof that its user is the operator.
 *
 * Deciding a setup proposal, and editing agents, routes and session access,
 * needs a connection the gateway knows is the operator's. The loopback console
 * presents nothing, so it is "unbound" and read-only for those. The operator
 * can prove themselves with the gateway's operator secret (the file
 * `<state>/wallets/operator.secret`): pasted into "Unlock approvals", or carried
 * in a link fragment by `agentos console --unlock` (`operator-fragment.ts`, loaded
 * only when the address carries one). The console sends it in the
 * WebSocket handshake only (`auth.operatorSecret`).
 *
 * Where it lives: `sessionStorage` of this tab, nowhere else. Never
 * `localStorage`, never an HTTP request, never a log line, never a query
 * string. The link's fragment is read once and removed from the address bar.
 * The secret rotates on every gateway boot; a stale one is simply refused and
 * the console says so. The desktop app proves itself differently (its own
 * in-memory spawn secret) and does not use this module for that.
 */
const KEY = 'agentos.operatorSecret'

export function readOperatorSecret(): string | null {
  try {
    return sessionStorage.getItem(KEY) || null
  } catch {
    return null
  }
}

export function storeOperatorSecret(secret: string | null): void {
  try {
    if (secret) sessionStorage.setItem(KEY, secret)
    else sessionStorage.removeItem(KEY)
  } catch {
    /* storage refused: the secret then lives until the next reload only if re-pasted */
  }
}

/** The extra handshake credentials: the stored secret, if any. */
export function operatorAuth(): Record<string, string> | null {
  const operatorSecret = readOperatorSecret()
  return operatorSecret ? { operatorSecret } : null
}
