import { webchatSessionKey } from '@/views/chat/logic'
import { projectAgentId, projectId, type RawProject } from '@/views/projects/logic'
import type { AgentEntry } from '@/views/sessions/logic'
import { TRADING_AGENT_ID } from '~/views/trading/desk/agent'

/**
 * What a chat started from the home can be given before its first message:
 * the agent that answers it and the project it is filed in. Pure helpers for
 * `NewChatTargets` and the chat view's home state.
 */

/** The agent a new chat runs under when nothing says otherwise. */
export const DEFAULT_AGENT = 'main'

/** A fresh webchat key under `agentId`; the gateway creates the session on the first send. */
export function freshSessionKey(agentId: string): string {
  return webchatSessionKey(agentId || DEFAULT_AGENT, Math.random().toString(36).slice(2, 10))
}

/**
 * Projects a home chat can start in. The Trading desk's project belongs to
 * the desk: a chat filed there runs under the desk's agent and opens as the
 * desk, so it is started from Trade mode, not from here.
 */
export function homeProjects(projects: readonly RawProject[]): RawProject[] {
  return projects.filter((p) => projectAgentId(p) !== TRADING_AGENT_ID)
}

/**
 * The agent a chat in `project` starts under when the user picked none: the
 * project's own agent while it is still registered, else the default. An
 * unloaded listing (`agents` empty) is taken on trust.
 */
export function projectAgent(
  project: RawProject | undefined,
  agents: readonly AgentEntry[],
): string {
  const owner = project ? projectAgentId(project) : ''
  if (!owner || owner === TRADING_AGENT_ID) return DEFAULT_AGENT
  if (agents.length > 0 && !agents.some((a) => a.id === owner)) return DEFAULT_AGENT
  return owner
}

/** The name on the agent chip: the registry's, else the id. */
export function agentLabel(agentId: string, agents: readonly AgentEntry[]): string {
  return agents.find((a) => a.id === agentId)?.name || agentId
}

/** The project with this id, if it is still one a home chat can start in. */
export function findProject(projects: readonly RawProject[], id: string): RawProject | undefined {
  return id ? homeProjects(projects).find((p) => projectId(p) === id) : undefined
}
