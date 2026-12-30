import type { RawAgent } from '@/views/agents/logic'

// An agent's own `subagents.max_concurrent_children`: how many children of one
// of its sessions run at once. The gateway takes a whole number from 1; without
// one the agent follows the gateway's default lane. It is one key of the
// `subagents` block, which `agents.update` replaces as a whole.

const KEY = 'max_concurrent_children'

type Block = Record<string, unknown>

function blockOf(agent: RawAgent | undefined): Block {
  const block = agent?.subagents
  return block && typeof block === 'object' && !Array.isArray(block) ? (block as Block) : {}
}

/** The field's text for an agent: its own limit, or empty when it has none. */
export function maxChildrenText(agent: RawAgent | undefined): string {
  const value = blockOf(agent)[KEY]
  return typeof value === 'number' ? String(value) : ''
}

/** What is typed: a limit, `null` for the gateway's default, or `undefined` for neither. */
export function parseMaxChildren(text: string): number | null | undefined {
  const typed = text.trim()
  if (typed === '') return null
  const value = /^\d+$/.test(typed) ? Number(typed) : 0
  return value >= 1 && Number.isSafeInteger(value) ? value : undefined
}

/**
 * The whole `subagents` block to send with the limit set or, for `null`,
 * without one: every other key as the agent has it.
 */
export function withMaxChildren(agent: RawAgent | undefined, limit: number | null): Block {
  const block = { ...blockOf(agent) }
  delete block[KEY]
  return limit === null ? block : { ...block, [KEY]: limit }
}
