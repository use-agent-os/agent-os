import { webchatSessionKey } from '@/views/chat/logic'
import type { AgentEntry } from '@/views/sessions/logic'

/** The agent a new chat runs under when nothing says otherwise. */
export const DEFAULT_AGENT = 'main'

/** A fresh webchat key under `agentId`; the gateway creates the session on the first send. */
export function freshSessionKey(agentId: string): string {
  return webchatSessionKey(agentId || DEFAULT_AGENT, Math.random().toString(36).slice(2, 10))
}

/** The name on the agent chip: the registry's, else the id. */
export function agentLabel(agentId: string, agents: readonly AgentEntry[]): string {
  return agents.find((a) => a.id === agentId)?.name || agentId
}
