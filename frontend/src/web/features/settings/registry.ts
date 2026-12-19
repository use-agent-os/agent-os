import type { MessageKey } from '@/i18n'

// The Settings section registry (overhaul-control-ui D9). Metadata only —
// catalog keys, never resolved copy — so the shell, the palette and settings
// search can list sections without loading any section's code.

export type SettingsGroup =
  'general' | 'connections' | 'agents' | 'capabilities' | 'security' | 'system' | 'diagnostics'

export interface SettingsSectionMeta {
  id: string
  group: SettingsGroup
  titleKey: MessageKey
  descriptionKey: MessageKey
  /** Extra search terms (English, matched case-insensitively). */
  keywords: readonly string[]
}

export const SETTINGS_GROUPS: readonly { id: SettingsGroup; titleKey: MessageKey }[] = [
  { id: 'general', titleKey: 'webSettings.groupGeneral' },
  { id: 'connections', titleKey: 'webSettings.groupConnections' },
  { id: 'agents', titleKey: 'webSettings.groupAgents' },
  { id: 'capabilities', titleKey: 'webSettings.groupCapabilities' },
  { id: 'security', titleKey: 'webSettings.groupSecurity' },
  { id: 'system', titleKey: 'webSettings.groupSystem' },
  { id: 'diagnostics', titleKey: 'webSettings.groupDiagnostics' },
]

function section(
  id: string,
  group: SettingsGroup,
  keywords: readonly string[] = [],
): SettingsSectionMeta {
  return {
    id,
    group,
    titleKey: `webSettings.${id}` as MessageKey,
    descriptionKey: `webSettings.${id}Description` as MessageKey,
    keywords,
  }
}

/**
 * Every sidebar section, in sidebar order. Agents holds who the agents are and
 * what they may do; Capabilities what they can use; Diagnostics the tools for
 * looking at a running gateway (nothing there is a setting).
 */
export const SETTINGS_SECTIONS: readonly SettingsSectionMeta[] = [
  section('appearance', 'general', [
    'theme',
    'dark',
    'light',
    'text size',
    'font',
    'send',
    'enter',
  ]),
  section('notifications', 'general', ['push', 'web push', 'notify']),
  section('gateway', 'connections', ['token', 'url', 'websocket', 'restart', 'reconnect']),
  section('channels', 'connections', ['telegram', 'discord', 'slack', 'pairing', 'adapter']),
  section('agents', 'agents', ['agent', 'persona', 'prompt']),
  section('approvals', 'agents', ['permission', 'mode', 'ask', 'auto', 'bypass']),
  section('models', 'capabilities', [
    'provider',
    'model',
    'router',
    'pilot',
    'tier',
    'openrouter',
    'login',
  ]),
  section('search', 'capabilities', ['web search', 'x search', 'brave']),
  section('skills', 'capabilities', ['skill', 'install', 'hub', 'partner']),
  section('mcp', 'capabilities', ['server', 'oauth', 'tools']),
  section('memory', 'capabilities', ['knowledge', 'embedding', 'reindex']),
  section('learning', 'capabilities', [
    'preference',
    'habit',
    'workflow',
    'correction',
    'suggestion',
    'draft',
  ]),
  section('media', 'capabilities', ['image', 'audio', 'voice']),
  section('environment', 'security', ['env', 'variable', 'secret', 'api key']),
  section('updates', 'system', ['upgrade', 'version']),
  section('advanced', 'system', ['config', 'yaml', 'schema']),
  section('about', 'system', ['license', 'version']),
  section('health', 'diagnostics', ['doctor', 'readiness', 'findings']),
  section('logs', 'diagnostics', ['log', 'tail', 'diagnostics']),
  section('debug', 'diagnostics', ['rpc', 'events', 'status']),
]

/** Reachable by URL (and search) but not listed in the sidebar groups. */
export const SETUP_SECTION: SettingsSectionMeta = section('setup', 'general', [
  'onboarding',
  'wizard',
  'first run',
])

export const ALL_SETTINGS_SECTIONS: readonly SettingsSectionMeta[] = [
  ...SETTINGS_SECTIONS,
  SETUP_SECTION,
]

export function findSection(id: string | undefined): SettingsSectionMeta | null {
  return ALL_SETTINGS_SECTIONS.find((s) => s.id === id) ?? null
}
