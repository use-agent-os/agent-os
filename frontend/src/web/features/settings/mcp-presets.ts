import robinhoodSymbolUrl from '@/assets/robinhood-symbol.png'
import type { MessageKey } from '@/i18n'
import '@/i18n/en/webSetCapabilities'
import {
  createServerDraft,
  type McpServerConfig,
  type McpServerDraft,
  type McpTransport,
} from '@/views/mcp/logic'

/**
 * A server Add server can fill in. The picker, its details, the notes on a
 * configured server and the reuse of one all read this: a further preset is an
 * entry here and its copy.
 */
export interface McpPreset {
  id: string
  titleKey: MessageKey
  /** What the server is for. */
  purposeKey: MessageKey
  /** Shown before the server is connected. */
  riskKey?: MessageKey
  /** Image URL. */
  icon: string
  url: string
  transport: Exclude<McpTransport, 'stdio'>
  auth: 'oauth' | 'none'
  /** The name a new server gets; numbered when another server has it. */
  serverName: string
  helpUrl: string
}

export const MCP_PRESETS: readonly McpPreset[] = [
  {
    id: 'robinhood',
    titleKey: 'webSetCapabilities.mcpRobinhoodTitle',
    purposeKey: 'webSetCapabilities.mcpRobinhoodBody',
    riskKey: 'webSetCapabilities.mcpRobinhoodNotice',
    icon: robinhoodSymbolUrl,
    url: 'https://agent.robinhood.com/mcp/trading',
    transport: 'streamable_http',
    auth: 'oauth',
    serverName: 'robinhood-trading',
    helpUrl:
      'https://robinhood.com/us/en/support/articles/agentic-trading-overview/#ConnectyourAIagent',
  },
]

/** One spelling per endpoint: host case and a trailing slash do not matter. */
function endpoint(url: string | null | undefined): string | null {
  try {
    const { origin, pathname, search } = new URL(url ?? '')
    return `${origin}${pathname.replace(/\/+$/, '')}${search}`
  } catch {
    return null
  }
}

/** The preset a server points at, whatever its name. */
export function presetFor(
  server: Pick<McpServerConfig, 'transport' | 'url'>,
  presets: readonly McpPreset[] = MCP_PRESETS,
): McpPreset | undefined {
  const target = server.transport === 'stdio' ? null : endpoint(server.url)
  return target === null ? undefined : presets.find((p) => endpoint(p.url) === target)
}

/** A draft for `preset`: the server already configured for it, or a new one under a free name. */
export function presetDraft(
  preset: McpPreset,
  servers: McpServerConfig[],
  presets: readonly McpPreset[] = MCP_PRESETS,
): McpServerDraft {
  const existing = servers.find((s) => presetFor(s, presets) === preset)
  if (existing) return createServerDraft({ ...existing, originalName: existing.name })
  const taken = new Set(servers.map((s) => s.name))
  let name = preset.serverName
  for (let n = 2; taken.has(name); n += 1) name = `${preset.serverName}-${n}`
  return createServerDraft({
    name,
    transport: preset.transport,
    url: preset.url,
    oauth: preset.auth === 'oauth',
  })
}
