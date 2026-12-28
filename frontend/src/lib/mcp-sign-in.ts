/**
 * MCP servers waiting for a browser sign-in: read from `mcp.status` into the
 * `useMcpSignIn` store (runtime-issues.ts), which the attention inbox lists
 * as `mcp_auth` issues, and the Sign in action (`mcp.oauth.start`). Loaded on
 * the first hello, so none of it sits in the initial bundle.
 */
import { t } from '@/i18n'
import { noteRead, noteReadError, onAttentionRefresh } from '@/lib/attention-reads'
import { useMcpSignIn } from '@/lib/runtime-issues'
import { useRuntimeSignals } from '@/lib/runtime-signals'

/** One `mcp.status` server row, as far as a sign-in is concerned. */
interface McpStatusServer {
  name?: unknown
  enabled?: unknown
  transport?: unknown
  oauth?: unknown
  authenticated?: unknown
  connected?: unknown
}

/**
 * The servers an operator has to sign in to: OAuth on, not signed in, not
 * connected, the server and MCP itself enabled (Settings › MCP shows these as
 * "Sign-in needed"). Only Streamable HTTP servers can start a sign-in.
 */
export function mcpServersNeedingSignIn(status: unknown): string[] {
  const s = status as { enabled?: unknown; servers?: unknown } | null
  if (!s || s.enabled === false || !Array.isArray(s.servers)) return []
  const names: string[] = []
  for (const raw of s.servers as McpStatusServer[]) {
    if (!raw || typeof raw !== 'object') continue
    const name = typeof raw.name === 'string' ? raw.name : ''
    if (
      name &&
      raw.oauth === true &&
      raw.authenticated !== true &&
      raw.connected !== true &&
      raw.enabled !== false &&
      (raw.transport === undefined || raw.transport === 'streamable_http')
    ) {
      names.push(name)
    }
  }
  return names
}

interface CallRpc {
  call<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
}

interface EventRpc extends CallRpc {
  on(event: string, handler: (...args: unknown[]) => void): () => void
}

/** Read `mcp.status`; a gateway without MCP, or a refusal, lists nothing. */
export async function loadMcpSignIn(rpc: CallRpc): Promise<void> {
  const at = Date.now()
  try {
    useMcpSignIn.getState().set(mcpServersNeedingSignIn(await rpc.call('mcp.status')))
    noteRead('mcp', at)
  } catch (error) {
    useMcpSignIn.getState().set([])
    noteReadError('mcp', at, error)
  }
}

/**
 * Keep the list in step with one connection: read on every hello and each
 * time the runtime signals re-read the doctor (on connect and every couple of
 * minutes), so no new timer. Returns the disposer.
 */
export function bindMcpSignIn(rpc: EventRpc): () => void {
  const off = rpc.on('_hello', () => void loadMcpSignIn(rpc))
  const unsubscribe = useRuntimeSignals.subscribe((next, prev) => {
    if (next.doctor !== prev.doctor && next.doctor !== null) void loadMcpSignIn(rpc)
  })
  const offRefresh = onAttentionRefresh('mcp', () => loadMcpSignIn(rpc))
  return () => {
    off()
    unsubscribe()
    offRefresh()
  }
}

/** Where the browser goes to sign in; replaced in tests. */
export const mcpSignInRedirect = {
  assign(url: string): void {
    window.location.assign(url)
  },
}

/**
 * Start a server's sign-in (`mcp.oauth.start`). A saved session that still
 * works connects at once (`'connected'`, and the list is read again);
 * otherwise the browser leaves for the provider and comes back through
 * `/mcp/oauth/callback` (`'redirected'`).
 */
export async function startMcpSignIn(
  rpc: CallRpc,
  name: string,
  redirectUri: string,
): Promise<'connected' | 'redirected'> {
  const result = await rpc.call<{ connected?: boolean; authorizationUrl?: string } | null>(
    'mcp.oauth.start',
    { name, redirectUri },
  )
  if (result?.connected) {
    await loadMcpSignIn(rpc)
    return 'connected'
  }
  if (!result?.authorizationUrl) throw new Error(t('shell.issueMcpNoAuthUrl'))
  mcpSignInRedirect.assign(result.authorizationUrl)
  return 'redirected'
}
