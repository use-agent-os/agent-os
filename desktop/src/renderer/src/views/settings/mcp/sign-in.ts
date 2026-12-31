import { create } from 'zustand'
import { fetchBootstrap, type Bootstrap } from '@/lib/bootstrap'
import { t } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { useGateway } from '~/stores/gateway'
import type { McpStatus } from './logic'

/**
 * Settings › MCP: signing in to a server. The provider sends the system
 * browser back to the gateway's own console, which completes the sign-in; the
 * app only starts it, watches `mcp.status` and can call it off. So a sign-in
 * can only ever finish on the gateway, and for the server, it was started for.
 */

/** The gateway gives a sign-in up after this long (OAUTH_CALLBACK_TIMEOUT_SECONDS). */
const WAIT_MS = 600_000
/** Signed in, and the gateway is still loading the server's tools. */
const CONNECT_MS = 30_000

export interface SignIn {
  /** Names this one attempt to the gateway. In memory only: never shown or logged. */
  state: string
  /** When to stop waiting (epoch ms). */
  until: number
  /** The console in the browser may ask for the gateway's token first. */
  asksToken: boolean
}

interface SignInStore {
  /** Gateway URL -> server name -> the sign-in that waits for the browser. */
  waits: Record<string, Record<string, SignIn>>
  put(gateway: string, name: string, wait: SignIn | null): void
}

export const useSignIns = create<SignInStore>((set) => ({
  waits: {},
  put: (gateway, name, wait) =>
    set(({ waits }) => {
      const own = { ...waits[gateway] }
      if (wait) own[name] = wait
      else delete own[name]
      return { waits: { ...waits, [gateway]: own } }
    }),
}))

interface Rpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

const isGateway = (url: string) => useGateway.getState().status.url === url

function isWebUrl(url: string | undefined): url is string {
  try {
    return ['http:', 'https:'].includes(new URL(url ?? '').protocol)
  } catch {
    return false
  }
}

/**
 * What the gateway's web console says of itself: at its usual address, else at
 * the one in the gateway's configuration. Asked without a token.
 */
function findConsole(basePath: unknown): Promise<Bootstrap | null> {
  return fetchBootstrap()
    .catch(() =>
      typeof basePath === 'string' && basePath.startsWith('/') ? fetchBootstrap(basePath) : null,
    )
    .catch(() => null)
}

/**
 * Start a sign-in and open the provider's page. *basePath*: `control_ui.base_path`
 * in the gateway's configuration. `connected`: the saved one
 * still worked. `moved`: the app went to another gateway meanwhile, so nothing
 * was opened. Throws what the row should say.
 */
export async function startSignIn(
  rpc: Rpc,
  gateway: string,
  name: string,
  basePath?: unknown,
): Promise<'connected' | 'waiting' | 'moved'> {
  const console = await findConsole(basePath)
  if (!isGateway(gateway)) return 'moved'
  if (!console?.base_path?.startsWith('/')) throw new Error(t('settings.mcp.signIn.noConsole'))
  const result = await rpc.call<{
    connected?: boolean
    authorizationUrl?: string
    state?: string
  } | null>('mcp.oauth.start', {
    name,
    redirectUri: `${gateway}${console.base_path.replace(/\/+$/, '')}/mcp/oauth/callback`,
  })
  if (!isGateway(gateway)) return 'moved'
  if (result?.connected) return 'connected'
  const { authorizationUrl, state } = result ?? {}
  if (!isWebUrl(authorizationUrl) || !state) throw new Error(t('settings.mcp.signIn.noPage'))
  useSignIns.getState().put(gateway, name, {
    state,
    until: Date.now() + WAIT_MS,
    asksToken: console.auth_mode !== 'none',
  })
  try {
    await desktopApi().app.openExternal(authorizationUrl)
  } catch {
    // Its own message may quote the address, which carries the state.
    await cancelSignIn(rpc, gateway, name)
    throw new Error(t('settings.mcp.signIn.notOpened'))
  }
  return 'waiting'
}

/** End a sign-in that waits, on the gateway too: its page then no longer completes it. */
export async function cancelSignIn(rpc: Rpc, gateway: string, name: string): Promise<void> {
  const wait = useSignIns.getState().waits[gateway]?.[name]
  if (!wait) return
  useSignIns.getState().put(gateway, name, null)
  if (!isGateway(gateway)) return
  // Refused when it is over already, or by a gateway that only ends it on time.
  await rpc.call('mcp.oauth.complete', { state: wait.state, error: 'cancelled' }).catch(() => {})
}

/**
 * Compare the waiting sign-ins with what the gateway last said, and end those
 * that are over. *asked*: the ones that waited when it was asked, as the answer
 * may still hold the failure of the one before a sign-in that began since.
 */
export function settleSignIns(
  gateway: string,
  statusOf: (name: string) => McpStatus | undefined,
  asked: Record<string, SignIn> | undefined,
): { done: string[]; failed: Record<string, 'refused' | 'expired' | 'failed'> } {
  const { waits, put } = useSignIns.getState()
  const over: ReturnType<typeof settleSignIns> = { done: [], failed: {} }
  const now = Date.now()
  for (const [name, wait] of Object.entries(waits[gateway] ?? {})) {
    const status = statusOf(name)
    if (status?.connected) {
      over.done.push(name)
      put(gateway, name, null)
    } else if (status?.signInError && asked?.[name]?.state === wait.state) {
      over.failed[name] = status.signInError
      put(gateway, name, null)
    } else if (now >= wait.until) {
      // Signed in without a connection is the row's to say.
      if (!status?.authenticated) over.failed[name] = 'expired'
      put(gateway, name, null)
    } else if (status?.authenticated && wait.until > now + CONNECT_MS) {
      put(gateway, name, { ...wait, until: now + CONNECT_MS })
    }
  }
  return over
}
