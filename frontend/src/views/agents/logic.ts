// Pure agents helpers, first ported 1:1 from the retired console's agents.js
// view (the line ranges cited below point into that source). RPC calls,
// mutations, dialogs and rendering live in the web console's Settings › Agents
// section (web/features/settings/sections/agents.tsx); this module owns the
// pure derivations (stats, card display, form seed/diff, validation).

/** A raw agent row from agents.list (all fields optional). */
import { t } from '@/i18n'
import '@/i18n/en/agents'

export interface RawAgent {
  id?: string
  name?: string
  type?: string
  isBuiltin?: boolean
  description?: string
  provider?: string
  model?: string
  tools?: string[]
  skills?: string[]
  workspace?: string
  agent_dir?: string
  agentDir?: string
  enabled?: boolean
  system_prompt?: string
  systemPrompt?: string
  [key: string]: unknown
}

/** Tone token for a card gutter/chip (status color ONLY via --tone). */
export type AgentTone = 'ok' | 'info'

/** — an agent is built-in via `type==='builtin'` or the flag. */
export function isBuiltinAgent(agent: RawAgent): boolean {
  return agent.type === 'builtin' || agent.isBuiltin === true
}

export interface AgentStats {
  total: number
  builtins: number
  customs: number
  models: number
  tools: number
}

/** — stat-row numbers: totals, builtin/custom split, distinct
 * models and total tools wired across all agents. */
export function agentStats(agents: RawAgent[]): AgentStats {
  const total = agents.length
  const builtins = agents.filter((a) => isBuiltinAgent(a)).length
  const customs = total - builtins
  const tools = agents.reduce((acc, a) => acc + (Array.isArray(a.tools) ? a.tools.length : 0), 0)
  const models = new Set<string>()
  agents.forEach((a) => {
    if (a.model) models.add(a.model)
  })
  return { total, builtins, customs, models: models.size, tools }
}

export interface AgentDisplay {
  id: string
  name: string
  type: string
  isBuiltin: boolean
  tone: AgentTone
  description: string
  model: string
  toolCount: number
  skillCount: number
  toolChips: string[]
  overflow: number
}

const TOOL_CHIP_LIMIT = 8

/** — resolve one card's display fields: id/name/type, the
 * ok/info tone (builtin→ok, custom→info; status color ONLY via --tone),
 * counts, and the first-8 tool chips with an overflow remainder. */
export function agentDisplay(agent: RawAgent): AgentDisplay {
  const id = agent.id || agent.name || '—'
  const name = agent.name || agent.id || '—'
  const isBuiltin = isBuiltinAgent(agent)
  const type = agent.type || (isBuiltin ? 'builtin' : 'custom')
  const tone: AgentTone = isBuiltin ? 'ok' : 'info'
  const tools = Array.isArray(agent.tools) ? agent.tools : []
  const skills = Array.isArray(agent.skills) ? agent.skills : []
  return {
    id,
    name,
    type,
    isBuiltin,
    tone,
    description: agent.description || '',
    model: [agent.provider, agent.model].filter(Boolean).join(' · '),
    toolCount: tools.length,
    skillCount: skills.length,
    toolChips: tools.slice(0, TOOL_CHIP_LIMIT),
    overflow: Math.max(0, tools.length - TOOL_CHIP_LIMIT),
  }
}

/** The editable shape of an agent in the create/edit dialog. */
export interface AgentForm {
  id: string
  name: string
  description: string
  provider: string
  model: string
  tools: string[]
  workspace: string
  agentDir: string
  enabled: boolean
}

/** — seed the edit form from an agent (enabled defaults true). */
export function agentToForm(agent: RawAgent): AgentForm {
  return {
    id: agent.id || '',
    name: agent.name || '',
    description: agent.description || '',
    provider: agent.provider || '',
    model: agent.model || '',
    tools: Array.isArray(agent.tools) ? agent.tools.slice() : [],
    workspace: agent.workspace || '',
    agentDir: agent.agentDir || agent.agent_dir || '',
    enabled: agent.enabled !== false,
  }
}

