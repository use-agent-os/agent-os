// The one owner of the browser's gateway credentials (overhaul-control-ui D10,
// connection spec "Credential handling in the browser").
//
// The gateway token lives in sessionStorage under `agentos.wsToken`: one tab,
// one origin, gone when the tab closes. A link may carry it once as a `token`
// query or fragment parameter; `consumeUrlCredentials()` takes it out of the
// address bar (history replacement, so Back never shows it) before the router
// or anything else reads the URL.
//
// A token that came with a `gatewayUrl` in the same link belongs to that
// gateway: it is held with the URL until the user confirms the switch, and is
// never stored for (or sent to) the gateway this tab is already using.

export const WS_TOKEN_KEY = 'agentos.wsToken'
/** The persisted WebSocket URL override (not a secret). */
export const WS_URL_KEY = 'agentos.wsUrl'

// Where sessionStorage refuses a write (blocked storage, some private modes),
// the token is kept in memory for the life of the page instead, so a short
// connection drop does not send the user back to the Connect screen.
let memoryToken = ''

/** Read the per-tab gateway token; blocked storage falls back to the in-memory copy. */
export function readStoredToken(): string {
  try {
    return sessionStorage.getItem(WS_TOKEN_KEY) || memoryToken
  } catch {
    return memoryToken
  }
}

/** Store (or, with an empty value, forget) the per-tab gateway token. */
export function storeToken(token: string | null | undefined): void {
  try {
    if (token) sessionStorage.setItem(WS_TOKEN_KEY, token)
    else sessionStorage.removeItem(WS_TOKEN_KEY)
    memoryToken = ''
  } catch {
    memoryToken = token || ''
  }
}

// Only a passkey credential issued by this origin can cross tabs. The session
// cookie or a fresh WebAuthn assertion is still required for Control access.
const PASSKEY_KEY = 'agentos.passkeyToken'
const PASSKEY_TOKEN = /^pk1_[0-9a-f]{16}_[0-9a-f]{64}$/

export function storePasskeyToken(value: unknown, endpoint: string): string | undefined {
  if (typeof value !== 'string' || !PASSKEY_TOKEN.test(value)) return
  storeToken(value)
  try {
    if (
      new URL(endpoint, location.href).origin === location.origin &&
      location.protocol === 'https:'
    ) {
      localStorage.setItem(PASSKEY_KEY, value)
    }
  } catch {
    // Storage may be blocked. The current tab still has the credential.
  }
  return value
}

export function restorePasskeyToken(wsUrl: string): string {
  const supplied = readStoredToken()
  if (supplied) return supplied
  try {
    const endpoint = new URL(wsUrl)
    if (
      endpoint.protocol !== 'wss:' ||
      location.protocol !== 'https:' ||
      endpoint.host !== location.host
    )
      return ''
    const token = localStorage.getItem(PASSKEY_KEY)
    if (token && PASSKEY_TOKEN.test(token)) {
      storeToken(token)
      return token
    }
  } catch {
    // A bad URL or unavailable storage sends the user to the connect screen.
  }
  return ''
}

/** The header a paired device's session travels in (gateway/devices.py). */
export const DEVICE_SESSION_HEADER = 'x-agentos-device-session'

// A device session stands for this machine's paired key on plain HTTP
// requests, which cannot answer a challenge. It lives in memory only: the
// client takes a new one after every handshake its device key signed.
let deviceSession = ''
// Set between a handshake this machine's key signed and the answer to the
// request for a session: an HTTP request made in that gap would go out
// without one and be refused.
let awaited: { promise: Promise<void>; settle: () => void } | null = null

export function readDeviceSession(): string {
  return deviceSession
}

/** Keep (or, with an empty value, forget) the device session for this page. */
export function storeDeviceSession(session: string | null | undefined): void {
  deviceSession = session || ''
  awaited?.settle()
  awaited = null
}

/** A device session is on its way: `storeDeviceSession` says when it came, or did not. */
export function expectDeviceSession(): void {
  deviceSession = ''
  if (awaited) return
  let settle = () => {}
  const promise = new Promise<void>((resolve) => {
    settle = resolve
  })
  awaited = { promise, settle }
}

/**
 * Resolves once the device session that is on its way has arrived (or been
 * refused), at once when none is, and after `timeoutMs` at the latest: a
 * request is then sent without one and the gateway answers what it answers.
 */
export function deviceSessionReady(timeoutMs = 5000): Promise<void> {
  const pending = awaited
  if (!pending) return Promise.resolve()
  return new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, timeoutMs)
    void pending.promise.then(() => {
      clearTimeout(timer)
      resolve()
    })
  })
}

export function readStoredWsUrl(): string {
  try {
    return localStorage.getItem(WS_URL_KEY) || ''
  } catch {
    return ''
  }
}

export function storeWsUrl(url: string | null | undefined): void {
  try {
    if (url) localStorage.setItem(WS_URL_KEY, url)
    else localStorage.removeItem(WS_URL_KEY)
  } catch {
    /* storage unavailable */
  }
}

export interface UrlCredentials {
  /**
   * A token taken from the link. Stored for this tab when the link names no
   * gateway; held with the gateway URL until confirmation when it does.
   */
  token: string | null
  /** A gateway URL from the link, held until the user confirms it. */
  gatewayUrl: string | null
}

/** A gateway switch a link asked for, awaiting the user's confirmation. */
export interface GatewayUrlRequest {
  url: string
  /** The token the same link carried, meant for that gateway only. */
  token: string | null
}

const CREDENTIAL_PARAMS = ['token', 'gatewayUrl'] as const

function stripParams(params: URLSearchParams, found: Record<string, string>): boolean {
  let changed = false
  for (const name of CREDENTIAL_PARAMS) {
    const value = params.get(name)
    if (value === null) continue
    if (value && !found[name]) found[name] = value
    params.delete(name)
    changed = true
  }
  return changed
}

let pendingRequest: GatewayUrlRequest | null = null

/**
 * Take `token` / `gatewayUrl` out of the current URL (query and fragment),
 * store the token for this tab (or, with a gateway URL, hold both for
 * confirmation), and replace the history entry so neither is visible any more.
 */
export function consumeUrlCredentials(
  location: Pick<Location, 'href'> = window.location,
  history: Pick<History, 'replaceState' | 'state'> = window.history,
): UrlCredentials {
  const url = new URL(location.href)
  const found: Record<string, string> = {}
  const query = new URLSearchParams(url.search)
  const queryChanged = stripParams(query, found)
  const fragment = new URLSearchParams(url.hash.replace(/^#/, ''))
  const hashChanged = url.hash.includes('=') && stripParams(fragment, found)

  if (queryChanged || hashChanged) {
    const search = query.toString()
    const hash = hashChanged ? fragment.toString() : url.hash.replace(/^#/, '')
    const clean = `${url.pathname}${search ? `?${search}` : ''}${hash ? `#${hash}` : ''}`
    history.replaceState(history.state, '', clean)
  }

  const token = found.token ?? null
  const gatewayUrl = found.gatewayUrl ?? null
  if (gatewayUrl) pendingRequest = { url: gatewayUrl, token }
  else if (token) storeToken(token)
  return { token, gatewayUrl }
}

/** The gateway switch a link asked for, awaiting the user's confirmation. */
export function pendingGatewayUrlRequest(): GatewayUrlRequest | null {
  return pendingRequest
}

export function clearPendingGatewayUrl(): void {
  pendingRequest = null
}
