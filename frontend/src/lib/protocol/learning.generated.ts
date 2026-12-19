// Generated from src/agentos/gateway/contract/methods/learning.py: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

/** Params of a method that reads none (any object is accepted). */
export type NoParams = Record<string, unknown>

export type PreferencesView = {
  enabled: boolean
  activatedAt: string
  revision: string
  items: PreferenceItem[]
  suppressed: Record<string, string[]>
}

export type PreferenceItem = {
  id: string
  agentId: string
  preference: string
  variant: string
  status: 'pending' | 'accepted'
  reason: string
  instruction: string
  createdAt: string
  decidedAt: string
  variants: string[]
  count: number
  kind: 'preference' | 'behavior' | 'workflow' | 'correction'
  supersedes?: string | null
  draft?: string | null
  steps?: string[] | null
}

export type PreferencesUpdateParams = {
  action: 'enable' | 'disable' | 'clear' | 'accept' | 'dismiss' | 'revoke' | 'edit'
  id?: string | null
  variant?: string | null
  confirmed: true
  revision: string
}

/** The methods `contract/methods/learning.py` specifies. */
export type LearningMethods = {
  'learning.preferences.list': { params: NoParams; result: PreferencesView }
  'learning.preferences.update': { params: PreferencesUpdateParams; result: PreferencesView }
}