/** — parse the comma-separated tools input into a clean list. */
export function parseToolsInput(value: string): string[] {
  return String(value || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
}

/** The create-dialog fields. */
export type CreateInput = Pick<AgentForm, 'id' | 'name'> & Partial<AgentForm>
type CreatePayload = Pick<AgentForm, 'id'> & Partial<AgentForm>

/** — the agent ID is required (trimmed, non-empty). */
export function validateAgentId(id: string): string | null {
  return id.trim() ? null : t('agents.fieldIdRequired')
}

/** Field-keyed validation errors for the create dialog (empty = valid). */
export type CreateErrors = Partial<Record<'id', string>>

/** Validate the create dialog; blocks submit when any error is present. */
export function validateCreate(input: CreateInput): CreateErrors {
  const errors: CreateErrors = {}
  const idError = validateAgentId(input.id)
  if (idError) errors.id = idError
  return errors
}

export const EMPTY_FORM: AgentForm = {
  id: '',
  name: '',
  description: '',
  provider: '',
  model: '',
  tools: [],
  workspace: '',
  agentDir: '',
  enabled: true,
}

/** Customize: a new agent seeded from a built-in one, under a free id. */
export function copySeed(agent: RawAgent, taken: readonly RawAgent[]): AgentForm {
  const d = agentDisplay(agent)
  const ids = new Set(taken.map((a) => a.id?.toLowerCase()))
  const base = `${agent.id || 'main'}-copy`
  let id = base
  for (let n = 2; ids.has(id.toLowerCase()); n++) id = `${base}-${n}`
  return {
    ...EMPTY_FORM,
    id,
    name: t('agents.copyName', { name: d.name }),
    description: d.description,
  }
}

/** The form as it would be saved: the tools field is free text until then. */
export function withTools(form: AgentForm, toolsText: string): AgentForm {
  return { ...form, tools: parseToolsInput(toolsText) }
}

/**
 * The `agents.create` payload. The id always; every other field only when it
 * says something, so the gateway's own defaults (name = id, the default
 * workspace, enabled) stand for what was left alone.
 */
export function buildCreatePayload(form: CreateInput): CreatePayload {
  const payload: CreatePayload = { id: form.id.trim() }
  const name = form.name.trim()
  const description = form.description?.trim()
  const workspace = form.workspace?.trim()
  const agentDir = form.agentDir?.trim()
  if (name) payload.name = name
  if (description) payload.description = description
  if (form.provider?.trim()) payload.provider = form.provider.trim()
  if (form.model?.trim()) payload.model = form.model.trim()
  if (form.tools?.length) payload.tools = form.tools
  if (workspace) payload.workspace = workspace
  if (agentDir) payload.agentDir = agentDir
  if (form.enabled === false) payload.enabled = false
  return payload
}

/** A new id that is already taken, answered before the gateway is asked. */
export function idTaken(id: string, agents: readonly RawAgent[]): boolean {
  const wanted = id.trim().toLowerCase()
  return wanted !== '' && agents.some((a) => (a.id ?? '').toLowerCase() === wanted)
}

/** — is the edited form dirty relative to its seed? A
 * structural (JSON) comparison, matching the legacy dirty-tracker. */
export function isFormDirty(initial: AgentForm, current: AgentForm): boolean {
  try {
    return JSON.stringify(initial) !== JSON.stringify(current)
  } catch {
    return true
  }
}

/** — an update payload that carries only {id} changes
 * nothing, so the save is a no-op (skip the RPC, toast 'Nothing to save'). */
export function isNoOpUpdate(payload: Record<string, unknown>): boolean {
  return Object.keys(payload).length <= 1
}

/** — diff the seed vs the edited form: {id} plus only the
 * changed keys. Tools compared structurally. */
export function buildUpdatePayload(
  initial: AgentForm,
  current: AgentForm,
): Record<string, unknown> {
  const payload: Record<string, unknown> = { id: current.id }
  const scalarKeys: Array<keyof AgentForm> = [
    'name',
    'description',
    'workspace',
    'agentDir',
    'enabled',
  ]
  for (const k of scalarKeys) {
    if (initial[k] !== current[k]) payload[k] = current[k]
  }
  for (const key of ['provider', 'model'] as const) {
    if (initial[key] !== current[key]) payload[key] = current[key].trim() || null
  }
  if (JSON.stringify(initial.tools || []) !== JSON.stringify(current.tools || [])) {
    payload.tools = current.tools
  }
  return payload
}
