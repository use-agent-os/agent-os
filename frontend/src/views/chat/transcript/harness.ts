// Coding-harness (ACP) identity helpers: the session-key shape, display
// names and the badge monogram. Kept apart from the transcript cards
// (acp.ts) so a surface that only labels a harness — the web console's chat
// cards — does not load the cards' DOM builders and the avatar generator.

/** `agent:<agent>:acp:<id>` — a hint only; `acp.status` is what confirms it. */
export function isAcpSessionKey(key: unknown): boolean {
  return typeof key === 'string' && /^agent:[^:]+:acp:[^:]+$/.test(key.trim())
}

/**
 * Registry display names (src/agentos/acp/registry.py) for the harnesses a
 * payload may name without `acp_agent_name` (an older gateway). Anything else
 * reads as its id.
 */
const HARNESS_NAMES: Record<string, string> = {
  claude: 'Claude Code',
  codex: 'Codex',
  gemini: 'Gemini CLI',
  cursor: 'Cursor',
  copilot: 'GitHub Copilot',
  opencode: 'OpenCode',
  pi: 'Pi',
  droid: 'Factory Droid',
  'grok-build': 'Grok Build',
  kilocode: 'Kilo Code',
  kimi: 'Kimi Code',
  kiro: 'Kiro',
  qwen: 'Qwen Code',
  antigravity: 'Google Antigravity',
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

/** Display name: the payload's own name first, then the registry's, then the id. */
export function harnessDisplayName(agentId: unknown, explicit?: unknown): string {
  const named = text(explicit)
  if (named) return named
  const id = text(agentId).toLowerCase()
  return HARNESS_NAMES[id] || text(agentId)
}

/** Two letters for the badge: initials of two words, else the first two letters. */
export function harnessMonogram(name: string): string {
  const words = name
    .trim()
    .split(/[\s_-]+/)
    .filter(Boolean)
  if (words.length >= 2) return ((words[0] ?? '')[0]! + (words[1] ?? '')[0]!).toUpperCase()
  return ((words[0] ?? '').slice(0, 2) || '?').toUpperCase()
}
